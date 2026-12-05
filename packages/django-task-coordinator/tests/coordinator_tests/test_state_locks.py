from threading import Event
from time import monotonic, time
from unittest.mock import patch

from django.test import TestCase

from task_coordinator.lease import WorkerLease
from task_coordinator.reservations import Reservations

from coordinator_tests.managers import CoordinatorAsyncManager as AsyncManager


class AsyncManagerTestMixin:
    """Clear only the coordinator cache before each manager test."""

    def setUp(self):
        super().setUp()
        self.async_manager = AsyncManager()
        self.async_manager.cache.clear()


class TestActiveTasks(AsyncManagerTestMixin, TestCase):
    def test_get_active_tasks(self):
        """Test retrieval of active tasks."""
        active_tasks = self.async_manager.get_active_tasks()
        self.assertIsInstance(active_tasks, set, "Expected active tasks to be a set")
        self.assertEqual(len(active_tasks), 0, "Expected no active tasks initially")

    def test_add_and_remove_active_task(self):
        """Test adding and removing an active task."""
        task_id = "test_task_1"
        conflict_ids = {"myapp.TestModel": {1, 2, 3}}

        self.async_manager.add_active_task(task_id, conflict_ids)

        active_tasks = self.async_manager.get_active_tasks()
        self.assertIn(task_id, active_tasks, "Task should be in active tasks after addition")

        self.async_manager.remove_active_task(task_id)
        active_tasks = self.async_manager.get_active_tasks()
        self.assertNotIn(task_id, active_tasks, "Task should not be in active tasks after removal")

    def test_cleanup_active_tasks(self):
        """Missing retained identity cannot authorize cleanup of active tasks."""
        task_id_1 = "test_task_1"
        task_id_2 = "test_task_2"
        self.async_manager.add_active_task(task_id_1, {"myapp.TestModel": {1, 2}})
        self.async_manager.add_active_task(task_id_2, {"myapp.TestModel": {3, 4}})
        active_tasks = self.async_manager.get_active_tasks()
        self.assertEqual(len(active_tasks), 2, "Should have 2 active tasks before cleanup")
        self.assertIn(task_id_1, active_tasks)
        self.assertIn(task_id_2, active_tasks)

        with patch("task_coordinator.q2.task_model") as mock_task:
            self.async_manager.cleanup_active_tasks()
            mock_task.assert_not_called()

        active_tasks = self.async_manager.get_active_tasks()
        self.assertEqual(active_tasks, {task_id_1, task_id_2}, "Tasks without identity evidence must remain active")


