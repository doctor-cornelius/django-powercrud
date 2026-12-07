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
from task_coordinator.tracking import AsyncDashboardConfig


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
        from task_coordinator.config import CoordinatorConfig
        from task_coordinator.models import CoordinationLock, Execution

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
    def test_retirement_orders_real_broker_receipts_and_late_worker_copies(self):
        """Exercise expiry and compaction around real ORM and Redis delivery."""
        from concurrent.futures import ThreadPoolExecutor
        from django.db import connections, transaction
        from django_q.brokers import get_broker
        from django_q.brokers.redis_broker import Redis
        from django_q.conf import Conf
        from django_q.models import OrmQ, Task
        from task_coordinator.config import CoordinatorConfig
        from task_coordinator.exceptions import SubmissionRejected
        from task_coordinator.models import CoordinationLock, Execution

        if connection.vendor != "postgresql":
            self.skipTest("Database coordination requires PostgreSQL")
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
            key = manager.launch("coordinator_tests.workers.tracked_progress_worker", directory,
                                 execution_options={"sync": False, "cached": False})
            row = Execution.objects.get(task_key=key)
            self.assertEqual(row.evidence["submission_settlement"], "confirmed")
            receipt, package = broker.dequeue()[0]
            past = timezone.now() - timedelta(days=2)
            Execution.objects.filter(pk=row.pk).update(queue_deadline=past, envelope_deadline=past)
            manager.cleanup_completed_tasks()
            Execution.objects.filter(pk=row.pk).update(closed_at=past)
            progress_key = f"{manager.progress_prefix}{key}"
            manager.cache.set(progress_key, (row.pk, "updating: 1/2"), timeout=None)
            from django.db import DatabaseError
            from task_coordinator import retirement

            def fail_retirement_discovery(execute, sql, params, many, context):
                """Fail the retirement query when the database evaluates it."""
                if "retirement_route" in str(params):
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
        from task_coordinator.config import CoordinatorConfig
        from task_coordinator.models import Attempt, CoordinationLock, Execution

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
        from task_coordinator.config import CoordinatorConfig
        from task_coordinator import database_execution
        from task_coordinator.models import AttemptGate, CoordinationLock, Execution, Resource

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
            from task_coordinator.retirement import retire_execution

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

    def test_unproved_replay_is_disabled_at_launch(self):
        """A q2 retry request needs rollback support or a safe-replay declaration."""
        from django_q.brokers.orm import ORM

        manager = CoordinatorAsyncManager()
        task_key = uuid.uuid4().hex
        broker = ORM()
        broker.list_key = task_key
        self.addCleanup(broker.purge_queue)
        with self.assertLogs("task_coordinator.q2", level="WARNING") as logged:
            manager.launch(
                "coordinator_tests.workers.raise_task_exception", "No replay declaration",
                task_key=task_key, execution_options={"broker": broker, "sync": False, "ack_failure": False},
            )
        self.assertIn("Automatic retry disabled", "\n".join(logged.output))
        locator = manager.get_task_identity(task_key).execution.locator
        self.assertFalse(locator["retry_enabled"], "The delivery must retain the effective no-retry policy")
        self.assertTrue(locator["options"]["ack_failure"], "q2 must acknowledge failure instead of requesting retry")

    def test_running_lease_can_outlive_delivery_deadline(self):
        """The envelope limits admission while the current attempt can keep renewing."""
        from task_coordinator.reservations import Reservations

        reservations = Reservations(CoordinatorAsyncManager())
        task_key = uuid.uuid4().hex
        execution = uuid.uuid4().hex
        expiry = 100 + 2 * reservations.ttl
        with patch("task_coordinator.reservations.time", return_value=100) as clock:
            reservations.prepare(task_key, execution, envelope_deadline=expiry)
            clock.return_value += reservations.ttl / 2
            status, attempt = reservations.claim(task_key, execution, True, 2, envelope_deadline=expiry)
            self.assertEqual(status, "claimed", "A delivery inside the first claim window should run")
            for _ in range(4):
                clock.return_value += reservations.ttl / 2
                self.assertTrue(reservations.renew(task_key, attempt), "A live lease can renew past envelope expiry")
            self.assertGreater(clock.return_value, expiry)
            duplicate = reservations.claim(task_key, execution, True, 2, envelope_deadline=expiry)
            self.assertEqual(duplicate, ("suppressed", None), "An expired duplicate cannot take the live attempt")
            self.assertTrue(reservations.owns(task_key, attempt), "The current attempt still owns its lease")
            reservations.stop(task_key, attempt, retryable=True, max_attempts=2)
            reservations.allow_retry(task_key, attempt)
            status, new_attempt = reservations.claim(task_key, execution, True, 2, envelope_deadline=expiry)
            self.assertIsNone(new_attempt, "An expired envelope cannot admit a retry")
            job = reservations.store.get(reservations._task_key(task_key))
            self.assertIsNone(
                reservations.close_unresolved(task_key, execution, job["owner"]),
                "A late-finishing worker must retain its own publication and reconciliation window",
            )
            clock.return_value += 2 * reservations.ttl
            self.assertIsNotNone(
                reservations.close_unresolved(task_key, execution, job["owner"]),
                "Unresolved work must close when its reconciliation window ends",
            )

    def test_delivery_deadline_integrity_at_the_exact_boundary(self):
        """An epoch deadline is exclusive and independent of Django's active timezone."""
        from task_coordinator.reservations import Reservations

        reservations = Reservations(CoordinatorAsyncManager())
        for zone in ("UTC", "Australia/Sydney"):
            with self.subTest(zone=zone), timezone.override(zone):
                task = uuid.uuid4().hex
                execution = uuid.uuid4().hex
                with patch("task_coordinator.reservations.time", return_value=100) as clock:
                    reservations.prepare(task, execution, envelope_deadline=150)
                    for invalid in (None, True, "150", float("nan"), float("inf"), 151):
                        result = reservations.claim(
                            task, execution, False, 0, envelope_deadline=invalid, classify_delivery=True,
                        )
                        self.assertEqual(result, ("recovery", None), "Invalid deadlines must not grant a claim")
                    clock.return_value = 150
                    self.assertEqual(
                        reservations.claim(task, execution, False, 0, envelope_deadline=150, classify_delivery=True),
                        ("expired", None), "The exact UTC epoch boundary must reject a fresh claim",
                    )
                    job = reservations.store.get(reservations._task_key(task))
                    self.assertEqual(job["attempt_count"], 0, "Expiry must leave positive never-started evidence")

    def test_reconciliation_distinguishes_ended_attempt_from_unclaimed_expiry(self):
        """An elapsed deadline cannot erase a successful claim."""
        from django_q.brokers.orm import ORM

        from task_coordinator.reservations import Reservations

        manager = CoordinatorAsyncManager()
        reservations = Reservations(manager)
        jobs = {}
        for started in (True, False):
            task_key = uuid.uuid4().hex
            resource = uuid.uuid4()
            conflicts = {"test.Book": {resource}}
            broker = ORM()
            broker.list_key = task_key
            self.addCleanup(broker.purge_queue)
            manager.launch(
                "coordinator_tests.workers.raise_task_exception", "Unexpected invocation",
                task_key=task_key, conflict_ids=conflicts,
                execution_options={"broker": broker, "sync": False},
            )
            identity = manager.get_task_identity(task_key)
            if started:
                status, attempt = reservations.claim(
                    task_key, identity.execution.id, False, 0,
                    envelope_deadline=identity.execution.locator["claim_deadline"],
                )
                self.assertEqual(status, "claimed", "The worker must acquire an attempt before reporting its end")
                self.assertEqual(reservations.stop(task_key, attempt, retryable=False), (True, False))
            key = reservations._task_key(task_key)
            jobs[started] = (task_key, conflicts, key, reservations.store.get(key))

        deadline = max(job["deadline"] for _, _, _, job in jobs.values())
        with patch("task_coordinator.reservations.time", return_value=deadline + 1):
            for _, conflicts, key, before in jobs.values():
                manager.check_conflict(conflicts)
                self.assertEqual(
                    reservations.store.get(key), before,
                    "Reading a resource conflict must not modify the reservation",
                )
            summary = manager.cleanup_completed_tasks()

        started_key = jobs[True][0]
        queued_key = jobs[False][0]
        self.assertNotIn(started_key, summary["cleaned"], "An ended attempt with unknown effects cannot expire as unclaimed")
        self.assertEqual(
            summary["cleaned"][queued_key]["reason"], "reservation expired before worker start",
            "A matching zero-claim reservation must expire normally",
        )

    def test_independent_tracked_job_through_delivery_and_cleanup(self):
        """Follow one coordinator job from reservation through persisted completion."""
        from django_q.brokers.orm import ORM
        from django_q.monitor import monitor

        manager = CoordinatorTrackingManager(
            config=AsyncDashboardConfig(record_model_path="coordinator_testapp.AsyncTaskRecord"),
        )
        book = Book.objects.create(title="Coordinator resource")
        conflicts = {Book._meta.label: {book.pk}}
        task_key = uuid.uuid4().hex
        broker = ORM()
        broker.list_key = task_key
        self.addCleanup(broker.purge_queue)
        context = get_context("spawn")

        with TemporaryDirectory() as directory, closing(context.Queue()) as results:
            manager.launch(
                "coordinator_tests.workers.tracked_progress_worker", directory,
                task_key=task_key, conflict_ids=conflicts,
                display_title="Update coordinator resource",
                execution_options={"broker": broker, "sync": False},
            )
            pending = manager.get_task_observation(task_key, cache_only=True)
            self.assertEqual(pending["status"], "pending", "The job must be queued before delivery")
            self.assertEqual(manager.check_conflict(conflicts), {book.pk}, "The queued job must reserve its book")
            history = AsyncTaskRecord.objects.get(task_name=task_key)
            self.assertEqual(history.status, AsyncTaskRecord.STATUS.PENDING)
            self.assertNotIn("display_title", history.task_kwargs)
            [(receipt, package)] = broker.dequeue()
            child = context.Process(
                target=run_q2_receipt_worker,
                args=(package, receipt, results, settings.TEST_CACHE_DIR),
                kwargs={"database_name": connection.settings_dict["NAME"]},
            )
            child.start()
            try:
                started = Path(directory) / "started"
                deadline = monotonic() + 10
                while not started.exists() and child.is_alive() and monotonic() < deadline:
                    sleep(0.02)
                self.assertTrue(started.exists(), "The q2 worker must publish progress before waiting")
                running = manager.get_task_observation(task_key, cache_only=True)
                self.assertEqual(running["status"], "in_progress")
                self.assertIn("Worker reached checkpoint", str(running["progress"]))
                (Path(directory) / "release").touch()
                delivery = results.get(timeout=10)
                self.assertTrue(delivery["success"], delivery["result"])
                outgoing = Queue()
                outgoing.put(delivery)
                outgoing.put("STOP")
                monitor(outgoing, broker)
            finally:
                (Path(directory) / "release").touch()
                child.join(timeout=5)
                if child.is_alive():
                    child.terminate()
                    child.join(timeout=5)
            self.assertEqual(child.exitcode, 0, "The worker must exit cleanly without consumer imports")

        terminal = manager.get_task_observation(task_key, cache_only=True)
        self.assertEqual(terminal["status"], "success")
        self.assertTrue(terminal["terminal"], "The result must end polling")
        self.assertIn("Coordinator job finished", str(terminal["details"]))
        self.assertFalse(manager.is_active_task(task_key), "Completion must clear active membership")
        replacement = uuid.uuid4().hex
        self.assertTrue(manager.add_conflict_ids(replacement, conflicts), "The book must be reservable again")
        self.addCleanup(manager.remove_conflict_ids, replacement)
        history.refresh_from_db()
        self.assertEqual(history.status, AsyncTaskRecord.STATUS.SUCCESS)
        self.assertTrue(history.cleaned_up, "Tracking must preserve the cleanup mark")
        self.assertIn("Coordinator job finished", history.result_payload)

    def test_worker_finishes_before_broker_enqueue_returns(self):
        """Completion and cleanup must hold when the launcher receives its ID late."""
        from django_q.brokers.orm import ORM

        manager = CoordinatorAsyncManager()
        task_key = f"fast-worker-{uuid.uuid4()}"
        before_return = []
        child_code = (
            "import sys; import django; django.setup(); "
            "from django_q.tasks import _sync; _sync(sys.stdin.read())"
        )

        class FastWorkerBroker(ORM):
            """Pause q2's enqueue return until a worker processes the signed package."""

            def enqueue(self, package):
                """Round-trip through the ORM queue and hand the payload to a child."""
                receipt = super().enqueue(package)
                if not manager.is_active_task(task_key):
                    raise AssertionError("Active membership must exist before the broker delivers")
                deliveries = self.dequeue()
                if len(deliveries) != 1 or deliveries[0][0] != receipt:
                    raise AssertionError("The isolated queue should deliver its one submitted task")
                subprocess.run(
                    [sys.executable, "-c", child_code],
                    input=deliveries[0][1],
                    text=True,
                    env={**os.environ, "POWERCRUD_COORDINATOR_CACHE_DIR": settings.TEST_CACHE_DIR},
                    check=True,
                    timeout=15,
                    capture_output=True,
                )
                self.acknowledge(receipt)
                before_return.append(manager.get_task_observation(task_key))
                return receipt

        broker = FastWorkerBroker()
        broker.list_key = task_key
        try:
            returned = manager.launch(
                "coordinator_tests.workers.signal_context_worker",
                "delivered",
                task_key=task_key,
                execution_options={"broker": broker, "sync": False, "cached": 60},
            )
            self.assertEqual(returned, task_key, "The logical key remains the return value")
            self.assertEqual(len(before_return), 1, "The broker must finish one delivery before returning")
            self.assertEqual(before_return[0]["status"], "success", "Worker completion must precede the enqueue return")
            self.assertEqual(
                manager.get_task_observation(task_key), before_return[0],
                "Late launch return must preserve the terminal observation and timestamps",
            )
            self.assertFalse(manager.is_active_task(task_key), "Launch return must not undo worker cleanup")
            self.assertIsNone(manager.get_progress(task_key), "Launch return must not recreate pending progress")
        finally:
            broker.purge_queue()

    def test_worker_rejects_delivery_past_start_deadline(self):
        """A separately delivered q2 job reports expiry without running its callable."""
        from django_q.brokers.orm import ORM

        manager = CoordinatorAsyncManager()
        task_key = f"expired-{uuid.uuid4()}"
        broker = ORM()
        broker.list_key = task_key
        try:
            manager.launch(
                "coordinator_tests.workers.raise_task_exception",
                "The business callable should not run",
                task_key=task_key,
                conflict_ids={"test.Book": {uuid.uuid4()}},
                execution_options={"broker": broker, "sync": False, "cached": 60},
            )
            receipt, package = broker.dequeue()[0]
            child_code = (
                "import sys, time, django; from unittest.mock import patch; django.setup(); "
                "from django_q.tasks import _sync; "
                "clock = patch('task_coordinator.reservations.time', return_value=time.time() + 7200); "
                "clock.start(); _sync(sys.stdin.read())"
            )
            subprocess.run(
                [sys.executable, "-c", child_code], input=package, text=True,
                env={**os.environ, "POWERCRUD_COORDINATOR_CACHE_DIR": settings.TEST_CACHE_DIR},
                check=True, timeout=15, capture_output=True,
            )
            broker.acknowledge(receipt)
            observation = manager.get_task_observation(task_key)
            self.assertEqual(observation["status"], "failed", "Queue expiry is a terminal business outcome")
            self.assertIn("expired before it could start", observation["details"]["message"])
        finally:
            broker.purge_queue()

    def test_force_closed_queued_job_is_suppressed_by_real_q2_delivery(self):
        """A queued receipt delivered after force cleanup cannot enter its callable."""
        from django_q.brokers.orm import ORM

        manager = CoordinatorAsyncManager()
        task_key = f"force-closed-{uuid.uuid4()}"
        marker = Path(settings.TEST_CACHE_DIR) / f"{uuid.uuid4()}.called"
        broker = ORM()
        broker.list_key = task_key
        try:
            manager.launch(
                "coordinator_tests.workers.write_marker_worker",
                str(marker),
                task_key=task_key,
                execution_options={"broker": broker, "sync": False, "cached": 60},
            )
            forced = manager.force_cleanup_task(task_key, reason="operator confirmed stale queued work")
            self.assertEqual(forced["status"], "cleaned", "Force cleanup should close the queued reservation")
            receipt, package = broker.dequeue()[0]
            child_code = "import sys, django; django.setup(); from django_q.tasks import _sync; _sync(sys.stdin.read())"
            subprocess.run(
                [sys.executable, "-c", child_code],
                input=package,
                text=True,
                env={**os.environ, "POWERCRUD_COORDINATOR_CACHE_DIR": settings.TEST_CACHE_DIR},
                check=True,
                timeout=15,
                capture_output=True,
            )
            broker.acknowledge(receipt)
            self.assertFalse(marker.exists(), "A force-closed delivery must not run its business callable")
            self.assertFalse(manager.is_active_task(task_key), "Force closure must stay inactive after late delivery")
        finally:
            broker.purge_queue()

    def test_receipt_redelivery_requires_a_confirmed_stop(self):
        """Real q2 workers must suppress a duplicate and honor a configured retry."""
        self._exercise_receipt_redelivery(crash=False)

    def test_crashed_attempt_cannot_replay_after_reservation_expiry(self):
        """A killed worker leaves an uncertain attempt until its reservation expires."""
        self._exercise_receipt_redelivery(crash=True)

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
