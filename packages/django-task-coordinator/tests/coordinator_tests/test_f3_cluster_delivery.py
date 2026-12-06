"""Verify receipt handling through an independent qcluster and its ORM broker."""

import json
import os
import signal
import subprocess
import sys
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep, time
from uuid import uuid4

from django.conf import settings
from django.core.cache import caches
from django.db import connection, models
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from django_q.brokers.orm import ORM
from django_q.signing import SignedPackage

from coordinator_tests.managers import COORDINATOR_CONFIG, ReceiptRecordingManager
from task_coordinator.reservations import Reservations
from task_coordinator.state import get_cleanup_identity, identity_key


class TestF3ClusterDelivery(TransactionTestCase):
    """Observe real monitor decisions on isolated receipts in dev Compose."""

    @contextmanager
    def isolated_queue(self, cache, *, conflict_ttl=5):
        """Give one test its own marker files, ORM queue and coordination namespace."""
        with TemporaryDirectory(prefix="f3-q2-") as directory:
            self.directory = Path(directory)
            self.launched = set()
            self.broker = ORM(list_key=f"f3-{uuid4().hex}")
            self.config = replace(
                COORDINATOR_CONFIG, cache_name="f3", key_namespace=self.broker.list_key,
                conflict_ttl=conflict_ttl, terminal_result_ttl=1,
            )
            self.cluster_config = {
                "directory": directory, "database": str(connection.settings_dict["NAME"]),
                "queue": self.broker.list_key, "cache": cache,
            }
            with override_settings(CACHES={**settings.CACHES, "f3": cache}):
                self.manager = ReceiptRecordingManager(
                    config={"directory": directory}, coordination_config=self.config,
                )
                self.receipts = self.broker.get_connection().filter(key=self.broker.list_key)
                try:
                    yield
                finally:
                    self.receipts.delete()

    @contextmanager
    def live_cluster(self):
        """Start and stop the isolated qcluster, including its child processes."""
        log_path = self.directory / "qcluster.log"
        with log_path.open("ab") as log:
            process = subprocess.Popen(
                [sys.executable, "-m", "coordinator_tests.f3_cluster"],
                env={**os.environ, "F3_CLUSTER_TEST": json.dumps(self.cluster_config)},
                stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
            )
            try:
                yield
            except Exception:
                print(log_path.read_text())
                raise
            finally:
                for key in self.launched:
                    (self.directory / f"{key}.claim").touch()
                    (self.directory / f"{key}.finish").touch()
                process.terminate()
                try:
                    self.assertEqual(process.wait(timeout=12), 0, "The isolated qcluster must stop cleanly")
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait(timeout=5)
                    self.fail("The isolated qcluster could not be quiesced")

    def wait_for(self, condition, message):
        """Wait for a worker or monitor observation with a bounded deadline."""
        deadline = monotonic() + 14
        while monotonic() < deadline:
            if condition():
                return
            sleep(0.04)
        self.fail(message)

    def launch(self, key, *, held=False):
        """Launch through the coordinator and return the one broker row it created."""
        self.launched.add(key)
        if not held:
            (self.directory / f"{key}.finish").touch()
        self.manager.launch(
            "coordinator_tests.f3_cluster.held_business_call", str(self.directory), task_key=key,
            execution_options={"broker": self.broker, "sync": False, "cached": 1},
        )
        identity = get_cleanup_identity(self.config, key)
        for receipt in self.receipts.order_by("-id"):
            if SignedPackage.loads(receipt.payload)["id"] == identity.execution.id:
                return receipt, identity
        self.fail(f"Expected a broker row for {key}")

    def redeliver(self, receipt):
        """Make the same ORM receipt available to the real q2 pusher again."""
        self.assertEqual(
            self.receipts.filter(pk=receipt.pk).update(lock=timezone.now() - timedelta(seconds=1)),
            1, "Redelivery must use the original broker receipt",
        )

    def observed(self, identity):
        """Count results passed through the actual monitor for this execution."""
        marker = self.directory / f"{identity.execution.id}.monitored"
        return marker.read_text().splitlines() if marker.exists() else []

    def retained(self, receipt):
        """Check whether q2 has left the original broker row in the queue."""
        return self.receipts.filter(pk=receipt.pk).exists()

    def lifecycle_events(self, key):
        """Count completion and cleanup calls recorded across worker processes."""
        events = []
        for event in ("completion", "cleanup"):
            path = self.directory / f"{key}.{event}"
            events.append(len(path.read_text().splitlines()) if path.exists() else 0)
        return tuple(events)

    def file_cache(self):
        """Use the suite's cross-process file cache for the delivery controls."""
        return settings.CACHES["coordinator_async"]

    def test_same_receipt_claim_race_and_lease_loss(self):
        """Keep a shared receipt until the admitted worker actually ends."""
        with self.isolated_queue(self.file_cache()):
            key = "f3-race"
            (self.directory / f"{key}.race").touch()
            receipt, identity = self.launch(key, held=True)
            with self.live_cluster():
                def reached_gate():
                    """Find the workers currently paused before claim."""
                    return list(self.directory.glob(f"{key}.at-gate.*"))

                self.wait_for(reached_gate, "First worker must reach pre-claim checkpoint")
                self.redeliver(receipt)
                self.wait_for(lambda: len(reached_gate()) == 2, "Two workers must receive the same receipt")
                (self.directory / f"{key}.claim").touch()
                self.wait_for(lambda: len(self.observed(identity)) == 1, "Monitor must process the first duplicate")
                self.assertTrue(self.retained(receipt), "A live duplicate must leave the original receipt")
                self.wait_for(lambda: list(self.directory.glob(f"{key}.called.*")), "The winner must reach the callable")
                calls = list(self.directory.glob(f"{key}.called.*"))
                self.assertEqual(len(calls), 1, "Concurrent deliveries must invoke exactly one callable")
                reservations = Reservations(self.manager)
                job_key = reservations._task_key(key)
                self.assertEqual(
                    reservations.store.get(job_key)["attempt_count"], 1,
                    "Concurrent deliveries must admit exactly one attempt",
                )
                self.wait_for(
                    lambda: time() >= identity.execution.locator["claim_deadline"],
                    "The admitted worker must outlive the envelope deadline",
                )
                self.redeliver(receipt)
                self.wait_for(lambda: len(self.observed(identity)) == 2, "Monitor must process the expired duplicate")
                self.assertTrue(self.retained(receipt), "Envelope expiry must leave the healthy worker's receipt")

                worker_pid = int(calls[0].name.rsplit(".", 2)[1])
                os.kill(worker_pid, signal.SIGSTOP)
                try:
                    reservations.store.change(job_key, lambda job: ({**job, "deadline": time() - 1}, None))
                    self.redeliver(receipt)
                    self.wait_for(lambda: len(self.observed(identity)) == 3, "Monitor must process the lease-lost duplicate")
                    self.assertTrue(self.retained(receipt), "Lease loss must leave a potentially in-flight receipt")
                    closed = self.manager.force_cleanup_task(key, reason="Isolated test closure while worker paused")
                    self.assertEqual(closed["status"], "uncertain", "Closure must preserve uncertainty")
                    closed_job = reservations.store.get(job_key)
                    resource_key = reservations.resource_key("test.Book", 7)
                    reservations._write_handover(resource_key, key, closed_job["owner"], "default")
                    self.redeliver(receipt)
                    self.wait_for(lambda: len(self.observed(identity)) == 4, "Monitor must process the closed duplicate")
                    self.assertTrue(self.retained(receipt), "Closure alone cannot consume the receipt")
                finally:
                    (self.directory / f"{key}.finish").touch()
                    os.kill(worker_pid, signal.SIGCONT)
                self.wait_for(lambda: len(self.observed(identity)) == 5, "Original worker must report its actual end")
                self.assertTrue(self.retained(receipt), "The closed original must leave the receipt for classification")
                events = self.lifecycle_events(key)
                self.redeliver(receipt)
                self.wait_for(lambda: len(self.observed(identity)) == 6, "Monitor must process the ended receipt")
                self.assertFalse(self.retained(receipt), "Confirmed end must allow safe closed acknowledgement")
                self.assertEqual(list(self.directory.glob(f"{key}.called.*")), calls, "Redelivery cannot replay business work")
                self.assertEqual(self.lifecycle_events(key), events, "Acknowledgement must leave callback and cleanup counts unchanged")
                self.assertEqual(
                    self.manager.check_conflict({"test.Book": {7}}), {7},
                    "Broker acknowledgement must preserve an unresolved handover marker",
                )

    def test_final_receipts_without_public_results(self):
        """Acknowledge known-final work with expired or failed result publication."""
        with self.isolated_queue(self.file_cache()):
            jobs = {}
            for key in ("f3-result-expiry", "f3-publication", "f3-queued-close", "f3-queue-expiry"):
                receipt, identity = self.launch(key)
                jobs[key] = receipt, identity
                if key in ("f3-result-expiry", "f3-publication", "f3-queue-expiry"):
                    (self.directory / f"{receipt.pk}.lose-ack").touch()
                if key == "f3-publication":
                    (self.directory / f"{key}.fail-publication").touch()
                if key == "f3-queued-close":
                    self.manager.force_cleanup_task(key, reason="Isolated test closure before first claim")
                if key == "f3-queue-expiry":
                    reservations = Reservations(self.manager)
                    reservations.store.change(
                        reservations._task_key(key), lambda job: ({**job, "deadline": time() - 1}, None),
                    )
            with self.live_cluster():
                for key, (receipt, identity) in jobs.items():
                    self.wait_for(lambda: self.observed(identity), f"Monitor must observe {key}")
                    if key != "f3-queued-close":
                        self.assertTrue(self.retained(receipt), "Injected acknowledgement loss must leave the same receipt")
                        if key == "f3-result-expiry":
                            self.assertEqual(
                                self.lifecycle_events(key)[0], 1,
                                "The original completion must exercise the callback before redelivery",
                            )
                            self.wait_for(
                                lambda: self.manager.get_task_identity(key) is None,
                                "Public result visibility must expire before redelivery",
                            )
                        if key == "f3-publication":
                            from task_coordinator.state import get_terminal_record

                            self.assertIsNone(
                                get_terminal_record(self.config, identity, for_cleanup=True),
                                "Injected publication failure must leave no public terminal record",
                            )
                            self.assertEqual(self.lifecycle_events(key), (0, 0), "Publication failure must defer dispatch")
                        events = self.lifecycle_events(key)
                        self.redeliver(receipt)
                        self.wait_for(lambda: len(self.observed(identity)) == 2, f"Monitor must observe redelivery of {key}")
                        self.assertEqual(self.lifecycle_events(key), events, "Final redelivery must skip callback and cleanup")
                    else:
                        self.assertEqual(
                            self.lifecycle_events(key), (0, 1),
                            "The queued force-close must clean up once without a completion callback",
                        )
                    self.assertFalse(self.retained(receipt), f"Monitor must acknowledge the safe receipt for {key}")
                    calls = list(self.directory.glob(f"{key}.called.*"))
                    expected = 0 if key in ("f3-queued-close", "f3-queue-expiry") else 1
                    self.assertEqual(len(calls), expected, f"{key} must invoke the callable the expected number of times")

    def test_final_execution_cannot_acknowledge_another_receipt(self):
        """The monitor must keep a token that references a different signed package."""
        with self.isolated_queue(self.file_cache()):
            key = "f3-final"
            receipt, identity = self.launch(key)
            other, other_identity = self.launch("f3-other")
            self.receipts.filter(pk=other.pk).update(lock=timezone.now() + timedelta(minutes=5))
            self.manager.force_cleanup_task(key, reason="Isolated test closure before first claim")
            fault = self.directory / f"{key}.wrong-receipt"
            fault.write_text(str(other.pk))
            with self.live_cluster():
                self.wait_for(lambda: self.observed(identity), "Monitor must process the mismatched receipt")
                self.assertTrue(self.retained(other), "A final execution must not acknowledge a different receipt")
                self.assertTrue(self.retained(receipt), "The original broker row must remain after mismatch")
                fault.unlink()
                self.redeliver(receipt)
                self.wait_for(lambda: len(self.observed(identity)) == 2, "Monitor must process the matching receipt")
                self.assertFalse(self.retained(receipt), "The matching receipt must be acknowledged")
                self.assertTrue(self.retained(other), "Acknowledging the matching receipt must leave other rows")
                self.redeliver(other)
                self.wait_for(lambda: self.observed(other_identity), "Other work must still run normally")
                self.assertFalse(self.retained(other), "Other work must acknowledge its own receipt")

    def test_legacy_missing_and_reused_identity_cannot_claim(self):
        """Recognise older coordinator deliveries without touching unrelated jobs."""
        # This case tests identity, so cluster startup must fit within the claim window.
        with self.isolated_queue(self.file_cache(), conflict_ttl=30):
            pending = []
            for key in ("f3-missing", "f3-legacy", "f3-deadline", "f3-old"):
                receipt, identity = self.launch(key)
                pending.append((receipt, identity))
                if key == "f3-missing":
                    package = SignedPackage.loads(receipt.payload)
                    package.pop("_coordinator_identity")
                    self.receipts.filter(pk=receipt.pk).update(payload=SignedPackage.dumps(package))
                if key == "f3-legacy":
                    package = SignedPackage.loads(receipt.payload)
                    package.pop("_coordinator_identity")
                    package["func"] = package.pop("_coordinator_callable")
                    package["ack_failure"] = True
                    self.receipts.filter(pk=receipt.pk).update(payload=SignedPackage.dumps(package))
                if key == "f3-deadline":
                    package = SignedPackage.loads(receipt.payload)
                    package["_coordinator_identity"]["execution"]["locator"]["claim_deadline"] += 60
                    self.receipts.filter(pk=receipt.pk).update(payload=SignedPackage.dumps(package))
                if key == "f3-old":
                    caches["f3"].delete(identity_key(self.config, key))
                    reservations = Reservations(self.manager)
                    owner = reservations.store.change(reservations._task_key(key), lambda job: (None, job["owner"]))
                    reservations._membership(key, owner, False)
                    caches["f3"].delete(f"{self.manager.progress_prefix}{key}")
                    new_receipt, new_identity = self.launch(key)
                    self.assertNotEqual(identity, new_identity, "Reuse must produce a new execution identity")
            ordinary = SignedPackage.loads(pending[1][0].payload)
            ordinary["func"] = ordinary.pop("_coordinator_callable")
            ordinary.pop("_coordinator_identity")
            ordinary.pop("hook")
            ordinary["id"] = uuid4().hex
            ordinary["name"] = "f3-ordinary"
            ordinary["kwargs"] = {"task_key": "f3-ordinary"}
            (self.directory / "f3-ordinary.finish").touch()
            ordinary_receipt = self.broker.enqueue(SignedPackage.dumps(ordinary))
            with self.live_cluster():
                for receipt, identity in pending:
                    self.wait_for(lambda: self.observed(identity), "Monitor must process the uncertain delivery")
                    self.assertEqual(self.observed(identity), ["False"], "Suppressed delivery must skip result saving")
                    self.assertTrue(self.retained(receipt), "Monitor must keep the unclassifiable receipt")
                self.wait_for(lambda: self.observed(new_identity), "Replacement execution must reach the monitor")
                self.assertFalse(self.retained(new_receipt), "The replacement may finish and acknowledge its own receipt")
                self.wait_for(
                    lambda: not self.receipts.filter(pk=ordinary_receipt).exists(),
                    "Ordinary q2 job must still acknowledge its receipt",
                )
                self.assertEqual(
                    len(list(self.directory.glob("f3-ordinary.called.*"))), 1, "Ordinary q2 jobs must invoke their callable",
                )
                for _, identity in pending:
                    calls = list(self.directory.glob(f"{identity.task_key}.called.*"))
                    expected = 1 if identity.task_key == new_identity.task_key else 0
                    self.assertEqual(len(calls), expected, "Only the replacement execution can call business logic")
                self.assertEqual(self.receipts.count(), 4, "Count the four deliberately uncertain identities")
                print("F3 identity controls: 4 receipts requiring recovery (missing, legacy, altered deadline, reused key)")

    def test_operator_recovery_after_database_cache_culling(self):
        """Count actual receipts across baseline and pressured shared caches."""
        from django_q.models import Task

        redis_password = os.environ.get("REDIS_PASSWORD")
        if not redis_password:
            self.skipTest("Dev Compose Redis credentials are required for the F3 cache comparison")
        redis = {
            "BACKEND": "django_redis.cache.RedisCache",
            "LOCATION": "redis://redis:6379/15",
            "KEY_PREFIX": f"f3-{uuid4().hex}",
            "OPTIONS": {"PASSWORD": redis_password},
        }
        for name, max_entries in (("redis", None), ("database-baseline", 300), ("database-pressured", 20)):
            with self.subTest(cache=name):
                table = "f3_coordination_cache"
                database_cache = {
                    "BACKEND": "django.core.cache.backends.db.DatabaseCache", "LOCATION": table,
                    "OPTIONS": {"MAX_ENTRIES": max_entries, "CULL_FREQUENCY": 2},
                }
                if max_entries is not None:
                    expires_type = models.DateTimeField().db_type(connection)
                    with connection.cursor() as cursor:
                        cursor.execute(
                            f"CREATE TABLE {table} (cache_key varchar(255) PRIMARY KEY, value text, expires {expires_type})",
                        )
                try:
                    with self.isolated_queue(redis if max_entries is None else database_cache):
                        receipt, identity = self.launch(f"f3-{name}")
                        for item in range(35):
                            caches["f3"].set(f"zz-pressure-{item:03}", item, timeout=None)
                        lost = get_cleanup_identity(self.config, identity.task_key) is None
                        self.assertEqual(lost, name == "database-pressured", "Only pressure must cull the genuine identity")
                        with self.live_cluster():
                            self.wait_for(lambda: self.observed(identity), "Monitor must process the cache test receipt")
                            self.assertEqual(self.retained(receipt), lost, "Only missing identity must require recovery")
                            if lost:
                                self.redeliver(receipt)
                                self.wait_for(lambda: len(self.observed(identity)) == 2, "Lost identity must redeliver")
                                self.assertTrue(self.retained(receipt), "Unclassifiable redelivery must retain the row")
                        needing_recovery = self.receipts.count()
                        removed = 0
                        if lost:
                            # The context above has joined the qcluster, including workers and monitor.
                            self.assertEqual(self.observed(identity), ["False", "False"], "Recovery must skip both deliveries")
                            self.assertFalse(Task.objects.filter(id=identity.execution.id).exists(), "No task result may be saved")
                            inspected = self.receipts.get(pk=receipt.pk)
                            self.assertEqual(
                                SignedPackage.loads(inspected.payload)["id"], identity.execution.id,
                                "Operators must match the reviewed receipt to the incident",
                            )
                            removed, _ = self.receipts.filter(pk=inspected.pk, payload=inspected.payload).delete()
                            self.assertEqual(removed, 1, "Operator must remove only the identified receipt")
                            with self.live_cluster():
                                control, control_identity = self.launch("f3-after-recovery")
                                self.wait_for(lambda: self.observed(control_identity), "Restarted cluster must process a control")
                                self.assertFalse(self.retained(control), "The control must be acknowledged normally")
                                self.assertFalse(self.retained(receipt), "The recovered receipt must stay gone after restart")
                        outstanding = self.receipts.count()
                        self.assertEqual(needing_recovery, int(lost), "Count unique receipts needing operator recovery")
                        self.assertEqual(outstanding, 0, "The rehearsal must account for remaining receipts")
                        print(f"F3 {name}: requiring recovery={needing_recovery}, removed={removed}, outstanding={outstanding}")
                finally:
                    if max_entries is not None:
                        with connection.cursor() as cursor:
                            cursor.execute(f"DROP TABLE {table}")