class TestConflictDetection(AsyncManagerTestMixin, TestCase):
    """Test core conflict detection functionality using dual-key system."""

    def test_add_conflict_ids_success(self):
        """Test successful atomic reservation of conflict IDs."""
        task_id = "task_123"
        result = self.async_manager.add_conflict_ids(
            task_id, {"myapp.Book": {1, 2, 3}, "myapp.Author": {10, 20}}
        )
        self.assertTrue(result, "Should successfully acquire all conflict locks")
        self.assertEqual(
            Reservations(self.async_manager).owner("myapp.Book", 1),
            task_id,
            "Per-object lock should contain task ID",
        )
        self.assertEqual(
            Reservations(self.async_manager).owner("myapp.Book", 2),
            task_id,
            "Per-object lock should contain task ID",
        )
        self.assertEqual(
            Reservations(self.async_manager).owner("myapp.Author", 10),
            task_id,
            "Per-object lock should contain task ID",
        )
        tracking_set = set(Reservations(self.async_manager).resources(task_id))
        self.assertIsInstance(tracking_set, set, "Tracking set should exist")
        self.assertGreater(len(tracking_set), 0, "Tracking set should contain lock keys")

    def test_add_conflict_ids_conflict_detected(self):
        """Test conflict detection when some objects already locked."""
        task_1 = "task_first"
        task_2 = "task_second"
        self.assertTrue(
            self.async_manager.add_conflict_ids(task_1, {"myapp.Book": {1, 2, 3}}),
            "First task should acquire locks",
        )
        self.assertFalse(
            self.async_manager.add_conflict_ids(task_2, {"myapp.Book": {2, 3, 4}}),
            "Second task should fail due to conflicts",
        )
        self.assertEqual(
            Reservations(self.async_manager).owner("myapp.Book", 2),
            task_1,
            "Original task should retain its locks",
        )
        self.assertIsNone(
            Reservations(self.async_manager).owner("myapp.Book", 4),
            "Failed task should have no locks due to rollback",
        )

    def test_check_conflict_no_conflicts(self):
        """Test conflict checking with no existing locks."""
        conflicts = self.async_manager.check_conflict(
            {"myapp.Book": [1, 2, 3], "myapp.Author": [10, 20]}
        )
        self.assertEqual(len(conflicts), 0, "Should detect no conflicts with empty cache")

    def test_check_conflict_with_conflicts(self):
        """Test conflict detection with existing locks."""
        self.async_manager.add_conflict_ids("existing_task", {"myapp.Book": {2, 5}})
        conflicts = self.async_manager.check_conflict(
            {"myapp.Book": [1, 2, 3], "myapp.Author": [10, 20]}
        )
        self.assertEqual(conflicts, {2}, "Should detect conflict on Book ID 2")

    def test_remove_conflict_ids_cleanup(self):
        """Test complete cleanup of per-object locks and tracking sets."""
        task_id = "cleanup_task"
        self.async_manager.add_conflict_ids(
            task_id, {"myapp.Book": {1, 2}, "myapp.Author": {10}}
        )
        self.assertEqual(
            Reservations(self.async_manager).owner("myapp.Book", 1),
            task_id,
            "Lock should exist before cleanup",
        )
        self.async_manager.remove_conflict_ids(task_id)
        self.assertIsNone(
            Reservations(self.async_manager).owner("myapp.Book", 1),
            "Per-object lock should be removed",
        )
        self.assertIsNone(
            Reservations(self.async_manager).owner("myapp.Author", 10),
            "Per-object lock should be removed",
        )
        self.assertFalse(
            Reservations(self.async_manager).resources(task_id),
            "Tracking set should be removed",
        )


class TestAtomicReservation(AsyncManagerTestMixin, TestCase):
    """Test atomic behavior and dual-key structure integrity."""

    def test_atomic_reservation_rollback(self):
        """Test that partial conflicts trigger complete rollback."""
        task_1 = "blocker_task"
        self.async_manager.add_conflict_ids(task_1, {"myapp.Book": {2}})
        task_2 = "rollback_task"
        result = self.async_manager.add_conflict_ids(task_2, {"myapp.Book": {1, 2, 3}})
        self.assertFalse(result, "Should fail due to conflict on Book:2")
        self.assertIsNone(
            Reservations(self.async_manager).owner("myapp.Book", 1),
            "Book:1 should not be locked (rollback)",
        )
        self.assertIsNone(
            Reservations(self.async_manager).owner("myapp.Book", 3),
            "Book:3 should not be locked (rollback)",
        )
        self.assertEqual(
            Reservations(self.async_manager).owner("myapp.Book", 2),
            task_1,
            "Original lock should be unchanged",
        )

    def test_dual_key_structure(self):
        """Test that both per-object locks and tracking sets are created correctly."""
        task_id = "dual_key_test"
        self.async_manager.add_conflict_ids(task_id, {"myapp.Book": {100, 200}})
        self.assertEqual(
            Reservations(self.async_manager).owner("myapp.Book", 100),
            task_id,
            "Per-object lock should store task ID",
        )
        self.assertEqual(
            Reservations(self.async_manager).owner("myapp.Book", 200),
            task_id,
            "Per-object lock should store task ID",
        )
        expected_lock_keys = {
            Reservations(self.async_manager).resource_key("myapp.Book", 100),
            Reservations(self.async_manager).resource_key("myapp.Book", 200),
        }
        self.assertEqual(
            set(Reservations(self.async_manager).resources(task_id)),
            expected_lock_keys,
            "Tracking set should contain lock keys",
        )

    def test_idempotent_cleanup(self):
        """Test that cleanup operations can be called multiple times safely."""
        task_id = "idempotent_test"
        self.async_manager.add_conflict_ids(task_id, {"myapp.Book": {1}})
        self.async_manager.remove_conflict_ids(task_id)
        try:
            self.async_manager.remove_conflict_ids(task_id)
            cleanup_success = True
        except Exception:
            cleanup_success = False
        self.assertTrue(cleanup_success, "Multiple cleanups should be safe (idempotent)")


