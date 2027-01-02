"""Verify the atomicity of the durable coordinator primitives."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import StringIO
from queue import Queue
import json
from threading import Event
from time import monotonic
from types import SimpleNamespace
from unittest.mock import ANY, patch
from uuid import uuid4

from django.db import DatabaseError, OperationalError, connection, connections, transaction
from django.core.management import call_command
from django.db.models.functions import Now
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from django_q.brokers import get_broker
from django_q.signing import SignedPackage
from django_q.signals import post_execute_in_worker, pre_execute

from powercrud.task_coordinator.config import CoordinatorConfig
from powercrud.task_coordinator.database_execution import (
    _is_completion_lock_collision, admit_outcome, claim_execution, close_execution_admission, create_attempt, expire_queued_execution,
    guarded_attempt, guarded_write, observe_retry, prepare_execution,
    reconcile_gate, record_attempt_end, record_submission_issue, recover_expired_attempt,
    release_fenced_execution, renew_attempt, request_stop, validate_database_alias,
)
from powercrud.task_coordinator.database_resources import ResourceContention, initialize_resources, ordinary_write, resource_key
from powercrud.task_coordinator.exceptions import AsyncConfigurationError
from powercrud.task_coordinator.models import Attempt, AttemptGate, CoordinationLock, Execution, PendingAccess, Resource
from powercrud.task_coordinator.q2 import _post_execute_monitor
from powercrud.task_coordinator.state import get_identity
from powercrud.task_coordinator.types import Completion, ExecutionRef, TaskIdentity
from coordinator_tests.managers import CoordinatorAsyncManager


def save_covered_effect(key, *, task_key, **metadata):
    """Write observable test data through the normal q2 callable entry point."""
    Resource.objects.create(pk=key)
    if not task_key:
        raise ValueError("The delivery must include its logical task key.")
    return key


def fail_after_covered_write(key, *, task_key, **metadata):
    """Simulate a standalone failure after a covered database mutation."""
    save_covered_effect(key, task_key=task_key, **metadata)
    raise ValueError("Standalone job failed")


def stop_after_covered_write(key, *, task_key, **metadata):
    """Request Stop through a separate connection while covered writes are open."""
    save_covered_effect(key, task_key=task_key, **metadata)

    def stop():
        """Record Stop independently of the writer transaction."""
        try:
            execution = Execution.objects.get(task_key=task_key)
            return request_stop("default", execution.pk, execution.current_attempt)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        if pool.submit(stop).result(timeout=5) != "accepted":
            raise RuntimeError("The test must record Stop before worker finalisation.")


def time_out_on_resource_lock(key, *, task_key, **metadata):
    """Raise a real PostgreSQL lock timeout inside the guarded transaction."""
    with connection.cursor() as cursor:
        cursor.execute("SET LOCAL lock_timeout = '200ms'")
    Resource.objects.select_for_update().get(pk=key)


class CompletionLockDiagnosticsTests(SimpleTestCase):
    """Check driver error classification independently of server availability."""

    def test_only_known_lock_diagnostics_are_deferred(self):
        """Recognize expected contention without hiding unrelated database errors."""
        postgres = Exception("lock unavailable")
        postgres.sqlstate = "55P03"
        for vendor, cause in (
            ("postgresql", postgres),
            ("mysql", Exception(3572, "NOWAIT")),
            ("mysql", Exception(1205, "lock wait timeout")),
            ("oracle", Exception(SimpleNamespace(code=54))),
            ("microsoft", Exception("42000", "[SQL Server]Lock request time out period exceeded. (1222) (SQLExecDirectW)")),
        ):
            with self.subTest(vendor=vendor, cause=cause):
                wrapped = DatabaseError(*cause.args)
                wrapped.__cause__ = cause
                self.assertTrue(_is_completion_lock_collision(vendor, wrapped), "Expected lock contention must defer")
                self.assertFalse(
                    _is_completion_lock_collision(vendor, OperationalError("connection closed")),
                    "Connection failures must remain visible",
                )

    def test_deadlocks_are_not_completion_lock_collisions(self):
        """Distinguish deadlocks from busy-row errors across backend diagnostics."""
        for vendor, cause in (
            ("mysql", Exception(1213, "Deadlock found when trying to get lock")),
            ("microsoft", Exception("40001", "[SQL Server]Transaction was deadlocked. (1205) (SQLExecDirectW)")),
        ):
            with self.subTest(vendor=vendor):
                wrapped = DatabaseError(*cause.args)
                wrapped.__cause__ = cause
                self.assertFalse(
                    _is_completion_lock_collision(vendor, wrapped),
                    "Deadlocks must remain visible as database failures",
                )


class DatabaseExecutionTests(TransactionTestCase):
    """Exercise the schema and transaction boundaries without a broker."""

    def setUp(self):
        """Restore the provisioned lock after TransactionTestCase flushes."""
        CoordinationLock.objects.get_or_create(pk=1)

    @override_settings(TASK_COORDINATOR_DATABASE_ALIAS="default")
    def test_worker_suppresses_delivery_on_lost_commit_reply(self):
        """Commit a covered write, lose the reply, and recover through the manager."""
        if connection.vendor not in {"postgresql", "microsoft", "mssql"}:
            self.skipTest("Requires a database acceptance environment")
        manager = CoordinatorAsyncManager(coordination_config=CoordinatorConfig(enabled=True, database_alias="default"))
        key = manager.launch(save_covered_effect, "worker-commit", execution_options={"sync": False})
        broker = get_broker()
        receipt, package = broker.dequeue()[0]
        task = {**SignedPackage.loads(package), "ack_id": receipt}
        commit = connection.commit

        def lose_guarded_commit_reply():
            """Inject an error only after the transaction containing the write commits."""
            wrote = Resource.objects.filter(pk="worker-commit").exists()
            commit()
            if wrote:
                raise OperationalError("COMMIT reply lost")

        with patch.object(connection, "commit", side_effect=lose_guarded_commit_reply):
            pre_execute.send(sender=None, task=task, func=task["func"])
            task["result"] = task["func"](*task["args"], **task["kwargs"])
            post_execute_in_worker.send(sender=None, task=task, func=task["func"])
            self.assertIsNone(connection.connection, "The worker must discard the connection with an ambiguous commit")
        self.assertNotIn("ack_id", task)
        self.assertNotIn("hook", task)
        self.assertFalse(task["save"], "Suppression must prevent q2 result storage")
        self.assertTrue(broker.get_connection().filter(pk=receipt).exists(), "The shared receipt must survive")
        execution = Execution.objects.get(task_key=key)
        attempt = Attempt.objects.get(pk=execution.current_attempt)
        self.assertIsNone(attempt.ended_at, "The worker must leave attempt settlement to reconciliation")
        self.assertTrue(Resource.objects.filter(pk="worker-commit").exists(), "The committed write must remain")
        self.assertIsNotNone(AttemptGate.objects.get(pk=attempt.pk).committed_at, "The marker must persist with the write")
        Attempt.objects.filter(pk=attempt.pk).update(
            lease_expires_at=Now() - timedelta(seconds=1), unresolved_at=Now(), unresolved_deadline=Now(),
        )
        with patch.object(manager._q2_adapter, "dispatch_completion", return_value="deferred") as dispatch:
            summary = manager.cleanup_completed_tasks()
            self.assertEqual(summary["cleaned"][key]["reason"], "committed", "The resource release must be reported")
            self.assertIn(key, summary["uncertain"], "Completion still needs a later pass after release")
            dispatch.assert_called_once()
        execution.refresh_from_db()
        self.assertTrue(execution.evidence["publication_pending"], "Interrupted dispatch must leave publication pending")
        self.assertTrue(execution.evidence["released"], "Resources must already be released")
        if connection.vendor in {"microsoft", "mssql"}:
            from multiprocessing import get_context

            from django.conf import settings
            from django_q.tasks import async_task
            from coordinator_tests.workers import run_q2_receipt_worker

            probe_id = async_task("coordinator_tests.workers.probe_resumed_completion", execution.pk, sync=False)
            probe_receipt, probe_payload = broker.dequeue()[0]
            self.assertEqual(SignedPackage.loads(probe_payload)["id"], probe_id)
            processes = get_context("spawn")
            output = processes.Queue()
            worker = processes.Process(
                target=run_q2_receipt_worker,
                args=(probe_payload, probe_receipt, output, settings.TEST_CACHE_DIR),
                kwargs={"database_name": connection.settings_dict["NAME"], "coordinator_alias": "default"},
            )
            try:
                with transaction.atomic():
                    locked = Execution.objects.select_for_update().get(pk=execution.pk)
                    worker.start()
                    response = output.get(timeout=15)
                    self.assertTrue(response["success"], response)
                    status, native_errors = response["result"]
                    self.assertEqual(status, "deferred")
                    self.assertTrue(any("(1222)" in message for message in native_errors), native_errors)
                    print("Separate q2 worker completion diagnostic:", *native_errors)
                    locked.refresh_from_db()
                    self.assertTrue(locked.evidence["publication_pending"])
                    self.assertTrue(locked.evidence["external_cleanup_pending"])
            finally:
                if worker.pid is not None:
                    worker.join(5)
                    if worker.is_alive():
                        worker.terminate()
                        worker.join(5)
                output.close()
                broker.acknowledge(probe_receipt)
            self.assertEqual(worker.exitcode, 0)
        ready, release = Event(), Event()

        def hold_cleanup_row():
            """Contend with cleanup only after the callback claim has committed."""
            try:
                with transaction.atomic():
                    Execution.objects.select_for_update().get(pk=execution.pk)
                    ready.set()
                    if not release.wait(10):
                        raise TimeoutError("The test did not release the cleanup row.")
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as pool:
            holder = None
            diagnostics = []

            def capture_lock_error(execute, sql, params, many, context):
                """Capture the native diagnostic before the completion path handles it."""
                try:
                    return execute(sql, params, many, context)
                except DatabaseError as exc:
                    diagnostics.append(str(exc))
                    raise

            def fail_callback(*args):
                """Fail the claimed callback while another connection blocks cleanup."""
                nonlocal holder
                holder = pool.submit(hold_cleanup_row)
                self.assertTrue(ready.wait(5), "The cleanup row must be held before callback failure")
                raise RuntimeError("Callback probe failed")

            with patch.object(CoordinatorAsyncManager, "complete", autospec=True, side_effect=fail_callback) as callback:
                try:
                    with connection.execute_wrapper(capture_lock_error), self.assertLogs("powercrud.task_coordinator.q2", level="INFO") as captured:
                        summary = manager.cleanup_completed_tasks()
                    if connection.vendor in {"microsoft", "mssql"}:
                        self.assertTrue(any("(1222)" in message for message in diagnostics), diagnostics)
                        print("Completion contention diagnostic:", *diagnostics)
                    self.assertIn(key, summary["uncertain"], "Busy cleanup must remain pending")
                    self.assertTrue(
                        any(record.exc_info and isinstance(record.exc_info[1], RuntimeError)
                            and str(record.exc_info[1]) == "Callback probe failed" for record in captured.records),
                        "The cleanup collision must preserve the callback error",
                    )
                    self.assertTrue(any("deferred to recovery" in entry for entry in captured.output))
                finally:
                    release.set()
                self.assertIsNotNone(holder, "The callback must have started the competing lock holder")
                holder.result(timeout=5)
                manager.cleanup_completed_tasks()
                callback.assert_called_once()
        execution.refresh_from_db()
        self.assertFalse(execution.evidence["publication_pending"], "Recovery must publish the saved outcome")
        self.assertFalse(execution.evidence["external_cleanup_pending"], "Recovery must settle external cleanup")
        self.assertTrue(execution.evidence["released"], "Recovery of a proven commit must release exact ownership")
        self.assertEqual(execution.evidence["closure_reason"], "unresolved")
        self.assertEqual(execution.evidence["outcome"]["reason"], "confirmed_commit")
        marker = AttemptGate.objects.get(pk=attempt.pk).committed_at
        self.assertEqual(execution.evidence["outcome"]["expires_at"], (marker + timedelta(days=1)).isoformat())
        self.assertNotIn("callback_skipped", execution.evidence)
        self.assertEqual(manager.get_task_observation(key)["lifecycle_status"], "completed")
        self.assertFalse(observe_retry("default", execution.pk, attempt.pk, receipt), "Late commit must leave retry barred")
        self.assertIsNone(
            claim_execution("default", execution.pk, ttl=60, max_attempts=2),
            "Late commit must leave claims barred",
        )

    @override_settings(TASK_COORDINATOR_DATABASE_ALIAS="default")
    def test_released_cleanup_resumes_after_callback_claim_and_expiry(self):
        """Resume a previously running cleanup without replaying a claimed callback."""
        config = CoordinatorConfig(enabled=True, key_namespace="tests", database_alias="default")
        manager = CoordinatorAsyncManager(coordination_config=config)
        identity = TaskIdentity("interrupted-cleanup", manager.get_manager_spec(), config.to_snapshot(),
                                ExecutionRef(id="interrupted-cleanup"))
        deadline = timezone.now() + timedelta(minutes=1)
        execution = prepare_execution("default", namespace="tests", identity=identity, keys={"resource"},
                                      queue_deadline=deadline, envelope_deadline=deadline)
        attempt = claim_execution("default", execution.pk, ttl=60, max_attempts=1)
        with guarded_attempt("default", execution.pk, attempt.pk):
            pass
        record_attempt_end("default", execution.pk, attempt.pk)
        with patch.object(manager._q2_adapter, "resume_database_completion"):
            manager.cleanup_completed_tasks()
        execution.refresh_from_db()
        self.assertTrue(execution.evidence["released"], "Recovery must begin with released resources")
        replacement = self.prepare("replacement-cleanup", {"resource"})
        owner = Resource.objects.get(pk="resource")
        expired = (timezone.now() - timedelta(seconds=1)).isoformat()
        evidence = execution.evidence
        evidence["outcome"]["expires_at"] = expired
        evidence.update(callback_claimed=True, external_cleanup_pending="running")
        Execution.objects.filter(pk=execution.pk).update(evidence=evidence)
        progress_key = f"{manager.progress_prefix}{identity.task_key}"
        manager.cache.set(progress_key, manager.STATUSES.PENDING, manager.progress_ttl)
        raw_task = manager._q2_adapter._unsaved_task(
            Completion(task_key=identity.task_key, execution=identity.execution, attempt=attempt.pk, success=True),
            identity,
        )

        def reconcile():
            """Run reconciliation on a connection independent of the row lock holder."""
            try:
                return manager.cleanup_completed_tasks()
            finally:
                connections.close_all()

        def monitor():
            """Call the normal monitor receiver on its own database connection."""
            try:
                _post_execute_monitor(None, task=raw_task)
            finally:
                connections.close_all()

        with patch.object(CoordinatorAsyncManager, "complete", autospec=True) as callback:
            # The portable suite still verifies cleanup, expiry, and callback replay.
            if connection.features.has_select_for_update_nowait:
                with ThreadPoolExecutor(max_workers=1) as pool, transaction.atomic():
                    Execution.objects.select_for_update().get(pk=execution.pk)
                    with self.assertLogs("powercrud.task_coordinator.q2", level="INFO") as captured:
                        pool.submit(monitor).result(timeout=5)
                    self.assertEqual(len(captured.records), 1, "The monitor must only report the deferral")
                    self.assertIn("deferred to recovery", captured.output[0])
                    self.assertIsNone(captured.records[0].exc_info, "Expected contention must not log a traceback")
                    result = pool.submit(reconcile).result(timeout=5)
                    self.assertIn(identity.task_key, result["uncertain"], "A held cleanup row must defer promptly")
                    self.assertNotIn(identity.task_key, result["cleaned"], "Deferral must not be counted as cleanup")
                self.assertIsNotNone(manager.cache.get(progress_key), "A deferred pass must leave the progress artifact")
            with patch.object(manager._q2_adapter, "resume_database_completion", return_value=None):
                result = manager.cleanup_completed_tasks()
                self.assertIn(identity.task_key, result["skipped"], "A no-op recovery must be recorded as skipped")
                self.assertNotIn(identity.task_key, result["cleaned"], "A no-op must not be counted as cleanup")
            result = manager.cleanup_completed_tasks()
            self.assertIn(identity.task_key, result["cleaned"], "The resumed obligations must be counted as cleaned")
            manager.cleanup_completed_tasks()
            callback.assert_not_called()
        execution.refresh_from_db()
        self.assertFalse(execution.evidence["external_cleanup_pending"], "Abandoned cleanup must finish")
        self.assertIsNone(manager.cache.get(progress_key), "The old progress artifact must be removed")
        self.assertEqual(execution.evidence["outcome"]["expires_at"], expired, "Publication must preserve expiry")
        self.assertIsNone(manager.get_task_observation(identity.task_key)["details"], "Expired details must stay hidden")
        current_owner = Resource.objects.get(pk="resource")
        self.assertEqual(current_owner.execution_id, replacement.pk, "The replacement must keep its resource")
        self.assertEqual(current_owner.generation, owner.generation, "Cleanup must preserve the replacement generation")

    @override_settings(TASK_COORDINATOR_DATABASE_ALIAS="default")
    def test_recovery_finishes_cleanup_when_progress_cache_delete_fails(self):
        """Settle required cleanup even when optional progress cannot be removed."""
        self._assert_cache_fault_cleanup(OSError("progress cache unavailable"))

    @override_settings(TASK_COORDINATOR_DATABASE_ALIAS="default")
    def test_recovery_keeps_database_usable_after_cache_sql_error(self):
        """Recover from a cache statement failure on the same database connection."""
        if connection.vendor != "postgresql":
            self.skipTest("Uses PostgreSQL statement failure semantics")

        def delete(*args):
            """Abort the savepoint with a real SQL statement error."""
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1 / 0")

        self._assert_cache_fault_cleanup(delete)

    @override_settings(TASK_COORDINATOR_DATABASE_ALIAS="default")
    def test_recovery_commits_cleanup_before_cache_timeout(self):
        """A separate connection must see settled cleanup during the cache wait."""
        if not connection.features.has_select_for_update_nowait:
            self.skipTest("Requires NOWAIT row locking")

        def probe(execution_id):
            """Attempt to acquire the same row on an independent connection."""
            try:
                with transaction.atomic():
                    return Execution.objects.select_for_update(nowait=True).get(
                        pk=execution_id,
                    ).evidence["external_cleanup_pending"]
            finally:
                connections.close_all()

        probes = []
        with ThreadPoolExecutor(max_workers=1) as pool:
            def delete(*args):
                """Hold the cache call until the independent NOWAIT probe returns."""
                waiting = pool.submit(probe, "cache-cleanup")
                probes.append(waiting)
                waiting.exception(timeout=2)
                raise TimeoutError("bounded progress cache timeout")

            self._assert_cache_fault_cleanup(delete)
            self.assertEqual(len(probes), 1)
            self.assertIs(probes[0].result(timeout=2), False)

    @override_settings(TASK_COORDINATOR_DATABASE_ALIAS="default")
    def test_recovery_keeps_failed_required_cleanup_pending(self):
        """Leave genuine cleanup hook failures eligible for recovery."""
        self._assert_cache_fault_cleanup(OSError("cache unreachable"), hook_failure=True)

    @override_settings(TASK_COORDINATOR_DATABASE_ALIAS="default")
    def test_recovery_rollback_does_not_delete_progress(self):
        """A failure writing the cleanup flag leaves progress and recovery intact."""
        from powercrud.task_coordinator import database_execution

        update = database_execution.update_outcome_obligation

        def reject_cleanup_flag(alias, execution, attempt, key, *args, **kwargs):
            """Fail the durable update after the required cleanup hook succeeds."""
            if key == "external_cleanup_pending":
                raise RuntimeError("cleanup flag write failed")
            return update(alias, execution, attempt, key, *args, **kwargs)

        with patch.object(database_execution, "update_outcome_obligation", side_effect=reject_cleanup_flag):
            self._assert_cache_fault_cleanup(OSError("cache unreachable"), rollback=True)

    @override_settings(TASK_COORDINATOR_DATABASE_ALIAS="default")
    def test_database_progress_cache_sql_fault_does_not_abort_write(self):
        """Optional progress reads and writes cannot abort the surrounding transaction."""
        from django.core.cache.backends.db import DatabaseCache

        if connection.vendor != "postgresql":
            self.skipTest("Uses PostgreSQL statement failure semantics")
        config = CoordinatorConfig(enabled=True, key_namespace="tests", database_alias="default")
        manager = CoordinatorAsyncManager(coordination_config=config)
        manager.cache = DatabaseCache("unavailable_progress_cache", {})
        for method, action in (("get", manager.get_progress), ("set", lambda key: manager.update_progress(key, "working"))):
            with self.subTest(method=method), transaction.atomic():
                with patch.object(manager.cache, method, wraps=getattr(manager.cache, method)) as cache_call:
                    action("cache-sql-fault")
                cache_call.assert_called_once()
                self.assertTrue(CoordinationLock.objects.filter(pk=1).exists(), "The real cache SQL error must leave the write transaction usable")

    def _assert_cache_fault_cleanup(self, fault, *, hook_failure=False, rollback=False):
        """Exercise the real recovery path with one injected cache fault."""
        config = CoordinatorConfig(enabled=True, key_namespace="tests", database_alias="default")
        manager = CoordinatorAsyncManager(coordination_config=config)
        identity = TaskIdentity("cache-cleanup", manager.get_manager_spec(), config.to_snapshot(),
                                ExecutionRef(id="cache-cleanup"))
        deadline = timezone.now() + timedelta(minutes=1)
        execution = prepare_execution("default", namespace="tests", identity=identity, keys={"resource"},
                                      queue_deadline=deadline, envelope_deadline=deadline)
        attempt = claim_execution("default", execution.pk, ttl=60, max_attempts=1)
        with guarded_attempt("default", execution.pk, attempt.pk):
            pass
        record_attempt_end("default", execution.pk, attempt.pk)
        with patch.object(manager._q2_adapter, "resume_database_completion"):
            manager.cleanup_completed_tasks()
        execution.refresh_from_db()
        outcome = execution.evidence["outcome"]
        Execution.objects.filter(pk=execution.pk).update(
            evidence={**execution.evidence, "callback_claimed": True},
        )
        progress_key = f"{manager.progress_prefix}{identity.task_key}"
        stale = (execution.pk, "updating: 1/2")
        manager.cache.set(progress_key, stale, timeout=None)
        with (
            patch.object(type(manager.cache), "delete", side_effect=fault) as delete,
            patch.object(
                CoordinatorAsyncManager, "cleanup_dashboard_data", autospec=True,
                side_effect=RuntimeError("required cleanup failed") if hook_failure else None,
            ) as cleanup,
            patch.object(CoordinatorAsyncManager, "complete", autospec=True) as callback,
        ):
            result = manager.cleanup_completed_tasks()
        if hook_failure or rollback:
            delete.assert_not_called()
            self.assertIn(identity.task_key, result["failed"], "Cleanup failures must remain visible")
        else:
            delete.assert_called_once_with(f"{manager.progress_prefix}{identity.task_key}")
            self.assertIn(identity.task_key, result["cleaned"], "Cache failure must not stop required cleanup")
        cleanup.assert_called_once_with(ANY, identity.task_key)
        callback.assert_not_called()
        execution.refresh_from_db()
        self.assertIs(execution.evidence["external_cleanup_pending"], hook_failure or rollback)
        self.assertEqual(execution.evidence["outcome"], outcome)
        self.assertIs(execution.evidence["callback_claimed"], True)
        self.assertEqual(manager.cache.get(progress_key), stale)
        observation = manager.get_task_observation(identity.task_key)
        self.assertTrue(observation["terminal"])
        self.assertIsNone(observation["progress"])

    @override_settings(TASK_COORDINATOR_DATABASE_ALIAS="default")
    def test_guarded_lock_timeout_keeps_connection_and_allows_retry(self):
        """Send a cleanly rolled-back lock timeout to q2's retry monitor."""
        from django_q.monitor import monitor

        if connection.vendor != "postgresql":
            self.skipTest("Requires PostgreSQL lock timeout behaviour")
        manager = CoordinatorAsyncManager(coordination_config=CoordinatorConfig(enabled=True, database_alias="default"))
        Resource.objects.create(pk="locked-write")
        key = manager.launch(
            time_out_on_resource_lock, "locked-write", safe_replay=True,
            execution_options={"sync": False, "ack_failure": False},
        )
        broker = get_broker()
        receipt, package = broker.dequeue()[0]
        task = {**SignedPackage.loads(package), "ack_id": receipt}
        ready, release = Event(), Event()

        def hold_resource():
            """Keep the business row locked until the worker rolls back."""
            try:
                with transaction.atomic():
                    Resource.objects.select_for_update().get(pk="locked-write")
                    ready.set()
                    if not release.wait(8):
                        raise TimeoutError("The test did not release the business row.")
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as pool:
            holder = pool.submit(hold_resource)
            try:
                self.assertTrue(ready.wait(5), "The separate connection must hold the row lock")
                original_connection = connection.connection
                # q2 checks connection age when reading the receipt. Exercise its
                # usability check without closing purely because of connection age.
                with patch.object(connection, "close_at", None):
                    pre_execute.send(sender=None, task=task, func=task["func"])
                    task["result"] = task["func"](*task["args"], **task["kwargs"])
                    post_execute_in_worker.send(sender=None, task=task, func=task["func"])
                    self.assertIs(connection.connection, original_connection, "A clean rollback must keep the connection open")
            finally:
                release.set()
            holder.result(timeout=5)
        execution = Execution.objects.get(task_key=key)
        self.assertIsNotNone(Attempt.objects.get(pk=execution.current_attempt).ended_at)
        self.assertEqual(execution.state, "ended")
        self.assertIn("lock timeout", task["result"].message, "Exercise a database lock timeout rather than a callable error")
        task["stopped"] = timezone.now()
        completed = Queue()
        completed.put(task)
        completed.put("STOP")
        monitor(completed, broker)
        execution.refresh_from_db()
        self.assertEqual(execution.state, "retry_eligible")
        self.assertTrue(broker.get_connection().filter(pk=receipt).exists(), "A retryable failure must keep the receipt")

    @override_settings(TASK_COORDINATOR_DATABASE_ALIAS="default")
    def test_worker_suppresses_post_guard_database_failure(self):
        """Leave an already committed attempt to reconciliation if reporting fails."""
        if connection.vendor != "postgresql":
            self.skipTest("Requires PostgreSQL behavioural verification")
        manager = CoordinatorAsyncManager(coordination_config=CoordinatorConfig(enabled=True, database_alias="default"))
        key = manager.launch(save_covered_effect, "post-guard", execution_options={"sync": False})
        receipt, package = get_broker().dequeue()[0]
        task = {**SignedPackage.loads(package), "ack_id": receipt}
        with patch("powercrud.task_coordinator.database_execution.record_attempt_end", side_effect=OperationalError("Disconnected")):
            pre_execute.send(sender=None, task=task, func=task["func"])
            task["result"] = task["func"](*task["args"], **task["kwargs"])
            post_execute_in_worker.send(sender=None, task=task, func=task["func"])
            self.assertIsNone(connection.connection, "Post-guard failure must close the connection")
        self.assertNotIn("ack_id", task)
        self.assertTrue(Resource.objects.filter(pk="post-guard").exists(), "The committed write must survive")
        execution = Execution.objects.get(task_key=key)
        self.assertFalse(execution.evidence.get("outcome"), "Worker suppression must leave canonical outcome unset")

    @override_settings(TASK_COORDINATOR_DATABASE_ALIAS="default")
    def test_standalone_stop_reports_covered_rollback_with_unknown_wider_effects(self):
        """Report completed Stop only after the covered transaction rolls back."""
        if connection.vendor != "postgresql":
            self.skipTest("Requires PostgreSQL behavioural verification")
        manager = CoordinatorAsyncManager(coordination_config=CoordinatorConfig(enabled=True, database_alias="default"))
        key = manager.launch(stop_after_covered_write, "stopped-write", execution_options={"sync": False})
        _, package = get_broker().dequeue()[0]
        task = SignedPackage.loads(package)
        pre_execute.send(sender=None, task=task, func=task["func"])
        task["result"] = task["func"](*task["args"], **task["kwargs"])
        post_execute_in_worker.send(sender=None, task=task, func=task["func"])
        observed = manager.get_task_observation(key)
        self.assertEqual(observed["lifecycle_status"], "stopped")
        self.assertTrue(observed["outcome_unknown"], "Wider effects remain unknown")
        self.assertFalse(Resource.objects.filter(pk="stopped-write").exists(), "Covered writes must roll back")

    @override_settings(TASK_COORDINATOR_DATABASE_ALIAS="default")
    def test_unresolved_deadline_and_read_only_operator_listing(self):
        """Keep resources protected from first unresolved recovery through closure."""
        from powercrud.task_coordinator.database_execution import track_unresolved_attempt

        execution = self.prepare("unresolved", {"resource"})
        attempt = claim_execution("default", execution.pk, ttl=60, max_attempts=1)
        self.assertFalse(track_unresolved_attempt("default", execution.pk, attempt.pk, limit=900))
        attempt.refresh_from_db()
        self.assertIsNone(attempt.unresolved_at, "A healthy attempt cannot enter unresolved recovery")
        Attempt.objects.filter(pk=attempt.pk).update(lease_expires_at=Now() - timedelta(seconds=1))
        self.assertFalse(track_unresolved_attempt("default", execution.pk, attempt.pk, limit=900))
        attempt.refresh_from_db()
        first = attempt.unresolved_at
        self.assertEqual(attempt.unresolved_deadline - first, timedelta(seconds=900))
        with patch("django.utils.timezone.now", return_value=timezone.now() + timedelta(hours=2)):
            self.assertFalse(track_unresolved_attempt("default", execution.pk, attempt.pk, limit=900))
        output = StringIO()
        with CaptureQueriesContext(connection) as queries:
            call_command("list_unresolved_executions", namespace=execution.namespace, stdout=output)
        self.assertTrue(all(query["sql"].startswith("SELECT") for query in queries), "The listing must only read")
        listed = json.loads(output.getvalue())[0]
        self.assertTrue(listed["resources"][0]["matches"], "The listing must identify the held generation")
        Attempt.objects.filter(pk=attempt.pk).update(unresolved_deadline=Now())
        with patch("django.utils.timezone.now", return_value=timezone.now() - timedelta(hours=2)):
            self.assertTrue(track_unresolved_attempt("default", execution.pk, attempt.pk, limit=900, start=False))
        self.assertFalse(track_unresolved_attempt("default", execution.pk, attempt.pk, limit=900))
        execution.refresh_from_db()
        attempt.refresh_from_db()
        self.assertEqual(attempt.unresolved_at, first)
        self.assertEqual(execution.evidence["closure_reason"], "unresolved")
        self.assertEqual(Resource.objects.get(pk="resource").execution_id, execution.pk)
        self.assertFalse(admit_outcome("default", execution.pk, attempt.pk, {"status": "success"}))
        Resource.objects.filter(pk="resource").update(execution_id="replacement", generation=uuid4())
        output = StringIO()
        call_command("list_unresolved_executions", namespace=execution.namespace, stdout=output)
        listed = json.loads(output.getvalue())[0]
        self.assertFalse(listed["resources"][0]["matches"], "The command must report inconsistent ownership")
        self.assertEqual(listed["resources"][0]["execution"], "replacement")

    @override_settings(TASK_COORDINATOR_DATABASE_ALIAS="default")
    def test_busy_gate_closes_admission_but_keeps_protection(self):
        """Allow deadline closure while another connection still owns the write gate."""
        if connection.vendor != "postgresql":
            self.skipTest("Requires independent PostgreSQL connections")
        manager = CoordinatorAsyncManager(coordination_config=CoordinatorConfig(enabled=True, database_alias="default"))
        key = manager.launch(save_covered_effect, "unused", conflict_ids={"test.Book": {1}}, execution_options={"sync": False})
        execution = Execution.objects.get(task_key=key)
        attempt = claim_execution("default", execution.pk, ttl=60, max_attempts=1)
        ready, release = Event(), Event()

        def hold_gate():
            """Keep the gate busy until both recovery passes finish."""
            try:
                with transaction.atomic():
                    AttemptGate.objects.select_for_update().get(pk=attempt.pk)
                    ready.set()
                    if not release.wait(10):
                        raise TimeoutError("The test did not release the attempt gate.")
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as pool:
            holder = pool.submit(hold_gate)
            try:
                self.assertTrue(ready.wait(5), "The independent transaction must hold the gate")
                Attempt.objects.filter(pk=attempt.pk).update(lease_expires_at=Now())
                self.assertIn(key, manager.cleanup_completed_tasks()["uncertain"])
                attempt.refresh_from_db()
                self.assertIsNotNone(attempt.unresolved_at, "A busy gate must not prevent starting the recovery clock")
                Attempt.objects.filter(pk=attempt.pk).update(unresolved_deadline=Now())
                with self.assertLogs("powercrud.task_coordinator.manager", level="WARNING") as messages:
                    manager.cleanup_completed_tasks()
                self.assertIn("Closed unresolved task admission", messages.output[0])
                self.assertTrue(Resource.objects.filter(execution_id=execution.pk).exists(), "Closure must preserve protection")
                self.assertTrue(manager.get_task_observation(key)["outcome_unknown"])
            finally:
                release.set()
            holder.result(timeout=5)

        record_attempt_end(
            "default", execution.pk, attempt.pk,
            receipt=7, retry_failure={"message": "retry candidate"}, retry_ttl=60,
        )
        execution.refresh_from_db()
        self.assertTrue(execution.evidence["unresolved_closure"], "Exercise the current automatic closure marker")
        with patch.object(manager._q2_adapter, "dispatch_completion"):
            self.assertIn(key, manager.cleanup_completed_tasks()["cleaned"])
        self.assertFalse(Resource.objects.filter(execution_id=execution.pk).exists(), "Late matching end evidence permits ordinary release")
        execution.refresh_from_db()
        self.assertEqual(execution.evidence["outcome"]["reason"], "covered_rollback")
        self.assertTrue(execution.evidence["external_cleanup_pending"])
        self.assertTrue(execution.evidence["callback_skipped"])
        self.assertEqual(execution.evidence["closure_reason"], "unresolved")
        self.assertEqual(manager.get_task_observation(key)["lifecycle_status"], "failed")
        with patch.object(CoordinatorAsyncManager, "complete", autospec=True) as callback:
            manager.cleanup_completed_tasks()
            callback.assert_not_called()
        execution.refresh_from_db()
        self.assertFalse(execution.evidence["external_cleanup_pending"], "Late rollback must finish cleanup")
        self.assertEqual(execution.evidence["closure_reason"], "unresolved", "Cleanup must preserve closure evidence")
        self.assertFalse(observe_retry("default", execution.pk, attempt.pk, 7), "Late settlement must leave retry barred")
        self.assertIsNone(
            claim_execution("default", execution.pk, ttl=60, max_attempts=2),
            "Late settlement must leave claims barred",
        )

    @override_settings(TASK_COORDINATOR_DATABASE_ALIAS="default")
    def test_expired_settlement_requires_an_available_gate_and_covered_effects(self):
        """Keep protection for a live writer and for an uncovered fenced attempt."""
        if connection.vendor != "postgresql":
            self.skipTest("This automated test uses independent PostgreSQL connections.")
        manager = CoordinatorAsyncManager(coordination_config=CoordinatorConfig(enabled=True, database_alias="default"))
        for covered in (True, False):
            with self.subTest(covered=covered):
                key = manager.launch(save_covered_effect, "unused", conflict_ids={"test.Book": {int(covered) + 1}},
                                     execution_options={"sync": False})
                execution = Execution.objects.get(task_key=key)
                if covered:
                    execution.identity["execution"]["locator"]["supports_rollback_evidence"] = True
                    execution.save(update_fields=["identity"])
                attempt = claim_execution("default", execution.pk, ttl=60, max_attempts=1)
                Attempt.objects.filter(pk=attempt.pk).update(lease_expires_at=Now() - timedelta(seconds=1))
                ready, release = Event(), Event()

                def hold_gate():
                    """Keep the attempt gate locked on another connection."""
                    try:
                        with transaction.atomic():
                            AttemptGate.objects.select_for_update().get(pk=attempt.pk)
                            ready.set()
                            if not release.wait(10):
                                raise TimeoutError("The test did not release the gate.")
                    finally:
                        connections.close_all()

                if covered:
                    with ThreadPoolExecutor(max_workers=1) as pool:
                        holder = pool.submit(hold_gate)
                        try:
                            self.assertTrue(ready.wait(5), "The independent transaction must own the gate.")
                            summary = manager.cleanup_completed_tasks()
                            self.assertIn("gate could not be acquired", summary["uncertain"][key])
                            attempt.refresh_from_db()
                            self.assertNotIn("recovery_settlement", attempt.evidence)
                            self.assertTrue(Resource.objects.filter(execution_id=execution.pk).exists())
                        finally:
                            release.set()
                        holder.result(timeout=5)
                    self.assertIn(key, manager.cleanup_completed_tasks()["cleaned"])
                else:
                    summary = manager.cleanup_completed_tasks()
                    self.assertIn("Attempt end still requires", summary["uncertain"][key])
                    attempt.refresh_from_db()
                    self.assertNotIn("recovery_settlement", attempt.evidence)
                    self.assertEqual(attempt.evidence["effects"], "rolled_back")
                    self.assertIsNone(attempt.ended_at)
                    self.assertIsNotNone(AttemptGate.objects.get(pk=attempt.pk).barred_at)
                    self.assertTrue(Resource.objects.filter(execution_id=execution.pk).exists())

    def test_unresolved_deadline_is_checked_when_admitting_retry(self):
        """Protect a valid retry and refuse it at the unresolved cutoff."""
        from powercrud.task_coordinator.database_execution import track_unresolved_attempt

        execution = self.prepare("unresolved-retry", {"resource"})
        attempt = claim_execution("default", execution.pk, ttl=60, max_attempts=2)
        record_attempt_end("default", execution.pk, attempt.pk, receipt=7, retry_failure={"message": "retry"}, retry_ttl=30)
        self.assertEqual(recover_expired_attempt("default", execution.pk, attempt.pk), "rolled_back")
        self.assertFalse(track_unresolved_attempt("default", execution.pk, attempt.pk, limit=900))
        attempt.refresh_from_db()
        self.assertIsNone(attempt.unresolved_at, "A fenced failure with a valid receipt remains eligible for retry")
        self.assertTrue(observe_retry("default", execution.pk, attempt.pk, 7))
        Attempt.objects.filter(pk=attempt.pk).update(unresolved_at=Now(), unresolved_deadline=Now())
        self.assertIsNone(claim_execution("default", execution.pk, ttl=60, max_attempts=2), "Claim must enforce the cutoff even before the next reconciliation pass")
        self.assertTrue(track_unresolved_attempt("default", execution.pk, attempt.pk, limit=900, start=False))
        self.assertTrue(Resource.objects.filter(execution_id=execution.pk).exists(), "Closing admission must leave resources held")

    def test_admitted_outcome_survives_overdue_unresolved_recovery(self):
        """Keep the admitted outcome and obligations if resource release stalls."""
        from powercrud.task_coordinator.database_execution import track_unresolved_attempt

        execution = self.prepare("admitted-overdue", {"resource"})
        attempt = claim_execution("default", execution.pk, ttl=60, max_attempts=1)
        with guarded_write("default", attempt.pk, lambda: None):
            pass
        record_attempt_end("default", execution.pk, attempt.pk)
        self.assertEqual(recover_expired_attempt("default", execution.pk, attempt.pk), "committed")
        record = {"status": "success", "reason": "confirmed_commit"}
        self.assertTrue(admit_outcome("default", execution.pk, attempt.pk, record))
        with patch("powercrud.task_coordinator.database_execution.release_resources", side_effect=ResourceContention("Busy resource")):
            with self.assertRaises(ResourceContention):
                release_fenced_execution("default", execution.pk, attempt.pk)
        Attempt.objects.filter(pk=attempt.pk).update(
            lease_expires_at=Now(), unresolved_at=Now(), unresolved_deadline=Now(),
        )
        self.assertFalse(track_unresolved_attempt("default", execution.pk, attempt.pk, limit=900))
        execution.refresh_from_db()
        self.assertEqual(execution.state, "outcome_recorded")
        self.assertEqual(execution.evidence["outcome"], record)
        self.assertTrue(execution.evidence["publication_pending"])
        self.assertTrue(execution.evidence["external_cleanup_pending"])
        self.assertTrue(Resource.objects.filter(execution_id=execution.pk).exists(), "A stalled release must retain protection")

    @override_settings(TASK_COORDINATOR_DATABASE_ALIAS="default")
    def test_signed_deadline_uses_database_time_with_skewed_submitters(self):
        """Compare persisted and signed deadlines with the database clock."""
        if connection.vendor != "postgresql":
            self.skipTest("Requires PostgreSQL behavioural verification")
        manager = CoordinatorAsyncManager(coordination_config=CoordinatorConfig(enabled=True, database_alias="default"))
        broker = get_broker()
        for offset in (-7200, 7200):
            with self.subTest(offset=offset):
                application_now = timezone.now() + timedelta(seconds=offset)
                with (
                    patch("powercrud.task_coordinator.q2.time", SimpleNamespace(time=application_now.timestamp)),
                    patch("django.utils.timezone.now", return_value=application_now),
                ):
                    key = manager.launch(save_covered_effect, "clock-test", execution_options={"sync": False})
                execution = Execution.objects.annotate(database_now=Now()).get(task_key=key)
                self.assertAlmostEqual((execution.queue_deadline - execution.database_now).total_seconds(), 3600, delta=5)
                self.assertEqual(execution.envelope_deadline - execution.queue_deadline, timedelta(hours=1))
                receipts = broker.get_connection().filter(key=broker.list_key)
                package = SignedPackage.loads(receipts.latest("id").payload)
                locator = package["_coordinator_identity"]["execution"]["locator"]
                self.assertEqual(locator["claim_deadline"], execution.envelope_deadline.timestamp())

    @override_settings(TASK_COORDINATOR_DATABASE_ALIAS="default")
    def test_q2_timeout_override_is_rejected_before_reservation(self):
        """Use the resolved q2 option, including the override in q_options."""
        if connection.vendor != "postgresql":
            self.skipTest("Requires PostgreSQL behavioural verification")
        manager = CoordinatorAsyncManager(coordination_config=CoordinatorConfig(enabled=True, database_alias="default"))
        with self.assertRaisesRegex(AsyncConfigurationError, "strictly greater"):
            manager.launch(
                save_covered_effect, "timeout-test", task_key="timeout-test",
                conflict_ids={"test.Book": {1}},
                execution_options={"sync": False, "timeout": 20, "q_options": {"timeout": 60}},
            )
        self.assertFalse(Execution.objects.filter(task_key="timeout-test").exists(), "An invalid timeout must not create an execution")
        self.assertFalse(Resource.objects.filter(execution_id__isnull=False).exists(), "An invalid timeout must not reserve resources")

    @override_settings(TASK_COORDINATOR_DATABASE_ALIAS="default")
    def test_standalone_worker_reports_only_covered_rollback(self):
        """Keep outside effects unknown in the durable outcome and later polling."""
        if connection.vendor != "postgresql":
            self.skipTest("Requires PostgreSQL behavioural verification")
        manager = CoordinatorAsyncManager(coordination_config=CoordinatorConfig(enabled=True, database_alias="default"))
        name = manager.launch(
            fail_after_covered_write, "covered-write", execution_options={"sync": False, "ack_failure": True},
        )
        broker = get_broker()
        _, package = broker.dequeue()[0]
        task = SignedPackage.loads(package)
        pre_execute.send(sender=None, task=task, func=task["func"])
        task["result"] = task["func"](*task["args"], **task["kwargs"])
        task["success"] = True
        post_execute_in_worker.send(sender=None, task=task, func=task["func"])
        execution = Execution.objects.get(task_key=name)
        self.assertFalse(Resource.objects.filter(pk="covered-write").exists(), "The database write must roll back")
        self.assertIn("Wider effects are unknown", task["result"].message, "The worker result must disclose the limit of rollback evidence")
        self.assertEqual(execution.evidence["outcome"]["reason"], "covered_rollback", "The worker must retain only what was proven")
        observed = manager.get_task_observation(name)
        self.assertEqual(observed["reason"], "covered_rollback", "Polling must preserve the guarded boundary")
        self.assertTrue(observed["outcome_unknown"], "The status must preserve uncertainty about wider effects")

    def test_concurrent_first_use_refuses_without_duplicate_insert(self):
        """Pause an actual first insert before commit and contend on a second connection."""
        if connection.vendor != "postgresql":
            self.skipTest("Requires PostgreSQL nowait row locks")
        inserted, finish = Event(), Event()

        def pause_insert(execute, sql, params, many, context):
            """Hold the seed lock and the uncommitted resource insert."""
            result = execute(sql, params, many, context)
            if 'INSERT INTO "task_coordinator_resource"' in sql:
                inserted.set()
                if not finish.wait(8):
                    raise RuntimeError("The initializer was not released.")
            return result

        def initialize():
            """Run the shared initializer on an independent database connection."""
            try:
                with connections["default"].execute_wrapper(pause_insert):
                    initialize_resources("default", {"contended-first-use"})
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(initialize)
            try:
                self.assertTrue(inserted.wait(5), "The first initializer must pause after inserting")
                with self.assertRaises(ResourceContention):
                    initialize_resources("default", {"contended-first-use"})
                self.assertFalse(Resource.objects.filter(pk="contended-first-use").exists(), "The first insert must still be uncommitted")
            finally:
                finish.set()
            result.result(timeout=5)
        initialize_resources("default", {"contended-first-use"})
        self.assertEqual(Resource.objects.filter(pk="contended-first-use").count(), 1, "Both callers must converge on one resource")

    def prepare(self, key, resources, principal=None, *, pending_id=None):
        """Prepare an execution using a minimal identity fixture."""
        identity = SimpleNamespace(
            execution=SimpleNamespace(id=key, locator={"requester": principal}),
            task_key=key,
            to_mapping=lambda: {"task_key": key},
        )
        deadline = timezone.now() + timedelta(minutes=1)
        return prepare_execution(
            "default", namespace="tests", identity=identity, keys=resources,
            queue_deadline=deadline, envelope_deadline=deadline, pending_id=pending_id,
        )

    def test_conflicting_preparation_leaves_no_partial_ownership(self):
        """Abort both execution creation and ownership on overlap."""
        self.prepare("first", {"shared"})
        with self.assertRaises(ResourceContention):
            self.prepare("second", {"shared", "other"})
        self.assertFalse(Execution.objects.filter(pk="second").exists(), "Rejected execution must roll back")
        self.assertIsNone(Resource.objects.get(pk="other").execution_id, "Disjoint row must remain unowned")

    def test_resource_statement_chunks_keep_exact_ownership_and_rollback(self):
        """Lock and update all chunks within one exact-owner transaction."""
        from powercrud.task_coordinator.database_execution import check_attempt
        from powercrud.task_coordinator.database_resources import release_resources, reserve_resources

        if connection.vendor != "postgresql":
            self.skipTest("Requires independent NOWAIT row locks")
        keys = set("abcdef")
        updates, locks = [], []

        def capture(execute, sql, params, many, context):
            """Record resource statement sizes and fail a later update when requested."""
            if "task_coordinator_resource" in sql:
                if sql.lstrip().startswith("UPDATE"):
                    updates.append(tuple(params))
                    if len(updates) == 2 and fail_second:
                        raise OperationalError("later resource update failed")
                elif "FOR UPDATE" in sql:
                    locks.append(tuple(params))
            return execute(sql, params, many, context)

        with patch("powercrud.task_coordinator.database_resources.RESOURCE_STATEMENT_BINDS", 4):
            initialize_resources("default", keys)
            fail_second = True
            with self.assertRaisesRegex(OperationalError, "later resource update"), transaction.atomic(), connection.execute_wrapper(capture):
                reserve_resources("default", keys, "failed-reservation")
            self.assertEqual(locks, [("a", "b", "c", "d"), ("e", "f")], "Locks must follow global key order")
            self.assertEqual([len(params) for params in updates], [4, 4], "Budget must include both ownership binds")
            self.assertFalse(Resource.objects.filter(execution_id="failed-reservation").exists(), "An earlier update must roll back")

            execution = self.prepare("chunked-owner", keys)
            generation = Resource.objects.get(pk="a").generation
            attempt = claim_execution("default", execution.pk, ttl=60, max_attempts=1)
            with self.assertNumQueries(5):
                check_attempt("default", execution.pk, attempt.pk)
            Resource.objects.filter(pk="f").update(generation=uuid4())
            with self.assertRaises(ResourceContention):
                check_attempt("default", execution.pk, attempt.pk)
            with self.assertRaises(ResourceContention), transaction.atomic():
                release_resources("default", keys, execution.pk, generation)
            self.assertEqual(Resource.objects.filter(execution_id=execution.pk).count(), 6, "A mismatch in the last chunk must prevent release")
            Resource.objects.filter(pk="f").update(generation=generation)
            updates.clear()
            fail_second = False
            with transaction.atomic(), connection.execute_wrapper(capture):
                release_resources("default", keys, execution.pk, generation)
            # Django can emit the null ownership values as SQL literals or bind them.
            released_keys = [tuple(value for value in params if value is not None) for params in updates]
            self.assertEqual(released_keys, [("a", "b"), ("c", "d"), ("e", "f")], "Release must clear two ordered keys per chunk")
            self.assertTrue(all(len(params) <= 4 for params in updates), "Release must fit the statement bind budget")
            self.assertFalse(Resource.objects.filter(execution_id=execution.pk).exists(), "Release must clear all exact ownership")

    def test_chunked_ownership_excludes_override_during_guarded_checks(self):
        """Attempt an audited release between chunks at entry and final admission."""
        if connection.vendor != "postgresql":
            self.skipTest("Requires independent NOWAIT row locks")
        execution = self.prepare("chunked-gate", set("abcdef"))
        attempt = claim_execution("default", execution.pk, ttl=60, max_attempts=1)
        counts = []

        def override():
            """Try to release protection from a separate connection."""
            try:
                return release_fenced_execution(
                    "default", execution.pk, attempt.pk, actor="tester", reason="gate probe",
                )
            finally:
                connections.close_all()

        def capture(execute, sql, params, many, context):
            """Try the override after the first count in each checkpoint."""
            result = execute(sql, params, many, context)
            if "task_coordinator_resource" in sql and "COUNT(" in sql:
                counts.append(len(params))
                if len(counts) in (1, 4):
                    with self.assertRaises(ResourceContention):
                        pool.submit(override).result(timeout=5)
            return result

        with ThreadPoolExecutor(max_workers=1) as pool, patch(
            "powercrud.task_coordinator.database_resources.RESOURCE_STATEMENT_BINDS", 4,
        ), connection.execute_wrapper(capture):
            with guarded_attempt("default", execution.pk, attempt.pk):
                pass
        self.assertEqual(counts, [4] * 6, "Both checkpoints must count all three chunks")
        self.assertEqual(Resource.objects.filter(execution_id=execution.pk).count(), 6, "The gate must retain ownership")

    def test_chunked_renewal_excludes_fenced_release(self):
        """Prove renewal holds the execution row across the exact count."""
        if connection.vendor != "postgresql":
            self.skipTest("Requires independent NOWAIT row locks")
        execution = self.prepare("chunked-renewal", set("abcdef"))
        attempt = claim_execution("default", execution.pk, ttl=60, max_attempts=1)
        counts = []

        def override():
            """Run the real release with a bounded wait on the execution row."""
            def bound_wait(execute, sql, params, many, context):
                """Limit the wait only for the release's execution-row lock."""
                if "task_coordinator_execution" in sql and "FOR UPDATE" in sql:
                    execute("SET LOCAL lock_timeout = '100ms'", None, False, context)
                return execute(sql, params, many, context)

            try:
                with connection.execute_wrapper(bound_wait):
                    return release_fenced_execution(
                        "default", execution.pk, attempt.pk, actor="tester", reason="renewal probe",
                    )
            finally:
                connections.close_all()

        def capture(execute, sql, params, many, context):
            """Compete with renewal while later chunks have yet to run."""
            result = execute(sql, params, many, context)
            if "task_coordinator_resource" in sql and "COUNT(" in sql:
                counts.append(len(params))
                if len(counts) == 1:
                    with self.assertRaisesRegex(OperationalError, "lock timeout"):
                        pool.submit(override).result(timeout=5)
            return result

        with ThreadPoolExecutor(max_workers=1) as pool, patch(
            "powercrud.task_coordinator.database_resources.RESOURCE_STATEMENT_BINDS", 4,
        ), connection.execute_wrapper(capture):
            self.assertTrue(renew_attempt("default", execution.pk, attempt.pk, ttl=60), "The exact owner must renew")
        self.assertEqual(counts, [4] * 3, "Renewal must count all three chunks")
        self.assertEqual(Resource.objects.filter(execution_id=execution.pk).count(), 6, "Renewal must retain ownership")

    def test_database_write_checkpoint_observes_stop_after_local_wait(self):
        """Observe a Stop committed while local renewal is uncertain."""
        from powercrud.task_coordinator.context import get_current_task, task_context
        from powercrud.task_coordinator.database_execution import DatabaseLeaseReservations, StopRequested
        from powercrud.task_coordinator.lease import WorkerLease
        from powercrud.task_coordinator.write_protection import check_write_checkpoint

        execution = self.prepare("late-stop-checkpoint", {"resource"})
        attempt = claim_execution("default", execution.pk, ttl=60, max_attempts=1)
        lease = object.__new__(WorkerLease)
        lease.reservations = DatabaseLeaseReservations("default", execution.pk, 60)
        lease.attempt, lease.available, lease.lost = attempt.pk, Event(), Event()
        lease.cutoff = monotonic() + 10
        config = CoordinatorConfig(enabled=True, database_alias="default")

        def confirm_after_stop(timeout):
            """Release the local wait after a second connection commits Stop."""
            self.assertFalse(lease.available.is_set(), "The initial lease is uncertain")

            def stop():
                """Commit Stop independently of the writer checkpoint."""
                try:
                    return request_stop("default", execution.pk, attempt.pk)
                finally:
                    connections.close_all()

            with ThreadPoolExecutor(max_workers=1) as pool:
                self.assertEqual(pool.submit(stop).result(timeout=timeout), "accepted")
            lease.available.set()
            return True

        with task_context(execution.pk, coordination_config=config), patch.object(
            lease.available, "wait", side_effect=confirm_after_stop,
        ):
            get_current_task().lease = lease
            with self.assertRaises(StopRequested), self.assertNumQueries(3):
                check_write_checkpoint()
        self.assertFalse(lease.lost.is_set(), "Confirmed Stop is not loss of ownership")

    def test_database_write_checkpoint_error_escapes_and_rolls_back(self):
        """Compare the old early retry with the single late checkpoint's fail-closed path."""
        from powercrud.task_coordinator.context import get_current_task, task_context
        from powercrud.task_coordinator.database_execution import DatabaseLeaseReservations, check_attempt
        from powercrud.task_coordinator.lease import WorkerLease
        from powercrud.task_coordinator.exceptions import ReservationError
        from powercrud.task_coordinator.write_protection import check_write_checkpoint

        execution = self.prepare("error-checkpoint", {"resource"})
        attempt = claim_execution("default", execution.pk, ttl=60, max_attempts=1)
        lease = object.__new__(WorkerLease)
        lease.reservations = DatabaseLeaseReservations("default", execution.pk, 60)
        lease.task, lease.attempt = execution.pk, attempt.pk
        lease.available, lease.lost = Event(), Event()
        lease.cutoff = monotonic() + 10
        lease.available.set()
        lease.wake = SimpleNamespace(set=lease.available.set)
        read_path = "powercrud.task_coordinator.database_execution.check_attempt"

        with patch(read_path, side_effect=[OperationalError("probe failed"), None]) as early:
            start = monotonic()
            lease.check()
            early_seconds = monotonic() - start
        self.assertEqual(early.call_count, 2, "The existing ownership probe retries after confirmation")

        config = CoordinatorConfig(enabled=True, database_alias="default")
        with task_context(execution.pk, coordination_config=config):
            get_current_task().lease = lease
            with patch(read_path, side_effect=OperationalError("probe failed")) as late:
                start = monotonic()
                with self.assertRaises(OperationalError), transaction.atomic():
                    Resource.objects.create(pk="checkpoint-rollback")
                    check_write_checkpoint()
                late_seconds = monotonic() - start
            late.assert_called_once_with("default", execution.pk, attempt.pk)
            self.assertLess(late_seconds, 5, "A checkpoint read error must escape without waiting for renewal")
            self.assertFalse(Resource.objects.filter(pk="checkpoint-rollback").exists(), "The write must roll back")
            self.assertFalse(lease.lost.is_set(), "The database failure remains distinct from definitive loss")
            Resource.objects.filter(pk="resource").update(execution_id=None, generation=None)
            with self.assertRaises(ReservationError), patch(read_path, wraps=check_attempt) as check:
                check_write_checkpoint()
            check.assert_called_once()
            self.assertTrue(lease.lost.is_set(), "Definitive ownership loss must mark the lease lost")
        print(f"CHECKPOINT_ERROR injected early_retry_s={early_seconds:.6f} late_rollback_s={late_seconds:.6f}")

    @override_settings(TASK_COORDINATOR_DATABASE_ALIAS="default")
    def test_q2_delivery_uses_atomically_prepared_identity(self):
        """Exercise q2 signing and enqueue with the database preparation callback."""
        if connection.vendor != "postgresql":
            self.skipTest("Database delivery requires PostgreSQL")
        config = CoordinatorConfig(enabled=True, key_namespace="tests", database_alias="default")
        manager = CoordinatorAsyncManager(coordination_config=config)
        task_key = manager.launch(
            save_covered_effect, "covered-effect", conflict_ids={"tests.Item": {1}},
            execution_options={"sync": False, "ack_failure": True},
        )
        execution = Execution.objects.get(task_key=task_key)
        resource = resource_key(manager.conflict_model_prefix, "tests.Item", 1)
        broker = get_broker()
        payload = broker.get_connection().get(key=broker.list_key).payload
        delivered = SignedPackage.loads(payload)
        self.assertEqual(delivered["_coordinator_identity"], execution.identity, "The envelope must match durable identity")
        self.assertNotIn("guarded_alias", execution.identity["execution"]["locator"])
        delivered["_coordinator_identity"]["execution"]["locator"]["guarded_alias"] = None
        Execution.objects.filter(pk=execution.pk).update(identity=delivered["_coordinator_identity"])
        self.assertEqual(get_identity(config, task_key).execution.id, execution.pk, "Identity must be read from the write database")
        self.assertEqual(Resource.objects.get(pk=resource).execution_id, execution.pk, "The delivery must be reserved")
        worker = delivered["func"]
        pre_execute.send(sender=None, task=delivered, func=worker)
        result = worker(*delivered["args"], **delivered["kwargs"])
        delivered.update(result=result, success=True)
        post_execute_in_worker.send(sender=None, task=delivered, func=worker)
        self.assertEqual(result, "covered-effect", "A retained legacy locator key must not block the database worker")
        execution.refresh_from_db()
        gate = AttemptGate.objects.get(pk=execution.current_attempt)
        self.assertIsNotNone(gate.committed_at, "The guarded worker must leave a commit marker")
        self.assertTrue(Resource.objects.filter(pk="covered-effect").exists(), "The covered write must commit")
        self.assertIsNone(Resource.objects.get(pk=resource).execution_id, "The finished worker must release its reservation")

    def test_pending_access_promotes_only_for_matching_principal(self):
        """Keep the pending grant on failed preparation and consume it on success."""
        principal = ["auth.user", "1"]
        pending = PendingAccess.objects.create(namespace="tests", task_key="deferred", principal=principal)
        with self.assertRaises(ResourceContention):
            self.prepare("deferred", set(), ["auth.user", "2"], pending_id=pending.pk)
        with self.assertRaises(ResourceContention):
            self.prepare("deferred", set(), principal)
        self.assertTrue(PendingAccess.objects.filter(pk=pending.pk).exists(), "Pending access must survive rejection")
        self.prepare("deferred", set(), principal, pending_id=pending.pk)
        self.assertFalse(PendingAccess.objects.filter(pk=pending.pk).exists(), "Preparation must consume pending access")

    def test_submission_outcomes_match_exact_targets(self):
        """A rejected launch gives up only its own unclaimed reservation."""
        pending = PendingAccess.objects.create(namespace="tests", task_key="deferred", principal=None)
        record_submission_issue("default", "tests", "deferred", "rejected", pending_id=pending.pk + 1)
        pending.refresh_from_db()
        self.assertIsNone(pending.submission_issue, "A stale pending ID must leave the current submission alone")
        execution = self.prepare("deferred", {"protected"}, pending_id=pending.pk)
        record_submission_issue("default", "tests", "deferred", "rejected", execution_id=execution.pk)
        execution.refresh_from_db()
        self.assertEqual(execution.evidence["closure_reason"], "submission_rejected", "Rejection must be durable")
        self.assertIsNone(Resource.objects.get(pk="protected").execution_id, "Rejection must release ownership")
        self.assertIsNone(claim_execution("default", execution.pk, ttl=60, max_attempts=1), "Rejection must bar claim")

    def test_uncertain_submission_can_claim_and_late_rejection_cannot_release(self):
        """Retain ownership until the exact queued execution is admitted."""
        execution = self.prepare("uncertain", {"protected"})
        record_submission_issue("default", "tests", "uncertain", "uncertain", execution_id=execution.pk)
        attempt = claim_execution("default", execution.pk, ttl=60, max_attempts=1)
        self.assertIsNotNone(attempt, "Uncertainty must allow the first valid claim")
        admitted = record_submission_issue("default", "tests", "uncertain", "rejected", execution_id=execution.pk)
        self.assertTrue(admitted, "A late result must observe that the exact execution was admitted")
        self.assertEqual(Resource.objects.get(pk="protected").execution_id, execution.pk, "Claim must preserve ownership")

    def test_claim_orders_against_queued_closure(self):
        """Exercise both lock holders on independent PostgreSQL connections."""
        if connection.vendor != "postgresql":
            self.skipTest("Concurrent row locks require PostgreSQL")

        for operation in ("rejection", "cancel", "expiry"):
            for claim_first in (True, False):
                with self.subTest(operation=operation, claim_first=claim_first):
                    execution = self.prepare(f"{operation}-{claim_first}", {"protected"})
                    starting = Event()

                    def claim():
                        """Try admitting this exact delivery."""
                        return claim_execution("default", execution.pk, ttl=60, max_attempts=1)

                    def close():
                        """Apply the contender using the ordinary transition."""
                        if operation == "rejection":
                            return record_submission_issue(
                                "default", "tests", execution.task_key, "rejected", execution_id=execution.pk,
                            )
                        if operation == "cancel":
                            return request_stop("default", execution.pk, None)
                        Execution.objects.filter(pk=execution.pk).update(queue_deadline=timezone.now() - timedelta(seconds=1))
                        return expire_queued_execution("default", execution.pk)

                    def contend():
                        """Start the competing transition on another connection."""
                        try:
                            starting.set()
                            return close() if claim_first else claim()
                        finally:
                            connections["default"].close()

                    with ThreadPoolExecutor(max_workers=1) as pool:
                        with transaction.atomic():
                            if claim_first:
                                self.assertIsNotNone(claim(), "The first transaction must admit the delivery")
                            else:
                                close()
                            competing = pool.submit(contend)
                            self.assertTrue(starting.wait(5), "The other connection must start before lock release")
                        competing.result(timeout=5)
                    execution.refresh_from_db()
                    self.assertEqual(execution.claim_count, int(claim_first), "The first transition controls admission")
                    owner = Resource.objects.get(pk="protected").execution_id
                    self.assertEqual(owner, execution.pk if claim_first else None, "Only a successful closure releases ownership")
                    if claim_first:
                        record_attempt_end("default", execution.pk, execution.current_attempt)
                        recover_expired_attempt("default", execution.pk, execution.current_attempt)
                        release_fenced_execution("default", execution.pk, execution.current_attempt)

    def test_commit_and_fence_prevent_later_entry(self):
        """Keep the marker after commit and refuse re-entry after reconciliation."""
        execution = self.prepare("first", set())
        with transaction.atomic():
            attempt = create_attempt("default", execution, lease_expires_at=None)
        with guarded_write("default", attempt.pk, lambda: None):
            Resource.objects.create(pk="effect")
        committed = reconcile_gate("default", attempt.pk, lambda marker: marker)
        self.assertTrue(committed, "Recovery must see evidence from the completed write")
        self.assertIsNotNone(AttemptGate.objects.get(pk=attempt.pk).barred_at, "Fence must be durable")
        with self.assertRaises(ResourceContention):
            with guarded_write("default", attempt.pk, lambda: None):
                self.fail("A reconciled attempt must never re-enter")

    @override_settings(TASK_COORDINATOR_DATABASE_ALIAS="default")
    def test_guard_requires_nowait_and_read_committed(self):
        """Refuse a connection before launch when it cannot honor the guard protocol."""
        if connection.vendor != "postgresql":
            self.skipTest("Requires PostgreSQL connection settings")
        with patch.object(connection.features, "has_select_for_update_nowait", False):
            with self.assertRaisesRegex(AsyncConfigurationError, "fail-fast row locking"):
                validate_database_alias("default")
        with patch.dict(connection.settings_dict["OPTIONS"], {"isolation_level": "unsupported"}):
            with self.assertRaisesRegex(AsyncConfigurationError, "Read Committed"):
                validate_database_alias("default")

    def test_stop_and_retry_use_the_exact_current_attempt(self):
        """Each ordering admits only the transition that owns the current attempt."""
        for stop_first in (True, False):
            with self.subTest(stop_first=stop_first):
                execution = self.prepare(f"retry-{stop_first}", set())
                first = claim_execution("default", execution.pk, ttl=60, max_attempts=2)
                record_attempt_end(
                    "default", execution.pk, first.pk, receipt=42, retry_failure={"message": "failed"}, retry_ttl=60,
                )
                recover_expired_attempt("default", execution.pk, first.pk)
                self.assertFalse(observe_retry("default", execution.pk, first.pk, 41), "A different receipt must not open retry")
                self.assertTrue(observe_retry("default", execution.pk, first.pk, 42), "Matching fenced failure must open retry")
                self.assertIsNone(claim_execution("default", execution.pk, ttl=60, max_attempts=1), "Exhausted budget must bar retry")
                if connection.vendor != "postgresql":
                    continue
                starting = Event()

                def run_loser():
                    """Start the competing command on an independent connection."""
                    try:
                        starting.set()
                        if stop_first:
                            return claim_execution("default", execution.pk, ttl=60, max_attempts=2)
                        return request_stop("default", execution.pk, first.pk)
                    finally:
                        connections.close_all()

                with ThreadPoolExecutor(max_workers=1) as pool:
                    with transaction.atomic():
                        if stop_first:
                            self.assertEqual(request_stop("default", execution.pk, first.pk), "accepted", "Stop must win before retry")
                        else:
                            retry = claim_execution("default", execution.pk, ttl=60, max_attempts=2)
                            self.assertIsNotNone(retry, "Open retry must admit a new attempt")
                        loser = pool.submit(run_loser)
                        self.assertTrue(starting.wait(5), "The competing command must start before lock release")
                    self.assertEqual(loser.result(timeout=5), None if stop_first else "stale", "Only the current transition may win")

    def test_operator_closure_orders_against_canonical_outcome(self):
        """Only completion admitted before closure can create callback obligations."""
        for close_first in (True, False):
            with self.subTest(close_first=close_first):
                execution = self.prepare(f"closure-{close_first}", set())
                attempt = claim_execution("default", execution.pk, ttl=60, max_attempts=1)
                record_attempt_end("default", execution.pk, attempt.pk)
                recover_expired_attempt("default", execution.pk, attempt.pk)
                if close_first:
                    close_execution_admission("default", execution.pk, "operator")
                admitted = admit_outcome("default", execution.pk, attempt.pk, {"status": "failed"})
                self.assertEqual(admitted, not close_first, "The first transition must control outcome admission")
                close_execution_admission("default", execution.pk, "operator")
                execution.refresh_from_db()
                self.assertEqual(bool(execution.evidence.get("outcome")), not close_first, "Closure must preserve the prior decision")
                self.assertEqual(bool(execution.evidence.get("external_cleanup_pending")), not close_first, "Only an admitted result creates obligations")

    def test_manual_reason_does_not_start_automatic_outcome_admission(self):
        """Keep operator closure distinct even when its free-text reason is unresolved."""
        execution = self.prepare("manual-unresolved", set())
        attempt = claim_execution("default", execution.pk, ttl=60, max_attempts=1)
        record_attempt_end("default", execution.pk, attempt.pk)
        self.assertEqual(recover_expired_attempt("default", execution.pk, attempt.pk), "rolled_back")
        Attempt.objects.filter(pk=attempt.pk).update(unresolved_at=Now(), unresolved_deadline=Now())
        close_execution_admission("default", execution.pk, "unresolved")
        self.assertFalse(admit_outcome("default", execution.pk, attempt.pk, {"reason": "covered_rollback"}))
        self.assertTrue(release_fenced_execution("default", execution.pk, attempt.pk))

    def test_guarded_write_owns_outer_transaction_across_savepoints(self):
        """Keep the marker on outer commit and roll it back with the outer write."""
        execution = self.prepare("savepoints", set())
        attempt = claim_execution("default", execution.pk, ttl=60, max_attempts=1)
        with transaction.atomic(), self.assertRaisesRegex(RuntimeError, "own outer transaction"):
            with guarded_write("default", attempt.pk, lambda: None):
                self.fail("A caller-owned transaction must refuse entry")
        with self.assertRaisesRegex(ValueError, "outer rollback"):
            with guarded_write("default", attempt.pk, lambda: None):
                Resource.objects.create(pk="outer")
                raise ValueError("outer rollback")
        self.assertFalse(Resource.objects.filter(pk="outer").exists(), "Outer rollback must remove the business write")
        self.assertIsNone(AttemptGate.objects.get(pk=attempt.pk).committed_at, "Outer rollback must remove the marker")
        with guarded_write("default", attempt.pk, lambda: None):
            with self.assertRaisesRegex(ValueError, "inner rollback"):
                with transaction.atomic():
                    Resource.objects.create(pk="inner")
                    raise ValueError("inner rollback")
            Resource.objects.create(pk="survives")
        self.assertFalse(Resource.objects.filter(pk="inner").exists(), "The savepoint must roll back its own row")
        self.assertTrue(Resource.objects.filter(pk="survives").exists(), "The outer write must still commit")
        self.assertIsNotNone(AttemptGate.objects.get(pk=attempt.pk).committed_at, "Outer commit must include the marker")

    def test_recovery_reads_a_commit_that_returned_an_error(self):
        """Settle ambiguous commit from durable evidence and refuse stale re-entry."""
        execution = self.prepare("ambiguous", {"resource"})
        attempt = claim_execution("default", execution.pk, ttl=60, max_attempts=1)
        commit = connection.commit

        def lost_commit_reply():
            """Commit successfully before injecting the connection error."""
            commit()
            raise OperationalError("Commit reply lost")

        with patch.object(connection, "commit", side_effect=lost_commit_reply):
            with self.assertRaisesRegex(OperationalError, "Commit reply lost"):
                with guarded_write("default", attempt.pk, lambda: None):
                    Resource.objects.create(pk="ambiguous-effect")
        record_attempt_end("default", execution.pk, attempt.pk)
        with patch.object(connection, "commit", side_effect=OperationalError("Recovery did not commit")):
            with self.assertRaisesRegex(OperationalError, "Recovery did not commit"):
                recover_expired_attempt("default", execution.pk, attempt.pk)
        self.assertIsNone(AttemptGate.objects.get(pk=attempt.pk).barred_at, "Failed recovery must leave its fence unresolved")
        self.assertEqual(Resource.objects.get(pk="resource").execution_id, execution.pk, "Failed recovery must retain ownership")
        self.assertEqual(recover_expired_attempt("default", execution.pk, attempt.pk), "committed", "Recovery must discover the marker")
        self.assertTrue(Resource.objects.filter(pk="ambiguous-effect").exists(), "The covered write must match the marker")
        self.assertTrue(release_fenced_execution("default", execution.pk, attempt.pk), "Only the durable fence may permit release")

    def test_manager_fences_writer_after_connection_loss(self):
        """A lost PostgreSQL connection must roll back its still-open business transaction."""
        if connection.vendor != "postgresql":
            self.skipTest("Requires independent PostgreSQL connections")
        config = CoordinatorConfig(enabled=True, key_namespace="tests", database_alias="default")
        manager = CoordinatorAsyncManager(coordination_config=config)
        identity = TaskIdentity("lost-writer", manager.get_manager_spec(), config.to_snapshot(), ExecutionRef(id="lost-writer"))
        deadline = timezone.now() + timedelta(minutes=1)
        execution = prepare_execution(
            "default", namespace="tests", identity=identity, keys={"resource"},
            queue_deadline=deadline, envelope_deadline=deadline,
        )
        attempt = claim_execution("default", execution.pk, ttl=60, max_attempts=1)

        def lose_connection():
            """Exit without reporting attempt end after dropping the write connection."""
            try:
                with self.assertRaises(OperationalError):
                    with guarded_write("default", attempt.pk, lambda: None):
                        Resource.objects.create(pk="lost-effect")
                        connections["default"].close()
                        raise OperationalError("Writer disconnected")
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(lose_connection).result(timeout=8)
        Attempt.objects.filter(pk=attempt.pk).update(lease_expires_at=Now() - timedelta(seconds=1))
        summary = manager.cleanup_completed_tasks()
        self.assertIn(identity.task_key, summary["uncertain"], "Missing attempt-end evidence must retain protection")
        gate = AttemptGate.objects.get(pk=attempt.pk)
        self.assertIsNotNone(gate.barred_at, "Recovery must bar the old writer")
        self.assertIsNone(gate.committed_at, "Lost connection must leave no commit marker")
        self.assertFalse(Resource.objects.filter(pk="lost-effect").exists(), "Uncommitted work must roll back")
        override = manager.force_cleanup_task(
            identity.task_key, actor="tester", reason="connection lost", release_despite_unknown_effects=True,
        )
        self.assertEqual(override["status"], "cleaned", "Audited override must release the fenced attempt")
        replacement = self.prepare("replacement", {"resource"})
        manager.force_cleanup_task(identity.task_key, actor="tester", reason="repeated", release_despite_unknown_effects=True)
        self.assertEqual(Resource.objects.get(pk="resource").execution_id, replacement.pk, "Repeated cleanup must preserve replacement ownership")

    def test_claim_and_renew_require_current_ownership(self):
        """Suppress duplicate claims and reject renewal after ownership changes."""
        execution = self.prepare("first", {"resource"})
        attempt = claim_execution("default", execution.pk, ttl=60, max_attempts=2)
        self.assertIsNotNone(attempt, "Prepared work must be admissible")
        self.assertIsNone(claim_execution("default", execution.pk, ttl=60, max_attempts=2), "Duplicate must not claim")
        self.assertTrue(renew_attempt("default", execution.pk, attempt.pk, ttl=60), "Exact owner must renew")
        Resource.objects.filter(pk="resource").update(execution_id=None)
        self.assertFalse(renew_attempt("default", execution.pk, attempt.pk, ttl=60), "Lost ownership must prevent renewal")

    def test_recovery_cannot_fence_a_worker_with_an_open_write(self):
        """Prove the open gate excludes recovery while permitting lease renewal."""
        if connection.vendor != "postgresql":
            self.skipTest("Requires PostgreSQL row locks")
        execution = self.prepare("first", {"resource"})
        attempt = claim_execution("default", execution.pk, ttl=60, max_attempts=1)
        entered = Event()
        finish = Event()

        def write():
            """Hold the gate on a separate connection until the test releases it."""
            try:
                with guarded_write("default", attempt.pk, lambda: None):
                    Resource.objects.create(pk="effect")
                    entered.set()
                    if not finish.wait(10):
                        raise RuntimeError("Test did not release the writer")
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as executor:
            writer = executor.submit(write)
            try:
                self.assertTrue(entered.wait(5), "Worker must acquire its gate")
                self.assertTrue(renew_attempt("default", execution.pk, attempt.pk, ttl=60), "Renewal must proceed")
                self.assertEqual(
                    request_stop("default", execution.pk, attempt.pk), "accepted",
                    "Stop must proceed while the worker holds its gate",
                )
                with self.assertRaises(ResourceContention):
                    reconcile_gate("default", attempt.pk, lambda marker: marker)
                with self.assertRaises(ResourceContention):
                    release_fenced_execution("default", execution.pk, attempt.pk, actor="tester", reason="busy gate")
                self.assertEqual(Resource.objects.get(pk="resource").execution_id, execution.pk, "A busy gate must retain ownership even for override")
            finally:
                finish.set()
            writer.result(timeout=5)
        self.assertTrue(reconcile_gate("default", attempt.pk, lambda marker: marker), "Recovery must see the commit")
        self.assertTrue(Resource.objects.filter(pk="effect").exists(), "Covered mutation must be committed")

    def test_queued_cancellation_releases_before_claim(self):
        """Close queued admission and release exact ownership together."""
        execution = self.prepare("first", {"resource"})
        self.assertEqual(request_stop("default", execution.pk, None), "cancelled", "Queued execution must cancel")
        self.assertIsNone(claim_execution("default", execution.pk, ttl=60, max_attempts=1), "Cancelled work must not claim")
        self.assertIsNone(Resource.objects.get(pk="resource").execution_id, "Cancelled work must release ownership")

    def test_expired_attempt_recovery_records_commit_and_bars_return(self):
        """Recover a commit even when the worker did not report its result."""
        execution = self.prepare("first", {"resource"})
        attempt = claim_execution("default", execution.pk, ttl=60, max_attempts=2)
        with guarded_attempt("default", execution.pk, attempt.pk):
            Resource.objects.create(pk="effect")
        self.assertIsNone(
            recover_expired_attempt("default", execution.pk, attempt.pk),
            "Recovery must leave a still-admitted attempt alone",
        )
        Attempt.objects.filter(pk=attempt.pk).update(lease_expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(
            recover_expired_attempt("default", execution.pk, attempt.pk), "committed",
            "Recovery must read the exact attempt's committed marker",
        )
        execution.refresh_from_db()
        self.assertEqual(execution.state, "outcome_recorded", "A committed execution must close retry admission")
        self.assertTrue(
            release_fenced_execution("default", execution.pk, attempt.pk),
            "A recovered commit can release its exact resources",
        )
        replacement = self.prepare("replacement", {"resource"})
        self.assertTrue(release_fenced_execution("default", execution.pk, attempt.pk), "Old release must be idempotent")
        self.assertEqual(
            Resource.objects.get(pk="resource").execution_id, replacement.pk,
            "Repeated release must preserve replacement ownership",
        )
        with self.assertRaises(ResourceContention):
            with guarded_attempt("default", execution.pk, attempt.pk):
                self.fail("A recovered attempt cannot enter the writer again")

    def test_manager_reconciles_unreported_database_commit(self):
        """Discover an expired attempt without a cache registry or q2 result."""
        config = CoordinatorConfig(enabled=True, key_namespace="tests", database_alias="default")
        manager = CoordinatorAsyncManager(coordination_config=config)
        identity = TaskIdentity(
            "unreported", manager.get_manager_spec(), config.to_snapshot(),
            ExecutionRef("q2", "unreported", {"cached": True}),
        )
        deadline = timezone.now() + timedelta(minutes=1)
        execution = prepare_execution(
            "default", namespace="tests", identity=identity, keys={"resource"},
            queue_deadline=deadline, envelope_deadline=deadline,
        )
        attempt = claim_execution("default", execution.pk, ttl=60, max_attempts=1)
        with guarded_attempt("default", execution.pk, attempt.pk):
            Resource.objects.create(pk="effect")
        Attempt.objects.filter(pk=attempt.pk).update(lease_expires_at=timezone.now() - timedelta(seconds=1))
        with patch("powercrud.task_coordinator.q2.fetch_cached", return_value=None) as cached_result:
            self.assertEqual(manager._q2_adapter.lookup(identity.execution).kind, "missing")
            cached_result.assert_called_once()
            result = manager.cleanup_completed_tasks()
            cached_result.assert_called_once()
        self.assertIn("unreported", result["cleaned"], "Manager must discover and release the recovered commit")
        self.assertIsNone(Resource.objects.get(pk="resource").execution_id, "Recovery must safely release ownership")
        execution = Execution.objects.get(pk=identity.execution.id)
        self.assertEqual(execution.evidence["outcome"]["status"], "success", "The recovered commit must produce a canonical outcome")

    def test_manager_releases_expired_zero_claim_execution(self):
        """Expiry fences admission and releases the resource without a delivery."""
        execution = self.prepare("expired", {"resource"})
        Execution.objects.filter(pk=execution.pk).update(queue_deadline=timezone.now() - timedelta(seconds=1))
        manager = CoordinatorAsyncManager(coordination_config=CoordinatorConfig(
            enabled=True, key_namespace="tests", database_alias="default",
        ))
        result = manager.cleanup_completed_tasks()
        self.assertIn("expired", result["cleaned"], "Database reconciliation must find expired queued work")
        self.assertIsNone(claim_execution("default", execution.pk, ttl=60, max_attempts=1), "Expired work must never claim")
        self.assertIsNone(Resource.objects.get(pk="resource").execution_id, "Expired work must release the exact owner")

    def test_manager_checks_expiry_after_getting_execution_lock(self):
        """A queue deadline that passes during lock contention must close admission."""
        if connection.vendor != "postgresql":
            self.skipTest("Blocking row locks require PostgreSQL")
        execution = self.prepare("expiry-lock", {"resource"})
        manager = CoordinatorAsyncManager(coordination_config=CoordinatorConfig(
            enabled=True, key_namespace="tests", database_alias="default",
        ))
        attempting_lock = Event()
        rows = Execution.objects.filter(pk=execution.pk)

        def reconcile():
            """Run the manager on an independently connected transaction."""
            def signal_lock(execute, sql, params, many, context):
                """Signal immediately before the manager's locking statement."""
                if "FOR UPDATE" in sql:
                    attempting_lock.set()
                return execute(sql, params, many, context)

            try:
                with connections["default"].execute_wrapper(signal_lock):
                    return manager.cleanup_completed_tasks()
            finally:
                connections["default"].close()

        rows.update(queue_deadline=Now() + timedelta(seconds=2))
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                rows.select_for_update().get()
                result = pool.submit(reconcile)
                self.assertTrue(attempting_lock.wait(5), "Reconciliation must reach the contested execution lock")
                self.assertTrue(rows.filter(queue_deadline__gt=Now()).exists(), "The lock attempt must start before expiry")
                limit = monotonic() + 5
                while rows.filter(queue_deadline__gt=Now()).exists():
                    self.assertLess(monotonic(), limit, "The database clock must pass the queue deadline")
                    Event().wait(0.02)
            self.assertIn(execution.task_key, result.result(timeout=5)["cleaned"], "Expiry after locking must close the execution")
        self.assertIsNone(Resource.objects.get(pk="resource").execution_id, "Expiry must release the matching resource")

    def test_force_cleanup_keeps_ownership_until_explicit_override(self):
        """Exercise the normal operator entry point and its exact-owner audit."""
        config = CoordinatorConfig(enabled=True, key_namespace="tests", database_alias="default")
        manager = CoordinatorAsyncManager(coordination_config=config)
        identity = TaskIdentity("force", manager.get_manager_spec(), config.to_snapshot(), ExecutionRef(id="force"))
        deadline = timezone.now() + timedelta(minutes=1)
        execution = prepare_execution(
            "default", namespace="tests", identity=identity, keys={"resource"},
            queue_deadline=deadline, envelope_deadline=deadline,
        )
        attempt = claim_execution("default", execution.pk, ttl=60, max_attempts=1)
        self.assertEqual(manager.force_cleanup_task("force", reason="pause")["status"], "uncertain")
        self.assertEqual(Resource.objects.get(pk="resource").execution_id, execution.pk)
        override = manager.force_cleanup_task(
            "force", reason="confirmed operator request", actor="operator", release_despite_unknown_effects=True,
        )
        self.assertEqual(override["status"], "cleaned")
        execution.refresh_from_db()
        self.assertEqual(execution.evidence["release_override"]["attempt"], attempt.pk)
        self.assertIsNone(Resource.objects.get(pk="resource").execution_id)

    def test_ordinary_write_excludes_overlapping_preparation(self):
        """Both submission and an ordinary writer use the same resource lock."""
        if connection.vendor not in {"postgresql", "microsoft", "mssql"}:
            self.skipTest("Requires a database acceptance environment")

        def submit():
            """Attempt preparation on a different connection from the edit."""
            try:
                with self.assertRaises(ResourceContention):
                    self.prepare("overlap", {"resource"})
                self.prepare("disjoint", {"other-resource"})
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as executor:
            with ordinary_write("default", {"resource"}):
                executor.submit(submit).result(timeout=5)
        self.prepare("later", {"resource"})
        with self.assertRaises(ResourceContention):
            with ordinary_write("default", {"resource"}):
                self.fail("An ordinary writer cannot enter on a reserved resource")
        with transaction.atomic():
            with ordinary_write("default", {"first-use-in-transaction"}):
                self.assertTrue(
                    Resource.objects.filter(pk="first-use-in-transaction").exists(),
                    "The writer must see the independently created resource",
                )

    def test_dynamic_conflict_rolls_back_earlier_mutations(self):
        """A failed descendant acquisition rolls back the full guarded write."""
        if connection.vendor != "postgresql":
            self.skipTest("Requires an independent connection for first-use rows")
        execution = self.prepare("first", {"root"})
        self.prepare("second", {"occupied-child"})
        attempt = claim_execution("default", execution.pk, ttl=60, max_attempts=1)
        with self.assertRaises(ResourceContention):
            with guarded_attempt("default", execution.pk, attempt.pk) as protect:
                Resource.objects.create(pk="effect")
                protect({"free-child"})
                protect({"occupied-child"})
        self.assertFalse(Resource.objects.filter(pk="effect").exists(), "The earlier mutation must roll back")
        self.assertIsNone(Resource.objects.get(pk="free-child").execution_id, "The added reservation must roll back")
        self.assertIsNone(AttemptGate.objects.get(pk=attempt.pk).committed_at, "Rollback must leave no commit marker")
