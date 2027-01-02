"""Exercise launch ordering across an isolated q2 ORM queue and worker process."""

import os
import subprocess
import sys
import uuid
from contextlib import closing
from datetime import timedelta
from multiprocessing import get_context
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest.mock import patch

from django.conf import settings
from django.db import connection
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from coordinator_tests.managers import CoordinatorAsyncManager, CoordinatorTrackingManager, ReceiptRecordingManager
from coordinator_tests.testapp.models import AsyncTaskRecord, Book
from coordinator_tests.workers import run_q2_receipt_monitor, run_q2_receipt_worker
from powercrud.task_coordinator.tracking import AsyncDashboardConfig


class TestLaunchDelivery(TransactionTestCase):
    """Use the real ORM broker and run q2 worker and monitor in a child process."""

    @override_settings(TASK_COORDINATOR_DATABASE_ALIAS="default")
    def test_retirement_defers_until_orm_submitter_returns(self):
        """Keep the full execution before the insert and after an unconfirmed insert."""
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        from django.db import connections
        from django_q.brokers.orm import ORM
        from django_q.models import OrmQ
        from powercrud.task_coordinator.config import CoordinatorConfig
        from powercrud.task_coordinator.models import CoordinationLock, Execution

        if connection.vendor != "postgresql":
            self.skipTest("Database coordination requires PostgreSQL")
        CoordinationLock.objects.get_or_create(pk=1)
        manager = CoordinatorAsyncManager(coordination_config=CoordinatorConfig(enabled=True, database_alias="default"))
        before_insert, allow_insert, after_insert, allow_return = (Event() for _ in range(4))
        enqueue = ORM.enqueue
        key = uuid.uuid4().hex

        def held_enqueue(broker, package):
            """Expose both sides of the real broker write to recovery."""
            before_insert.set()
            if not allow_insert.wait(10):
                raise TimeoutError("Test did not release the ORM insert")
            receipt = enqueue(broker, package)
            after_insert.set()
            if not allow_return.wait(10):
                raise TimeoutError("Test did not release the ORM response")
            return receipt

        def submit():
            """Launch on an independent database connection."""
            try:
                return manager.launch("coordinator_tests.workers.tracked_progress_worker", "/unused",
                                      task_key=key, execution_options={"sync": False})
            finally:
                connections.close_all()

        with patch.object(ORM, "enqueue", held_enqueue), ThreadPoolExecutor(max_workers=1) as pool:
            launched = pool.submit(submit)
            try:
                self.assertTrue(before_insert.wait(10), "The publisher must reach the pre-insert barrier")
                row = Execution.objects.get(task_key=key)
                past = timezone.now() - timedelta(days=2)
                Execution.objects.filter(pk=row.pk).update(queue_deadline=past, envelope_deadline=past)
                manager.cleanup_completed_tasks()
                Execution.objects.filter(pk=row.pk).update(closed_at=past)
                self.assertIn("Submission settlement", manager.cleanup_completed_tasks()["uncertain"][key])
                self.assertFalse(OrmQ.objects.exists(), "No receipt can stand in for publisher settlement")
                allow_insert.set()
                self.assertTrue(after_insert.wait(10), "The publisher must reach the post-insert barrier")
                self.assertTrue(OrmQ.objects.exists(), "The real ORM insert must be visible before response")
                self.assertIn("Submission settlement", manager.cleanup_completed_tasks()["uncertain"][key])
            finally:
                allow_insert.set()
                allow_return.set()
            self.assertEqual(launched.result(timeout=10), key)
        self.assertIn("matching ORM", manager.cleanup_completed_tasks()["uncertain"][key])

    @override_settings(TASK_COORDINATOR_DATABASE_ALIAS="default")
    def test_retirement_orders_real_orm_receipts_and_late_worker_copies(self):
        """Exercise receipt disposal and the post-commit lock probe without Redis."""
        self._check_retirement_receipts(use_redis=False)

    @override_settings(TASK_COORDINATOR_DATABASE_ALIAS="default")
    def test_retirement_orders_real_redis_receipts_and_late_worker_copies(self):
        """Exercise queued, dequeued and lost Redis deliveries."""
        self._check_retirement_receipts(use_redis=True)

    def _check_retirement_receipts(self, *, use_redis):
        """Use one delivery harness for the two broker contracts."""
        from concurrent.futures import ThreadPoolExecutor
        from django.db import connections, transaction
        from django_q.brokers import get_broker
        from django_q.brokers.redis_broker import Redis
        from django_q.conf import Conf
        from django_q.models import OrmQ, Task
        from powercrud.task_coordinator.config import CoordinatorConfig
        from powercrud.task_coordinator.exceptions import SubmissionRejected
        from powercrud.task_coordinator.models import CoordinationLock, Execution

        if connection.vendor != "postgresql" and (use_redis or connection.vendor not in {"microsoft", "mssql"}):
            self.skipTest("This receipt probe requires a verified test backend")
        CoordinationLock.objects.get_or_create(pk=1)
        broker = get_broker()
        processes = get_context("spawn")
        db_name = connection.settings_dict["NAME"]

        def deliver(package, receipt, *, before_monitor=None, redis_queue=None):
            """Send a broker copy through the existing worker and monitor harness."""
            output = processes.Queue()
            worker = processes.Process(
                target=run_q2_receipt_worker, args=(package, receipt, output, settings.TEST_CACHE_DIR),
                kwargs={"database_name": db_name, "coordinator_alias": "default"},
            )
            worker.start()
            try:
                result = output.get(timeout=15)
                self.assertNotIn("ack_id", result, "A suppressed result cannot pass a receipt to the monitor")
                if before_monitor is not None:
                    before_monitor()
                monitor = processes.Process(
                    target=run_q2_receipt_monitor, args=(result, db_name), kwargs={"redis_queue": redis_queue},
                )
                monitor.start()
                try:
                    monitor.join(10)
                    self.assertEqual(monitor.exitcode, 0, "The real monitor must consume the result")
                finally:
                    if monitor.is_alive():
                        monitor.terminate()
                    monitor.join()
            finally:
                worker.join(5)
                if worker.is_alive():
                    worker.terminate()
                    worker.join()
                output.close()

        with TemporaryDirectory() as directory:
            manager = ReceiptRecordingManager(
                {"directory": directory},
                coordination_config=CoordinatorConfig(enabled=True, database_alias="default"),
            )
            past = timezone.now() - timedelta(days=2)
            if not use_redis:
                key = manager.launch("coordinator_tests.workers.tracked_progress_worker", directory,
                                     execution_options={"sync": False, "cached": False})
                row = Execution.objects.get(task_key=key)
                self.assertEqual(row.evidence["submission_settlement"], "confirmed")
                receipt, package = broker.dequeue()[0]
                Execution.objects.filter(pk=row.pk).update(queue_deadline=past, envelope_deadline=past)
                manager.cleanup_completed_tasks()
                Execution.objects.filter(pk=row.pk).update(closed_at=past)
                progress_key = f"{manager.progress_prefix}{key}"
                manager.cache.set(progress_key, (row.pk, "updating: 1/2"), timeout=None)
                from django.db import DatabaseError
                from powercrud.task_coordinator import retirement

                def fail_retirement_discovery(execute, sql, params, many, context):
                    """Fail the retirement query when the database evaluates it."""
                    if "retirement_route" in sql or "retirement_route" in str(params):
                        if connection.vendor in {"microsoft", "mssql"}:
                            print(f"SQL Server retirement discovery: {sql}")
                        raise DatabaseError("retirement discovery unavailable")
                    return execute(sql, params, many, context)

                with connection.execute_wrapper(fail_retirement_discovery):
                    summary = manager.cleanup_completed_tasks()
                self.assertIn("unavailable", summary["failed"]["__retirement_discovery__"])
                with patch.object(retirement, "package_matches", side_effect=ValueError("bad receipt payload")):
                    summary = manager.cleanup_completed_tasks()
                self.assertIn(f"receipt {receipt} could not be inspected", summary["uncertain"][key])
                self.assertNotIn(key, summary["failed"])
                self.assertTrue(OrmQ.objects.filter(pk=receipt).exists(), "An unreadable receipt must be preserved")
                summary = manager.cleanup_completed_tasks()
                self.assertIn("receipt", summary["uncertain"][key], "A dequeued and locked ORM row still blocks retirement")
                deliver(package, receipt, before_monitor=lambda: self.assertFalse(
                    OrmQ.objects.filter(pk=receipt).exists(), "Only the verified receipt must be removed",
                ))
                with (
                    patch.object(type(manager.cache), "delete", side_effect=OSError("cache unavailable")) as failed_hook_delete,
                    patch.object(ReceiptRecordingManager, "cleanup_dashboard_data", side_effect=RuntimeError("hook failed")),
                ):
                    summary = manager.cleanup_completed_tasks()
                self.assertIn(key, summary["failed"])
                row.refresh_from_db()
                self.assertEqual(row.state, "closed")
                self.assertTrue(row.identity)
                schedule_delete = type(manager._q2_adapter).delete_database_progress_on_commit

                def roll_back_retirement(adapter, cleanup_manager, task_key):
                    """Force rollback after registering the commit callback."""
                    schedule_delete(adapter, cleanup_manager, task_key)
                    raise RuntimeError("retirement transaction rolled back")

                with (
                    patch.object(type(manager.cache), "delete") as rolled_back_delete,
                    patch.object(ReceiptRecordingManager, "cleanup_dashboard_data") as rolled_back_cleanup,
                    patch.object(type(manager._q2_adapter), "delete_database_progress_on_commit",
                                 autospec=True, side_effect=roll_back_retirement),
                ):
                    summary = manager.cleanup_completed_tasks()
                rolled_back_delete.assert_not_called()
                rolled_back_cleanup.assert_called_once_with(key)
                self.assertIn(key, summary["failed"])
                row.refresh_from_db()
                self.assertEqual(row.state, "closed")
                self.assertTrue(row.identity)

                def probe():
                    """Read the committed marker while the delete is still waiting."""
                    try:
                        with transaction.atomic():
                            retired = Execution.objects.select_for_update(nowait=True).get(pk=row.pk)
                            return retired.state, retired.identity
                    finally:
                        connections.close_all()

                probes = []
                with ThreadPoolExecutor(max_workers=1) as pool:
                    def delete(*args):
                        """Leave stale progress as if the post-commit delete failed."""
                        waiting = pool.submit(probe)
                        probes.append(waiting)
                        waiting.exception(timeout=2)
                        raise TimeoutError("bounded cache wait")

                    with patch.object(type(manager.cache), "delete", side_effect=delete):
                        summary = manager.cleanup_completed_tasks()
                    self.assertEqual(len(probes), 1)
                    self.assertEqual(probes[0].result(timeout=2), ("retired", {}))
                self.assertEqual(summary["cleaned"][key]["reason"], "retired")
                failed_hook_delete.assert_not_called()
                row.refresh_from_db()
                self.assertEqual(row.state, "retired")
                self.assertEqual(row.identity, {})
                self.assertTrue(manager.get_task_observation(key)["terminal"])
                self.assertIsNotNone(manager.cache.get(progress_key))
                self.assertIsNone(manager.get_task_observation(key)["progress"])
                with self.assertRaises(SubmissionRejected):
                    manager.launch("coordinator_tests.workers.tracked_progress_worker", directory,
                                   task_key=key, execution_options={"sync": False})
                deliver(package, receipt)
                replay_receipt = broker.enqueue(package)
                deliver(package, replay_receipt)
                self.assertFalse(OrmQ.objects.filter(pk=replay_receipt).exists(), "A verified retired receipt can be acknowledged")
                other = manager.launch("coordinator_tests.workers.tracked_progress_worker", directory,
                                       execution_options={"sync": False})
                wrong_receipt, _ = broker.dequeue()[0]
                deliver(package, wrong_receipt)
                self.assertTrue(OrmQ.objects.filter(pk=wrong_receipt).exists(), f"Preserve the receipt for {other}")
                self.assertFalse(Task.objects.filter(id=row.pk).exists(), "Late copies must not create q2 results")
                self.assertEqual(row.attempt_set.count(), 0, "Late copies must never be admitted")
                self.assertFalse((Path(directory) / "started").exists(), "The callable must never start")
                self.assertFalse((Path(directory) / f"{key}.completion").exists(), "Late copies cannot invoke completion")
                self.assertEqual((Path(directory) / f"{key}.cleanup").read_text().splitlines(), ["cleanup"])
                other_namespace = CoordinatorAsyncManager(coordination_config=CoordinatorConfig(
                    enabled=True, database_alias="default", key_namespace="retirement-independent",
                ))
                self.assertEqual(other_namespace.launch(
                    "coordinator_tests.workers.tracked_progress_worker", directory,
                    task_key=key, execution_options={"sync": False},
                ), key)
                return

            password = os.environ["REDIS_PASSWORD"]
            with patch.multiple(Conf, DJANGO_REDIS=None, REDIS={"host": "redis", "db": 15, "password": password}):
                redis_queue = f"retirement-{uuid.uuid4().hex}"
                redis = Redis(list_key=redis_queue)
                try:
                    for already_dequeued in (False, True):
                        with self.subTest(already_dequeued=already_dequeued):
                            key = manager.launch(
                                "coordinator_tests.workers.tracked_progress_worker", directory,
                                execution_options={"sync": False, "cached": already_dequeued, "broker": redis},
                            )
                            row = Execution.objects.get(task_key=key)
                            copy = redis.dequeue()[0] if already_dequeued else None
                            Execution.objects.filter(pk=row.pk).update(queue_deadline=past, envelope_deadline=past)
                            manager.cleanup_completed_tasks()
                            Execution.objects.filter(pk=row.pk).update(closed_at=past)
                            self.assertEqual(manager.cleanup_completed_tasks()["cleaned"][key]["reason"], "retired")
                            self.assertEqual(redis.queue_size(), 0 if already_dequeued else 1)
                            receipt, package = copy if already_dequeued else redis.dequeue()[0]
                            deliver(package, receipt, redis_queue=redis_queue)
                            self.assertFalse(Task.objects.filter(id=row.pk).exists(), "Redis late copies must not save results")
                            self.assertEqual(row.attempt_set.count(), 0, "Redis late copies must never be admitted")
                            self.assertFalse((Path(directory) / f"{key}.completion").exists())
                            self.assertEqual((Path(directory) / f"{key}.cleanup").read_text().splitlines(), ["cleanup"])
                    self.assertFalse((Path(directory) / "started").exists(), "No Redis copy may run the callable")
                    lost_key = manager.launch(
                        "coordinator_tests.workers.tracked_progress_worker", directory,
                        execution_options={"sync": False, "broker": redis},
                    )
                    lost = Execution.objects.get(task_key=lost_key)
                    receipt, package = redis.dequeue()[0]
                    output = processes.Queue()
                    worker = processes.Process(
                        target=run_q2_receipt_worker, args=(package, receipt, output, settings.TEST_CACHE_DIR),
                        kwargs={"database_name": db_name, "coordinator_alias": "default"},
                    )
                    worker.start()
                    try:
                        cutoff = monotonic() + 10
                        while not (Path(directory) / "started").exists() and monotonic() < cutoff:
                            sleep(0.02)
                        self.assertTrue((Path(directory) / "started").exists(), "Redis worker must reach its admitted barrier")
                    finally:
                        if worker.is_alive():
                            worker.terminate()
                        worker.join()
                        output.close()
                    lost.attempt_set.update(lease_expires_at=past)
                    manager.cleanup_completed_tasks()
                    lost.refresh_from_db()
                    self.assertEqual(redis.queue_size(), 0, "Redis has already delivered the lost message")
                    self.assertNotEqual(lost.state, "retired", "An empty queue cannot clear a lost attempt")
                    self.assertTrue(lost.attempt_set.filter(ended_at__isnull=True).exists())
                finally:
                    redis.delete_queue()

    @override_settings(
        TASK_COORDINATOR_DATABASE_ALIAS="default",
        TASK_COORDINATOR_TIMING={"QUEUE_WAIT": 7, "RETRY_WINDOW": 1, "DELIVERY_WINDOW": 8, "LEASE_DURATION": 6},
    )
    def test_admitted_worker_renews_past_signed_delivery_deadline(self):
        """Observe the same admitted attempt renewing before releasing its callable."""
        from django.db.models.functions import Now
        from django_q.brokers import get_broker
        from django_q.models import OrmQ
        from django_q.signing import SignedPackage
        from powercrud.task_coordinator.config import CoordinatorConfig
        from powercrud.task_coordinator.models import Attempt, CoordinationLock, Execution

        if connection.vendor != "postgresql":
            self.skipTest("Database coordination requires PostgreSQL")
        CoordinationLock.objects.get_or_create(pk=1)
        manager = CoordinatorAsyncManager(coordination_config=CoordinatorConfig(enabled=True, database_alias="default"))
        process_context = get_context("spawn")
        database_name = connection.settings_dict["NAME"]
        with TemporaryDirectory() as directory:
            key = manager.launch(
                "coordinator_tests.workers.tracked_progress_worker", directory,
                execution_options={"sync": False, "ack_failure": True},
            )
            execution = Execution.objects.get(task_key=key)
            receipt, package = get_broker().dequeue()[0]
            locator = SignedPackage.loads(package)["_coordinator_identity"]["execution"]["locator"]
            self.assertEqual(locator["claim_deadline"], execution.envelope_deadline.timestamp())
            output = process_context.Queue()
            worker = process_context.Process(
                target=run_q2_receipt_worker, args=(package, receipt, output, settings.TEST_CACHE_DIR),
                kwargs={"database_name": database_name, "coordinator_alias": "default", "application_clock_offset": 7200},
            )
            worker.start()
            try:
                limit = monotonic() + 14
                renewed = False
                while monotonic() < limit:
                    renewed = Attempt.objects.filter(
                        execution=execution, execution__envelope_deadline__lte=Now(),
                        lease_expires_at__gt=execution.envelope_deadline + timedelta(seconds=6),
                        ended_at__isnull=True,
                    ).exists()
                    if renewed:
                        break
                    sleep(0.05)
                attempts = list(Attempt.objects.filter(execution=execution).values("lease_expires_at", "ended_at", "evidence"))
                Path(directory, "release").touch()
                result = output.get(timeout=8)
                self.assertTrue(renewed, f"Expected a valid lease after {execution.envelope_deadline}; attempts={attempts!r}, result={result.get('result')!r}")
                self.assertTrue(result["success"], "The original worker must finish successfully")
            finally:
                worker.join(5)
                if worker.is_alive():
                    worker.terminate()
                    worker.join(5)
            monitor = process_context.Process(target=run_q2_receipt_monitor, args=(result, database_name))
            monitor.start()
            monitor.join(8)
            if monitor.is_alive():
                monitor.terminate()
                monitor.join(5)
            self.assertEqual(monitor.exitcode, 0, "q2 monitor must finish successfully")
            execution.refresh_from_db()
            self.assertEqual(execution.claim_count, 1, "Renewal must keep the original attempt")
            self.assertTrue(execution.evidence["released"], "The completed attempt must release its protection")
            self.assertFalse(OrmQ.objects.filter(pk=receipt).exists(), "The monitor must acknowledge the receipt")
            with patch.object(manager, "_current_timestamp", return_value=timezone.now() + timedelta(days=2)):
                self.assertIsNotNone(manager.get_task_observation(key)["finished_at"], "A fast observer must not hide a current result")
            execution.evidence["outcome"]["expires_at"] = (timezone.now() - timedelta(seconds=1)).isoformat()
            execution.save(update_fields=["evidence"])
            with patch.object(manager, "_current_timestamp", return_value=timezone.now() - timedelta(days=2)):
                observation = manager.get_task_observation(key)
            self.assertIsNone(observation["finished_at"], "A slow observer must not expose expired details")
            self.assertTrue(observation["terminal"], "Basic terminal status must remain visible")

    @override_settings(TASK_COORDINATOR_DATABASE_ALIAS="default")
    def test_database_retry_requires_real_monitor(self):
        """Retain the real ORM receipt until a fenced failure reaches the monitor."""
        from django_q.brokers import get_broker
        from django_q.models import OrmQ
        from django_q.monitor import monitor
        from django_q.signing import SignedPackage
        from powercrud.task_coordinator.config import CoordinatorConfig
        from powercrud.task_coordinator import database_execution
        from powercrud.task_coordinator.models import AttemptGate, CoordinationLock, Execution, Resource

        if connection.vendor != "postgresql":
            self.skipTest("Database coordination requires PostgreSQL")
        CoordinationLock.objects.get_or_create(pk=1)
        manager = CoordinatorAsyncManager(coordination_config=CoordinatorConfig(enabled=True, database_alias="default"))
        broker = get_broker()
        process_context = get_context("spawn")

        def work(delivery):
            """Run the actual q2 worker on the PostgreSQL test database."""
            receipt, payload = delivery
            output = process_context.Queue()
            child = process_context.Process(
                target=run_q2_receipt_worker, args=(payload, receipt, output, settings.TEST_CACHE_DIR),
                kwargs={"database_name": connection.settings_dict["NAME"], "coordinator_alias": "default"},
            )
            child.start()
            try:
                return output.get(timeout=15)
            finally:
                child.join(5)
                if child.is_alive():
                    child.terminate()
                    child.join(5)
                self.assertEqual(child.exitcode, 0, "The actual q2 worker must exit normally")

        def save(task):
            """Run q2's normal result and receipt handling."""
            outgoing = Queue()
            outgoing.put(task)
            outgoing.put("STOP")
            monitor(outgoing, broker)

        with TemporaryDirectory() as directory:
            Path(directory, "release").touch()
            key = manager.launch(
                "coordinator_tests.workers.receipt_retry_worker", directory, safe_replay=True,
                conflict_ids={"test.Book": {1}}, execution_options={"sync": False, "ack_failure": False},
            )
            execution = Execution.objects.get(task_key=key)
            delivery = broker.dequeue()[0]
            first = work(delivery)
            execution.refresh_from_db()
            first_attempt = execution.current_attempt
            self.assertEqual(execution.state, "ended", f"Worker failure alone must not open retry: {first!r}")
            generation = Resource.objects.get(execution_id=execution.pk).generation
            self.assertIsNotNone(AttemptGate.objects.get(pk=first_attempt).barred_at, "Retry requires a durable fence")
            duplicate = work(delivery)
            self.assertNotIn("ack_id", duplicate, "A duplicate before monitor admission must preserve the shared receipt")
            save(duplicate)
            self.assertTrue(OrmQ.objects.filter(pk=delivery[0]).exists(), "Saving a suppressed result must not consume the receipt")
            save(first)
            execution.refresh_from_db()
            self.assertEqual(execution.state, "retry_eligible", "The real monitor must open retry")
            self.assertEqual(Resource.objects.get(execution_id=execution.pk).generation, generation, "Retry must retain the reservation")
            receipt, _ = delivery
            OrmQ.objects.filter(pk=receipt).update(lock=timezone.now() - timedelta(seconds=1))
            completed = work(broker.dequeue()[0])
            delivered_result = completed.copy()
            execution.refresh_from_db()
            self.assertTrue(execution.evidence["released"], "The real worker releases before monitor dispatch")
            original_deadline = execution.evidence["outcome"]["expires_at"]
            update_obligation = database_execution.update_outcome_obligation

            def interrupt_publication(alias, execution_id, attempt_id, key, **kwargs):
                """Leave the first monitor delivery's saved result unpublished."""
                if key == "publication_pending":
                    raise RuntimeError("publication interrupted")
                return update_obligation(alias, execution_id, attempt_id, key, **kwargs)

            with (
                patch.object(CoordinatorAsyncManager, "complete", autospec=True, side_effect=RuntimeError("callback unavailable")) as callback,
                patch.object(CoordinatorAsyncManager, "cleanup_dashboard_data", side_effect=[RuntimeError("cleanup unavailable"), 0]) as cleanup,
            ):
                with patch.object(database_execution, "update_outcome_obligation", side_effect=interrupt_publication):
                    save(completed)
                execution.refresh_from_db()
                self.assertTrue(execution.evidence["publication_pending"], "Interrupted publication must remain discoverable")
                save(delivered_result)
                self.assertEqual(callback.call_count, 1, "Duplicate monitor completion must invoke the callback at most once")
                self.assertEqual(cleanup.call_count, 2, "Cleanup must continue independently after callback and cleanup faults")
            execution.refresh_from_db()
            self.assertEqual(execution.claim_count, 2, "Exactly one retry should be admitted")
            self.assertNotEqual(execution.current_attempt, first_attempt, "Retry needs a fresh attempt")
            self.assertFalse(OrmQ.objects.filter(pk=receipt).exists(), "Successful completion must acknowledge the receipt")
            self.assertFalse(Resource.objects.filter(execution_id=execution.pk).exists(), "Completion must release the exact reservation")
            self.assertEqual(execution.evidence["outcome"]["status"], "success", "The committed outcome must be durable")
            self.assertTrue(execution.evidence.get("callback_claimed"), "The monitor or hook must claim the callback")
            self.assertFalse(execution.evidence["external_cleanup_pending"], "The independently repeated cleanup must settle")
            self.assertFalse(execution.evidence["publication_pending"], "The callback and cleanup faults must leave publication intact")
            self.assertEqual(execution.evidence["outcome"]["expires_at"], original_deadline, "Monitor replay must preserve the deadline")
            self.assertEqual(connection.isolation_level.name, "READ_COMMITTED")
            self.assertNotIn(key, manager.cleanup_completed_tasks()["cleaned"], "The result deadline still protects the row")
            execution.evidence["outcome"]["expires_at"] = (timezone.now() - timedelta(seconds=1)).isoformat()
            execution.save(update_fields=["evidence"])
            from powercrud.task_coordinator.retirement import retire_execution

            for obligation, pending in (
                ("publication_pending", True), ("callback_claimed", None), ("external_cleanup_pending", "running"),
            ):
                with self.subTest(obligation=obligation):
                    Execution.objects.filter(pk=execution.pk).update(evidence={**execution.evidence, obligation: pending})
                    self.assertIn("obligations", retire_execution(
                        manager.get_coordination_config(), execution.pk, manager._q2_adapter,
                    ))
                    self.assertEqual(execution.attempt_set.count(), 2, "Unfinished obligations keep both attempts")
            execution.save(update_fields=["evidence"])
            removed = execution.evidence.pop("initial_resources")
            execution.save(update_fields=["evidence"])
            self.assertIn("Resource", manager.cleanup_completed_tasks()["uncertain"][key])
            self.assertEqual(execution.attempt_set.count(), 2, "Inconsistency preserves both attempts")
            execution.evidence["initial_resources"] = removed
            execution.save(update_fields=["evidence"])
            from django.db.models import QuerySet

            update = QuerySet.update

            def interrupt_marker(queryset, **values):
                """Simulate a failed marker write after the attempt deletions."""
                if queryset.model is Execution and values.get("state") == "retired":
                    raise RuntimeError("marker write interrupted")
                return update(queryset, **values)

            with patch.object(QuerySet, "update", interrupt_marker):
                self.assertIn("interrupted", manager.cleanup_completed_tasks()["failed"][key])
            self.assertEqual(execution.attempt_set.count(), 2, "Attempt deletions must roll back with the marker write")
            self.assertEqual(manager.cleanup_completed_tasks()["cleaned"][key]["reason"], "retired")
            execution.refresh_from_db()
            self.assertEqual(execution.attempt_set.count(), 0, "A settled execution no longer needs its attempt history")
            self.assertEqual(execution.evidence["status"], "success")

            interrupted_key = manager.launch(
                "coordinator_tests.workers.receipt_retry_worker", directory, execution_options={"sync": False},
            )
            interrupted_receipt, payload = broker.dequeue()[0]
            interrupted_result = work((interrupted_receipt, payload))
            child = process_context.Process(
                target=run_q2_receipt_monitor,
                args=(interrupted_result, connection.settings_dict["NAME"]),
                kwargs={"stop_after_callback_claim": True},
            )
            child.start()
            child.join(10)
            if child.is_alive():
                child.terminate()
                child.join(5)
            self.assertEqual(child.exitcode, 79, "The real monitor must stop before entering the callback")
            interrupted = Execution.objects.get(task_key=interrupted_key)
            self.assertTrue(interrupted.evidence["callback_claimed"], "The callback claim must survive monitor exit")
            self.assertTrue(interrupted.evidence["external_cleanup_pending"], "Cleanup must be left for recovery")
            with patch.object(CoordinatorAsyncManager, "complete", autospec=True) as callback:
                save(interrupted_result.copy())
                manager.cleanup_completed_tasks()
                callback.assert_not_called()
            interrupted.refresh_from_db()
            self.assertFalse(interrupted.evidence["external_cleanup_pending"], "Recovery must finish external cleanup")
            self.assertFalse(OrmQ.objects.filter(pk=interrupted_receipt).exists(), "The matching receipt must settle")

            expired_key = manager.launch(
                "coordinator_tests.workers.receipt_retry_worker", directory,
                execution_options={"sync": False, "ack_failure": True},
            )
            expired = Execution.objects.get(task_key=expired_key)
            expired_delivery = broker.dequeue()[0]
            Execution.objects.filter(pk=expired.pk).update(queue_deadline=timezone.now() - timedelta(seconds=1))
            manager.cleanup_completed_tasks()
            save(work(expired_delivery))
            expired.refresh_from_db()
            self.assertEqual(expired.claim_count, 0, "An expired delivery must never claim")
            self.assertFalse(OrmQ.objects.filter(pk=expired_delivery[0]).exists(), "The verified expired receipt may be acknowledged")

            unbound = SignedPackage.loads(expired_delivery[1])
            unbound.pop("_coordinator_identity")
            unbound_receipt = broker.enqueue(SignedPackage.dumps(unbound))
            save(work(broker.dequeue()[0]))
            self.assertTrue(OrmQ.objects.filter(pk=unbound_receipt).exists(), "An unclassifiable receipt must be retained")

    def _exercise_receipt_redelivery(self, *, crash):
        """Control independent workers while exercising actual ORM receipts and q2 results."""
        from django_q.brokers.orm import ORM
        from django_q.models import OrmQ, Task
        from django_q.monitor import monitor

        manager = CoordinatorAsyncManager()
        task_key = f"retry-{uuid.uuid4()}"
        resource = uuid.uuid4()
        conflicts = {"test.Book": {resource}}
        broker = ORM()
        broker.list_key = task_key
        context = get_context("spawn")
        children = []

        def next_worker(delivery, *, advance_clock=False):
            """Dispatch the broker package to a fresh worker process."""
            result = context.Queue()
            child = context.Process(
                target=run_q2_receipt_worker,
                args=(*delivery[::-1], result, settings.TEST_CACHE_DIR, advance_clock),
            )
            child.start()
            children.append(child)
            return result

        def save_result(task):
            """Run the real q2 monitor, including broker acknowledgement."""
            outgoing = Queue()
            outgoing.put(task)
            outgoing.put("STOP")
            monitor(outgoing, broker)

        def redeliver(receipt):
            """Synchronously advance the ORM receipt to its expiry boundary."""
            OrmQ.objects.filter(pk=receipt).update(lock=timezone.now() - timedelta(seconds=1))
            return broker.dequeue()[0]

        try:
            with TemporaryDirectory() as directory:
                manager.launch(
                    "coordinator_tests.workers.receipt_retry_worker", directory, task_key=task_key,
                    conflict_ids=conflicts,
                    execution_options={"broker": broker, "sync": False, "ack_failure": False},
                    safe_replay=True,
                )
                delivery = broker.dequeue()[0]
                first = next_worker(delivery)
                original_worker = children[-1]
                deadline = monotonic() + 8
                started = Path(directory) / "started"
                while not started.exists() and monotonic() < deadline:
                    sleep(0.02)
                self.assertTrue(started.exists(), "The first attempt must enter the callable")
                receipt, _ = delivery
                duplicate = next_worker(redeliver(receipt)).get(timeout=12)
                self.assertNotIn("ack_id", duplicate, "A duplicate must not acknowledge a live attempt")
                save_result(duplicate)
                self.assertFalse(Task.objects.filter(name=task_key).exists(), "A duplicate must not create q2 results")
                self.assertEqual(manager.check_conflict(conflicts), {resource}, "The live attempt must keep its reservation")

                if crash:
                    original_worker.terminate()
                    original_worker.join(timeout=5)
                    expired_delivery = next_worker(redeliver(receipt), advance_clock=True).get(timeout=12)
                    save_result(expired_delivery)
                    observed = manager.get_task_observation(task_key)
                    self.assertEqual(observed["status"], "unknown")
                    self.assertEqual(observed["reason"], "attempt_effects_unconfirmed")
                    self.assertTrue(OrmQ.objects.filter(pk=receipt).exists(), "An uncertain receipt must remain available for recovery")
                    self.assertEqual(manager.check_conflict(conflicts), {resource}, "An expired lease does not prove safe release")
                    held = manager.force_cleanup_task(task_key, reason="Close admission")
                    self.assertEqual(held["status"], "uncertain")
                    self.assertEqual(manager.check_conflict(conflicts), {resource}, "Closure does not release uncertain work")
                    released = manager.force_cleanup_task(
                        task_key, reason="Worker terminated in controlled test",
                        release_despite_unknown_effects=True, actor="test operator",
                    )
                    self.assertEqual(released["release_override"]["actor"], "test operator")
                    self.assertFalse(manager.check_conflict(conflicts), "The audited override must release the matching resource")
                    return

                (Path(directory) / "release").touch()
                failed = first.get(timeout=12)
                self.assertFalse(failed["success"], "The first attempt must stop with a retryable failure")
                save_result(failed)
                self.assertTrue(OrmQ.objects.filter(pk=receipt).exists(), "The failed receipt must remain retryable")
                retry = next_worker(redeliver(receipt)).get(timeout=12)
                self.assertEqual(retry["result"], "eligible retry", "The confirmed failure must permit the configured retry")
                save_result(retry)
                self.assertFalse(OrmQ.objects.filter(pk=receipt).exists(), "The successful retry must acknowledge the receipt")
                self.assertEqual(manager.get_task_observation(task_key)["status"], "success")
        finally:
            for child in children:
                if child.is_alive():
                    child.terminate()
                child.join(timeout=3)
            broker.purge_queue()