class TestConcurrentAccess(AsyncManagerTestMixin, TestCase):
    """Test atomic reservation behavior under sequential access simulation."""

    def test_concurrent_atomic_reservation(self):
        """Preserve the existing rapid sequential reservation check."""
        conflict_ids = {"myapp.Book": {42}}
        self.assertTrue(
            self.async_manager.add_conflict_ids("concurrent_1", conflict_ids),
            "First concurrent task should succeed",
        )
        self.assertFalse(
            self.async_manager.add_conflict_ids("concurrent_2", conflict_ids),
            "Second concurrent task should fail atomically",
        )
        self.assertEqual(
            Reservations(self.async_manager).owner("myapp.Book", 42),
            "concurrent_1",
            "Only first task should hold the lock",
        )


class TestCleanupCacheAdd(AsyncManagerTestMixin, TestCase):
    def test_cache_add_atomicity(self):
        """Test that cache.add() provides true test-and-set behavior."""
        key = "powercrud:conflict:model:myapp.Book:999"
        self.assertTrue(self.async_manager.cache.add(key, "task_1", 300), "First cache.add() should succeed")
        self.assertFalse(self.async_manager.cache.add(key, "task_2", 300), "Second cache.add() should fail")
        self.assertEqual(self.async_manager.cache.get(key), "task_1", "Original value should be unchanged")


class TestActiveTaskIntegration(AsyncManagerTestMixin, TestCase):
    def test_add_active_task_no_double_locking(self):
        """Preserve the launch-path check that avoids locking twice."""
        task_key = "no_double_lock_test"
        self.async_manager.add_conflict_ids(task_key, {"myapp.Book": {50, 51}})
        result = self.async_manager.add_active_task(task_key, conflict_ids=None)
        self.assertTrue(result, "Active task should register without reacquiring locks")
        active_tasks = self.async_manager.get_active_tasks()
        self.assertIn(task_key, active_tasks, "Task should be registered as active")
        self.assertEqual(
            Reservations(self.async_manager).owner("myapp.Book", 50),
            task_key,
            "Original lock should remain unchanged",
        )
        self.assertEqual(
            Reservations(self.async_manager).owner("myapp.Book", 51),
            task_key,
            "Original lock should remain unchanged",
        )


class TestAttemptLeases(AsyncManagerTestMixin, TestCase):
    """Exercise delivery and renewal decisions against retained ownership."""

    def test_uncertain_handover_survives_replacement_cleanup(self):
        """A replacement can release its own reservation without clearing the original marker."""
        from django.test import override_settings

        reservations = Reservations(self.async_manager)
        resource = {"app.Book": {1}}
        key = reservations.resource_key("app.Book", 1)
        with override_settings(TASK_COORDINATOR_GUARDED_HANDOVER={reservations.resource_prefix: "default"}):
            reservations.prepare("old", "old-execution", guarded_alias="default")
            self.assertTrue(reservations.add("old", resource), "The original must reserve the resource")
            _, attempt = reservations.claim("old", "old-execution", False, 0)
            reservations.record_write_guards("old", attempt, "default", [key])
            self.assertTrue(reservations.close("old", execution="old-execution"), "Guard proof permits handover")

            reservations.prepare("unguarded", "unguarded-execution")
            self.assertFalse(reservations.add("unguarded", resource), "A writer without guard policy cannot bypass the marker")
            reservations.prepare("replacement", "replacement-execution", guarded_alias="default")
            self.assertTrue(reservations.add("replacement", resource), "The matching guarded writer may reserve the resource")
            self.assertTrue(reservations.close("replacement", execution="replacement-execution"))
            self.assertTrue(reservations.conflicts("app.Book", 1), "Replacement cleanup must preserve the unresolved predecessor")

            closed, _ = reservations.begin_close(
                "old", execution="old-execution", mode="force",
                override={"actor": "test operator", "reason": "controlled override"},
            )
            reservations.clear_resolved_handover("old", closed)
            self.assertFalse(reservations.conflicts("app.Book", 1), "The matching audited override can clear a marker")

    def test_retry_waits_for_the_previous_outcome(self):
        """A duplicate cannot run until q2 observes a confirmed stopped attempt."""
        reservations = Reservations(self.async_manager)
        reservations.prepare("task", "execution")
        self.assertTrue(
            self.async_manager.add_conflict_ids("task", {"test.Book": {1}}),
            "The first attempt needs an initial reservation",
        )
        status, first = reservations.claim("task", "execution", retry=True, max_attempts=2)
        self.assertEqual(status, "claimed", "The initial delivery must acquire an attempt")
        self.assertEqual(
            reservations.claim("task", "execution", retry=True, max_attempts=2)[0],
            "suppressed", "A live attempt must block receipt redelivery",
        )
        self.assertEqual(
            reservations.stop("task", first, retryable=True, max_attempts=2),
            (True, True), "A confirmed stop can be eligible for one retry",
        )
        self.assertEqual(
            reservations.claim("task", "execution", retry=True, max_attempts=2)[0],
            "suppressed", "A retry waits for the previous result to be observed",
        )
        reservations.allow_retry("task", first)
        status, second = reservations.claim("task", "execution", retry=True, max_attempts=2)
        self.assertEqual(status, "claimed", "An explicitly allowed retry may now run")
        self.assertNotEqual(second, first, "Every attempt needs a distinct token")
        self.assertFalse(reservations.renew("task", first), "A replaced attempt cannot renew")
        self.assertEqual(
            reservations.stop("task", second, retryable=True, max_attempts=2),
            (True, False), "The configured attempt limit must be respected",
        )

    def test_expiry_of_a_renewed_lease_requires_release_evidence(self):
        """The expired lease blocks old writes while the resource remains reserved."""
        reservations = Reservations(self.async_manager)
        reservations.prepare("task", "execution")
        self.assertTrue(
            self.async_manager.add_conflict_ids("task", {"test.Book": {1}}),
            "The running job must own one resource",
        )
        _, first = reservations.claim("task", "execution", retry=False, max_attempts=0)
        now, ttl = time(), self.async_manager.conflict_ttl
        with patch("task_coordinator.reservations.time", return_value=now + ttl / 2):
            self.assertTrue(reservations.renew("task", first), "A current running attempt can renew")
        with patch("task_coordinator.reservations.time", return_value=now + ttl + 1):
            self.assertFalse(
                self.async_manager.add_conflict_ids("challenger", {"test.Book": {1}}),
                "The running lease must survive the original queue deadline",
            )
        with patch("task_coordinator.reservations.time", return_value=now + ttl * 2):
            self.assertFalse(
                self.async_manager.add_conflict_ids("challenger", {"test.Book": {1}}),
                "The expired lease cannot release the old attempt's reservation",
            )
            self.assertFalse(reservations.renew("task", first), "A stale attempt cannot revive the reservation")
            self.assertEqual(
                reservations.claim("task", "execution", retry=True, max_attempts=0)[0],
                "expired_running", "A crashed or stale attempt cannot replay its old submission",
            )
            reservations.begin_close("task", execution="execution", mode="force")
            reservations.stop("task", first, retryable=False)
            self.assertEqual(
                reservations.release_closed("task", execution="execution")["released"], 1,
                "A late matching end report permits ordinary release without reopening admission",
            )
            self.assertTrue(
                self.async_manager.add_conflict_ids("challenger", {"test.Book": {1}}),
                "A replacement can acquire a resource safely released by its former owner",
            )

    def test_first_claim_and_unclaimed_expiry_have_one_order(self):
        """Whichever operation wins prevents the incompatible transition."""
        reservations = Reservations(self.async_manager)
        reservations.prepare("claim-first", "execution")
        reservations.prepare("expiry-first", "execution")
        status, _ = reservations.claim("claim-first", "execution", False, 0)
        self.assertEqual(status, "claimed", "A valid first claim must be admitted")
        with patch("task_coordinator.reservations.time", return_value=time() + 2 * self.async_manager.conflict_ttl):
            self.assertIsNone(
                reservations.invalidate_expired_queued("claim-first", "execution"),
                "After a claim, expiry can no longer report zero attempts",
            )
            self.assertIsNotNone(
                reservations.invalidate_expired_queued("expiry-first", "execution"),
                "An expired reservation with zero claims closes admission",
            )
            self.assertEqual(
                reservations.claim("expiry-first", "execution", False, 0), ("suppressed", None),
                "A first claim cannot reopen expired admission",
            )

    def test_stop_and_claim_contend_on_the_queued_record(self):
        """The queued target can cancel or lose to claim without stopping the worker."""
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        reservations = Reservations(self.async_manager)
        reservations.prepare("stop-race", "execution")
        start = Barrier(2)

        def run(operation, *args):
            """Align both operations before the conditional update."""
            start.wait(timeout=5)
            return operation(*args)

        with ThreadPoolExecutor(max_workers=2) as pool:
            stop = pool.submit(run, reservations.request_stop, "stop-race", "execution", None)
            claim = pool.submit(run, reservations.claim, "stop-race", "execution", False, 0)
            pair = stop.result(timeout=8), claim.result(timeout=8)[0]
        self.assertIn(pair, [("accepted", "suppressed"), ("stale", "claimed")])

    def test_stop_blocks_retry_before_monitor_admission(self):
        """A matching stop closes retry admission and a stale stop cannot close it."""
        reservations = Reservations(self.async_manager)
        reservations.prepare("retry-stop", "execution")
        _, attempt = reservations.claim("retry-stop", "execution", True, 0)
        self.assertEqual(reservations.stop("retry-stop", attempt, retryable=True), (True, True))
        self.assertEqual(reservations.request_stop("retry-stop", "execution", "old"), "stale")
        self.assertEqual(reservations.request_stop("retry-stop", "execution", attempt), "accepted")
        reservations.allow_retry("retry-stop", attempt)
        self.assertEqual(reservations.claim("retry-stop", "execution", True, 0), ("suppressed", None))

    def test_retry_claim_makes_previous_stop_target_stale(self):
        """A retry that wins admission keeps its own attempt and resources."""
        reservations = Reservations(self.async_manager)
        reservations.prepare("retry-claim", "execution")
        _, first = reservations.claim("retry-claim", "execution", True, 0)
        reservations.stop("retry-claim", first, retryable=True)
        reservations.allow_retry("retry-claim", first)
        status, second = reservations.claim("retry-claim", "execution", True, 0)
        self.assertEqual(status, "claimed")
        self.assertEqual(reservations.request_stop("retry-claim", "execution", first), "stale")
        self.assertFalse(reservations.stop_requested("retry-claim", second))

    def test_stop_and_retry_claim_contend_on_the_same_record(self):
        """Stop wins admission or returns stale after the new attempt claims."""
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        reservations = Reservations(self.async_manager)
        task = "stop-retry-race"
        reservations.prepare(task, "execution")
        _, first = reservations.claim(task, "execution", True, 0)
        reservations.stop(task, first, retryable=True)
        reservations.allow_retry(task, first)
        start = Barrier(2)

        def run(operation, *args):
            """Align the stop and the retry at the admission boundary."""
            start.wait(timeout=5)
            return operation(*args)

        with ThreadPoolExecutor(max_workers=2) as pool:
            stop = pool.submit(run, reservations.request_stop, task, "execution", first)
            claim = pool.submit(run, reservations.claim, task, "execution", True, 0)
            pair = stop.result(timeout=8), claim.result(timeout=8)[0]
        self.assertIn(pair, [("accepted", "suppressed"), ("stale", "claimed")])

    def test_worker_loss_after_stop_retains_the_reservation(self):
        """An expired lease cannot establish rollback or safe handover."""
        from task_coordinator.lifecycle import stop_status

        reservations = Reservations(self.async_manager)
        task = "stop-lost-worker"
        reservations.prepare(task, "execution")
        self.assertTrue(reservations.add(task, {"test.Book": {1}}))
        _, attempt = reservations.claim(task, "execution", True, 0)
        self.assertEqual(reservations.request_stop(task, "execution", attempt), "accepted")
        job = reservations.store.get(reservations._task_key(task))
        with patch("task_coordinator.reservations.time", return_value=job["deadline"] + 2 * reservations.ttl):
            closed = reservations.close_unresolved(task, "execution", job["owner"])
            self.assertEqual(stop_status(closed, None), ("stop_requested", True))
            self.assertEqual(reservations.release_closed(task, execution="execution")["released"], 0)
            self.assertIsNotNone(reservations.owner("test.Book", 1))
            self.assertEqual(reservations.claim(task, "execution", True, 0), ("suppressed", None))

    def test_simultaneous_first_claims_admit_one_attempt(self):
        """Two deliveries racing on the same reservation get one worker token."""
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        reservations = Reservations(self.async_manager)
        reservations.prepare("concurrent-claims", "execution")
        start = Barrier(2)

        def claim():
            """Align two deliveries immediately before their conditional update."""
            start.wait(timeout=5)
            return reservations.claim("concurrent-claims", "execution", False, 0)

        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = [pool.submit(claim) for _ in range(2)]
            statuses = [attempt.result(timeout=8)[0] for attempt in attempts]
        self.assertCountEqual(statuses, ["claimed", "suppressed"])
        job = reservations.store.get(reservations._task_key("concurrent-claims"))
        self.assertEqual(job["attempt_count"], 1, "The losing delivery cannot increment claim evidence")

    def test_transient_renewal_failure_recovers_the_same_attempt(self):
        """Retry an interrupted renewal inside the last confirmed lease."""
        self.async_manager.conflict_ttl = 6
        reservations = Reservations(self.async_manager)
        reservations.prepare("task", "execution")
        _, attempt = reservations.claim("task", "execution", retry=False, max_attempts=0)
        original_renew = Reservations.renew
        fault, recovered = Event(), Event()

        def renew(current, task, token):
            """Inject one backend failure into the actual renewal thread."""
            if not fault.is_set():
                fault.set()
                raise OSError("cache temporarily unavailable")
            result = original_renew(current, task, token)
            if result:
                recovered.set()
            return result

        with patch.object(Reservations, "renew", renew):
            lease = WorkerLease(self.async_manager, "task", attempt, monotonic())
            try:
                self.assertTrue(fault.wait(4), "The renewal thread must encounter the injected failure")
                self.assertTrue(recovered.wait(2), "The renewal thread must recover before its deadline")
                lease.check()
                self.assertFalse(lease.lost.is_set(), "A timely renewal may resume the same attempt")
            finally:
                lease.close()
                lease.thread.join(timeout=2)
