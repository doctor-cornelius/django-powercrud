"""Relocated reusable q2 lifecycle, progress, cleanup, and tracking checks."""

import json
import uuid
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import RequestFactory, TestCase
from django.utils import timezone

from coordinator_tests.managers import CoordinatorAsyncManager as AsyncManager
from coordinator_tests.managers import CoordinatorTrackingManager as ModelTrackingAsyncManager
from powercrud._coordinator.tracking import AsyncDashboardConfig
from powercrud._coordinator.exceptions import SubmissionRejected, SubmissionUncertain
from powercrud._coordinator.q2 import Q2Adapter
from powercrud._coordinator.reservations import Reservations
from powercrud._coordinator.types import Completion, ExecutionRef, ResultLookup, TaskIdentity
from powercrud._coordinator.state import (
    finished_key, get_terminal_record, identity_key, publish_terminal, retired_key, submission_key, task_index_key,
)
from coordinator_tests.managers import coordinator_manager_factory
from coordinator_tests.testapp.models import AsyncTaskRecord
from coordinator_tests.workers import simple_test_worker
from coordinator_tests.q2_testing import q2_submission


class AsyncManagerTestMixin:
    """Clear only the isolated coordination cache around each manager test."""

    def setUp(self):
        super().setUp()
        self.async_manager = AsyncManager()
        self.async_manager.cache.clear()

    def _retain_identity(self, task_name, execution_id):
        """Retain a task-to-q2 reference for polling and cleanup contracts."""
        identity = TaskIdentity(
            task_name,
            self.async_manager.get_manager_spec(),
            self.async_manager.get_coordination_config().to_snapshot(),
            ExecutionRef(
                "q2",
                execution_id,
                {"cached": False, "result_cache": "default", "options": {"ack_failure": True}},
            ),
        )
        self.async_manager.put_task_identity(identity)
        return identity


class DummyCustomManager(AsyncManager):
    """Suite-owned custom manager used to qualify manager reconstruction."""

    pass


class LifecycleTrackingManager(AsyncManager):
    """Importable manager that records launch lifecycle events."""

    def __init__(self):
        super().__init__()
        self.lifecycle_events = []

    def async_task_lifecycle(self, event, task_name=None, **kwargs):
        """Capture events while preserving the normal manager launch path."""
        self.lifecycle_events.append(
            {"event": event, "task_id": task_name, "kwargs": kwargs}
        )


class TestSysFunctions(AsyncManagerTestMixin, TestCase):
    def test_cache_working(self):
        (
            self.assertTrue(self.async_manager.validate_async_cache()),
            "Async cache should be valid",
        )

    def test_q2_cluster_working(self):
        (
            self.assertTrue(self.async_manager.validate_async_qcluster()),
            "Async QCluster should be valid",
        )

    def test_async_working(self):
        """Test if async functionality is working."""
        (
            self.assertTrue(self.async_manager.validate_async_system()),
            "Async system should be valid",
        )

class TestCleanupUtilities(AsyncManagerTestMixin, TestCase):
    def _prepare_active_task(self, task_name: str, conflict_ids: dict[str, set[int]]):
        self.async_manager.add_conflict_ids(task_name, conflict_ids)
        self.async_manager.add_active_task(task_name)

    def test_cleanup_completed_tasks_removes_artifacts(self):
        task_name = "cleanup-task-success"
        execution_id = "cleanup-success-execution"
        conflict_ids = {"coordinator_testapp.Book": {42}}
        self._prepare_active_task(task_name, conflict_ids)
        self._retain_identity(task_name, execution_id)

        with patch("powercrud._coordinator.q2.fetch", return_value=SimpleNamespace(
            id=execution_id,
            name=task_name,
            success=True,
            stopped=timezone.now(),
            result={"ok": True},
        )) as fetch:
            summary = self.async_manager.cleanup_completed_tasks()
        fetch.assert_called_once_with(execution_id, wait=0, cached=False)

        self.assertIn(task_name, summary["cleaned"])
        clean_details = summary["cleaned"][task_name]
        self.assertEqual(clean_details["conflict_lock_keys"], 1)
        self.assertEqual(clean_details["progress_entries"], 1)
        self.assertIsNone(
            self.async_manager.cache.get(
                f"{self.async_manager.conflict_model_prefix}coordinator_testapp.Book:42"
            )
        )
        self.assertNotIn(task_name, self.async_manager.get_active_tasks())

    def test_cleanup_reconciles_a_cached_final_result(self):
        """A cached q2 result is sufficient terminal evidence for normal reconciliation."""
        task_name = "cleanup-cached-final-result"
        execution_id = "cleanup-cached-final-execution"
        identity = TaskIdentity(
            task_name,
            self.async_manager.get_manager_spec(),
            self.async_manager.get_coordination_config().to_snapshot(),
            ExecutionRef(
                "q2",
                execution_id,
                {"cached": True, "result_cache": "default", "options": {"ack_failure": True}},
            ),
        )
        self.async_manager.put_task_identity(identity)
        reservations = Reservations(self.async_manager)
        reservations.prepare(task_name, execution_id)
        self.async_manager.add_conflict_ids(task_name, {"coordinator_testapp.Book": {42}})
        self.async_manager.add_active_task(task_name)

        with patch("powercrud._coordinator.q2.fetch_cached", return_value=SimpleNamespace(
            id=execution_id,
            name=task_name,
            success=True,
            stopped=timezone.now(),
            result={"cached": "value"},
        )) as fetch_cached:
            summary = self.async_manager.cleanup_completed_tasks()

        fetch_cached.assert_called_once_with(execution_id, broker=None)
        self.assertIn(task_name, summary["cleaned"], "Normal reconciliation should accept a saved cached final result")
        self.assertEqual(summary["cleaned"][task_name]["conflict_lock_keys"], 1, "Cached-result reconciliation should release the task's actual resource")

    def test_cleanup_skips_running_tasks(self):
        task_name = "cleanup-task-running"
        execution_id = "cleanup-running-execution"
        conflict_ids = {"coordinator_testapp.Book": {99}}
        self._prepare_active_task(task_name, conflict_ids)
        self._retain_identity(task_name, execution_id)

        with patch("powercrud._coordinator.q2.fetch", return_value=SimpleNamespace(
            id=execution_id,
            name=task_name,
            success=None,
            started=timezone.now(),
        )) as fetch:
            summary = self.async_manager.cleanup_completed_tasks()
        fetch.assert_called_once_with(execution_id, wait=0, cached=False)

        self.assertIn(task_name, summary["skipped"])
        self.assertIn(task_name, self.async_manager.get_active_tasks())

    def test_force_cleanup_releases_only_the_retained_reservation(self):
        task_name = "force-cleanup-task"
        execution_id = "force-cleanup-execution"
        identity = self._retain_identity(task_name, execution_id)
        Reservations(self.async_manager).prepare(task_name, execution_id)
        self.async_manager.add_conflict_ids(task_name, {"coordinator_testapp.Book": {123}})
        self.async_manager.add_active_task(task_name)

        result = self.async_manager.force_cleanup_task(task_name, reason="operator confirmed stuck")

        self.assertEqual(result["status"], "cleaned", "Force cleanup should close the identified reservation")
        self.assertEqual(result["conflict_lock_keys"], 1, "Force cleanup should report the resource key it actually deleted")
        self.assertTrue(result["execution_unknown"], "Force cleanup must report that execution may still be running")
        self.assertIsNone(self.async_manager.get_progress(task_name), "Late progress must not recreate a removed entry")
        self.async_manager.update_progress(task_name, "late worker progress")
        self.assertIsNone(self.async_manager.get_progress(task_name), "A closed execution must not publish late progress")
        self.assertFalse(self.async_manager.is_active_task(task_name), "Force cleanup should remove active membership")
        self.assertEqual(self.async_manager.get_task_identity(task_name), identity, "Force cleanup must preserve the single-use task identity")

    def test_force_cleanup_requires_reason_and_is_repeatable(self):
        with self.assertRaises(ValueError, msg="Force cleanup requires an operator reason"):
            self.async_manager.force_cleanup_task("missing", reason=" ")

    def test_terminal_admission_and_force_close_have_one_reservation_order(self):
        """A reservation records which side won before the terminal snapshot is published."""
        task_name = "force-result-order"
        execution_id = "force-result-order-execution"
        self._retain_identity(task_name, execution_id)
        reservations = Reservations(self.async_manager)
        reservations.prepare(task_name, execution_id)
        completion = Completion(
            task_name,
            ExecutionRef("q2", execution_id, {}),
            success=True,
            result={"accepted": True},
            finality=True,
            finality_reason="q2_successful_return",
        )

        self.assertTrue(reservations.accept_terminal(task_name, execution_id, completion), "The live reservation should admit the first terminal result")
        reservations.begin_close(task_name, execution=execution_id, mode="force", reason="operator reason")
        closed = reservations.store.get(reservations._task_key(task_name))
        self.assertEqual(closed["terminal_completion"], completion, "Force close must retain a result that won the reservation ordering")

        other = "force-first-order"
        other_execution = "force-first-order-execution"
        reservations.prepare(other, other_execution)
        reservations.begin_close(other, execution=other_execution, mode="force", reason="operator reason")
        late = Completion(
            other,
            ExecutionRef("q2", other_execution, {}),
            success=True,
            finality=True,
            finality_reason="q2_successful_return",
        )
        self.assertFalse(reservations.accept_terminal(other, other_execution, late), "A result arriving after force close must lose admission")

    def test_late_completion_after_force_close_cannot_clear_replacement_reservation(self):
        """A callback arriving after force close cannot publish or release a new owner's lock."""
        task_name = "force-callback-original"
        execution_id = "force-callback-original-execution"
        resource_id = "force-callback-resource"
        identity = self._retain_identity(task_name, execution_id)
        reservations = Reservations(self.async_manager)
        reservations.prepare(task_name, execution_id)
        self.assertTrue(self.async_manager.add_conflict_ids(task_name, {"coordinator_testapp.Book": {resource_id}}), "The original task should own the resource before force close")
        self.async_manager.add_active_task(task_name)
        force_result = self.async_manager.force_cleanup_task(task_name, reason="operator confirmed stale")
        self.assertEqual(force_result["status"], "cleaned", "Force cleanup should close the original reservation")

        replacement = "force-callback-replacement"
        replacement_execution = "force-callback-replacement-execution"
        reservations.prepare(replacement, replacement_execution)
        self.assertTrue(self.async_manager.add_conflict_ids(replacement, {"coordinator_testapp.Book": {resource_id}}), "The replacement should acquire the released resource")
        late = Completion(
            task_name,
            ExecutionRef("q2", execution_id, {}),
            success=True,
            result={"late": True},
            finality=True,
            finality_reason="q2_successful_return",
        )

        self.async_manager._q2_adapter.dispatch_completion(SimpleNamespace(
            id=execution_id,
            name=task_name,
            success=True,
            result={"late": True},
            started=None,
            stopped=timezone.now(),
            kwargs={"_coordinator_identity": identity.to_mapping()},
        ))
        self.async_manager.complete(late)

        self.assertIsNone(self.async_manager.get_task_observation(task_name)["finished_at"], "A callback after force close must not publish a terminal outcome")
        self.assertEqual(reservations.owner("coordinator_testapp.Book", resource_id), replacement, "The late callback must not clear a replacement owner")

    def test_force_cleanup_wins_while_public_lookup_holds_a_final_result(self):
        """Polling and reconciliation must both admit lookup results before publication."""
        manager = self.async_manager
        config = manager.get_coordination_config()
        reservations = Reservations(manager)
        for reconcile in (False, True):
            with self.subTest(reconcile=reconcile):
                task = f"lookup-force-{reconcile}"
                resource = f"resource-{task}"
                replacement = f"replacement-{task}"
                identity = self._retain_identity(task, f"{task}-execution")
                reservations.prepare(task, identity.execution.id)
                self.assertTrue(manager.add_conflict_ids(task, {"app.Book": {resource}}))
                completion = Completion(task, identity.execution, success=True, result={"late": True}, finality=True)

                def lookup(ref, *, wait_ms):
                    """Close the owner after the lookup has obtained the result."""
                    if ref.id != identity.execution.id:
                        return ResultLookup(kind="missing")
                    outcome = manager.force_cleanup_task(task, reason="operator won")
                    self.assertEqual(outcome["conflict_lock_keys"], 1)
                    reservations.prepare(replacement, f"{replacement}-execution")
                    self.assertTrue(manager.add_conflict_ids(replacement, {"app.Book": {resource}}))
                    return ResultLookup(kind="found", completion=completion)

                with patch.object(manager._q2_adapter, "lookup", side_effect=lookup):
                    if reconcile:
                        result = manager.cleanup_completed_tasks()
                        self.assertNotIn(task, result["cleaned"], "The losing reconciliation cannot claim cleanup")
                    else:
                        result = manager.get_task_observation(task, cache_only=False)
                        self.assertFalse(result["terminal"], "Polling must hide the losing result")

                self.assertIsNone(get_terminal_record(config, identity), "The losing publisher must write no result")
                self.assertEqual(reservations.owner("app.Book", resource), replacement, "The replacement must keep ownership")

    def test_polling_publishes_first_admitted_result(self):
        """A second final result cannot replace the admitted result before publication."""
        manager = self.async_manager
        task = "first-admitted-result"
        identity = self._retain_identity(task, f"{task}-execution")
        reservations = Reservations(manager)
        reservations.prepare(task, identity.execution.id)
        first = Completion(
            task, identity.execution, success=True, result={"value": "first"},
            finished_at=timezone.now(), finality=True,
        )
        reservations.accept_terminal(task, identity.execution.id, first)
        second = Completion(task, identity.execution, success=True, result={"value": "second"}, finality=True)
        with patch.object(manager._q2_adapter, "lookup", return_value=ResultLookup(kind="found", completion=second)):
            observed = manager.get_task_observation(task, cache_only=False)

        self.assertEqual(observed["details"]["value"], first.result, "Publication must use the first admitted result")
        self.assertEqual(observed["finished_at"], first.finished_at, "Publication must use the admitted timestamp")

    def test_repeated_force_cleanup_keeps_original_reason(self):
        task_name = "force-cleanup-repeat"
        execution_id = "force-cleanup-repeat-execution"
        identity = self._retain_identity(task_name, execution_id)
        reservations = Reservations(self.async_manager)
        reservations.prepare(task_name, execution_id)
        self.async_manager.add_active_task(task_name)

        first = self.async_manager.force_cleanup_task(task_name, reason="operator approved")
        second = self.async_manager.force_cleanup_task(task_name, reason="different retry reason")

        self.assertEqual(first["status"], "cleaned", "The first force request should close the reservation")
        self.assertEqual(second["status"], "already_cleaned", "A repeated request should be idempotent")
        self.assertEqual(second["reason"], "operator approved", "Repeat reports must preserve the original operator reason")

    def test_force_cleanup_resumes_after_dashboard_cleanup_failure(self):
        task_name = "force-cleanup-interrupted"
        execution_id = "force-cleanup-interrupted-execution"
        self._retain_identity(task_name, execution_id)
        reservations = Reservations(self.async_manager)
        reservations.prepare(task_name, execution_id)
        self.async_manager.add_active_task(task_name)
        with patch.object(type(self.async_manager), "cleanup_dashboard_data", side_effect=[RuntimeError("cache outage"), 0]):
            with self.assertRaisesRegex(RuntimeError, "cache outage"):
                self.async_manager.force_cleanup_task(task_name, reason="operator approved")
            result = self.async_manager.force_cleanup_task(task_name, reason="retry reason")

        self.assertEqual(result["status"], "resumed", "A repeated force request should finish pending artifact cleanup")
        self.assertEqual(result["reason"], "operator approved", "Resuming cleanup must keep the first operator reason")
        job = reservations.store.get(reservations._task_key(task_name))
        self.assertFalse(job["cleanup_pending"], "Completed cleanup should clear its pending marker")

    def test_normal_sweep_resumes_force_cleanup_after_active_membership_is_lost(self):
        """The identity index keeps interrupted cleanup discoverable without active membership."""
        task_name = "force-cleanup-index-recovery"
        execution_id = "force-cleanup-index-recovery-execution"
        self._retain_identity(task_name, execution_id)
        reservations = Reservations(self.async_manager)
        reservations.prepare(task_name, execution_id)
        self.async_manager.add_active_task(task_name)
        with patch.object(type(self.async_manager), "cleanup_dashboard_data", side_effect=RuntimeError("dashboard unavailable")):
            with self.assertRaisesRegex(RuntimeError, "dashboard unavailable"):
                self.async_manager.force_cleanup_task(task_name, reason="operator confirmed stuck")
        job = reservations.store.get(reservations._task_key(task_name))
        reservations._membership(task_name, job["owner"], False)
        self.assertIn(task_name, reservations.store.get(task_index_key(self.async_manager.get_coordination_config())), "The identity should remain in the discovery index after interrupted cleanup")

        summary = self.async_manager.cleanup_completed_tasks()

        self.assertIn(task_name, summary["cleaned"], f"The indexed sweep should resume the pending close: {summary!r}")
        self.assertEqual(summary["cleaned"][task_name]["status"], "resumed", "The indexed sweep should resume the pending close")
        self.assertEqual(summary["cleaned"][task_name]["reason"], "operator confirmed stuck", "The first force reason should survive the retry")
        self.assertFalse(reservations.store.get(reservations._task_key(task_name))["cleanup_pending"], "The retry should finish the cleanup journal")

    def test_force_cleanup_resumes_after_partial_resource_release(self):
        """A resource-release interruption keeps the original force journal and retries remaining keys."""
        task_name = "force-cleanup-partial-release"
        execution_id = "force-cleanup-partial-release-execution"
        resource_ids = {401, 402}
        self._retain_identity(task_name, execution_id)
        reservations = Reservations(self.async_manager)
        reservations.prepare(task_name, execution_id)
        self.assertTrue(self.async_manager.add_conflict_ids(task_name, {"coordinator_testapp.Book": resource_ids}), "The task should initially own both test resources")
        self.async_manager.add_active_task(task_name)
        release = Reservations._release
        released_calls = 0

        def fail_on_second_release(store, key, owner):
            nonlocal released_calls
            released_calls += 1
            if released_calls == 2:
                raise RuntimeError("injected partial resource release")
            return release(store, key, owner)

        with patch.object(Reservations, "_release", autospec=True, side_effect=fail_on_second_release):
            with self.assertRaisesRegex(RuntimeError, "injected partial resource release"):
                self.async_manager.force_cleanup_task(task_name, reason="operator approved once")

        closed = reservations.store.get(reservations._task_key(task_name))
        remaining = [
            key for key, operation in closed["resources"].items()
            if reservations.store.get(key) == (task_name, closed["owner"], operation)
        ]
        self.assertEqual(len(remaining), 1, "One physical resource record should remain after the injected partial release")
        retry = self.async_manager.force_cleanup_task(task_name, reason="retry supplied a different reason")

        self.assertEqual(retry["status"], "resumed", "Force cleanup should resume its remaining resource release")
        self.assertEqual(retry["reason"], "operator approved once", "A retry must preserve the first force reason")
        self.assertEqual(retry["conflict_lock_keys"], 1, "The retry should count only the resource key it actually deletes")
        self.assertFalse(any(reservations.store.get(key) for key in closed["resources"]), "The completed retry should release both original resource records")

    def test_normal_cleanup_releases_expired_queued_reservation(self):
        task_name = "cleanup-expired-queued"
        execution_id = "cleanup-expired-queued-execution"
        self._retain_identity(task_name, execution_id)
        reservations = Reservations(self.async_manager)
        reservations.prepare(task_name, execution_id)
        self.async_manager.add_conflict_ids(task_name, {"coordinator_testapp.Book": {124}})
        self.async_manager.add_active_task(task_name)
        reservations.store.change(
            reservations._task_key(task_name),
            lambda job: ({**job, "deadline": 0}, None),
        )

        with patch.object(self.async_manager._q2_adapter, "lookup") as lookup:
            summary = self.async_manager.cleanup_completed_tasks()

        lookup.assert_not_called()
        self.assertIn(task_name, summary["cleaned"], "Expired work that never started can release its reservation")
        self.assertEqual(summary["cleaned"][task_name]["conflict_lock_keys"], 1, "Expiry cleanup should report the resource key it actually deleted")
        self.assertFalse(self.async_manager.is_active_task(task_name), "Safe expiry cleanup removes active membership")

    def test_lookup_failure_and_missing_progress_remain_protected_while_other_tasks_continue(self):
        """An unavailable result lookup does not abort a terminal neighbour or release uncertain work."""
        uncertain_task = "cleanup-lookup-failure"
        uncertain_execution = "cleanup-lookup-failure-execution"
        terminal_task = "cleanup-terminal-neighbour"
        terminal_execution = "cleanup-terminal-neighbour-execution"
        self._retain_identity(uncertain_task, uncertain_execution)
        terminal_identity = self._retain_identity(terminal_task, terminal_execution)
        reservations = Reservations(self.async_manager)
        reservations.prepare(uncertain_task, uncertain_execution)
        reservations.prepare(terminal_task, terminal_execution)
        self.async_manager.add_conflict_ids(uncertain_task, {"coordinator_testapp.Book": {701}})
        self.async_manager.add_conflict_ids(terminal_task, {"coordinator_testapp.Book": {702}})
        self.async_manager.add_active_task(uncertain_task)
        self.async_manager.add_active_task(terminal_task)
        self.assertEqual(reservations.claim(uncertain_task, uncertain_execution, retry=False, max_attempts=0)[0], "claimed", "The uncertain candidate should have a running attempt")
        self.async_manager.cache.delete(f"{self.async_manager.progress_prefix}{uncertain_task}")
        terminal_completion = Completion(
            terminal_task,
            terminal_identity.execution,
            success=True,
            result={"done": True},
            finality=True,
            finality_reason="q2_successful_return",
        )
        publish_terminal(self.async_manager.get_coordination_config(), terminal_identity, terminal_completion)

        with patch.object(self.async_manager._q2_adapter, "lookup", side_effect=OSError("q2 lookup unavailable")):
            summary = self.async_manager.cleanup_completed_tasks()

        self.assertIn(uncertain_task, summary["failed"], "A lookup error should be reported for only its candidate")
        self.assertIn(terminal_task, summary["cleaned"], "A terminal neighbour should still be reconciled after another lookup fails")
        uncertain_job = reservations.store.get(reservations._task_key(uncertain_task))
        resource_key = reservations.resource_key("coordinator_testapp.Book", 701)
        self.assertEqual(
            reservations.store.get(resource_key),
            (uncertain_task, uncertain_job["owner"], uncertain_job["resources"][resource_key]),
            "Missing progress and lookup failure must not release the uncertain task's resource",
        )

    def test_execution_bound_definite_rejection_reconciles_without_result_lookup(self):
        """A rejection attached to the prepared execution is safe release evidence."""
        task_name = "cleanup-definite-rejection"
        execution_id = "cleanup-definite-rejection-execution"
        self._retain_identity(task_name, execution_id)
        reservations = Reservations(self.async_manager)
        reservations.prepare(task_name, execution_id)
        self.async_manager.add_conflict_ids(task_name, {"coordinator_testapp.Book": {703}})
        self.async_manager.add_active_task(task_name)
        self.async_manager._record_submission_issue(task_name, "rejected", execution_id)

        with patch.object(self.async_manager._q2_adapter, "lookup") as lookup:
            summary = self.async_manager.cleanup_completed_tasks()

        lookup.assert_not_called()
        self.assertEqual(summary["cleaned"][task_name]["execution_unknown"], False, "Definite pre-delivery rejection establishes that the worker did not run")
        self.assertEqual(summary["cleaned"][task_name]["conflict_lock_keys"], 1, "Rejection cleanup should report the resource it deleted")

    def test_older_active_record_and_explicit_force_target_survive_missing_index_entry(self):
        """Legacy active tracking adopts indexed gaps; inactive records remain explicitly targetable."""
        from powercrud._coordinator.cache_operations import ConditionalCache

        active_key = "legacy-active-without-index"
        active_identity = self._retain_identity(active_key, "legacy-active-execution")
        active_reservations = Reservations(self.async_manager)
        active_reservations.prepare(active_key, active_identity.execution.id)
        self.async_manager.add_conflict_ids(active_key, {"coordinator_testapp.Book": {706}})
        self.async_manager.add_active_task(active_key)
        publish_terminal(
            self.async_manager.get_coordination_config(),
            active_identity,
            Completion(active_key, active_identity.execution, success=True, finality=True, finality_reason="saved result"),
        )

        inactive_key = "legacy-inactive-without-index"
        inactive_identity = self._retain_identity(inactive_key, "legacy-inactive-execution")
        inactive_reservations = Reservations(self.async_manager)
        inactive_reservations.prepare(inactive_key, inactive_identity.execution.id)
        self.async_manager.add_conflict_ids(inactive_key, {"coordinator_testapp.Book": {707}})
        for task_key in (active_key, inactive_key):
            ConditionalCache(self.async_manager.cache).change(
                task_index_key(self.async_manager.get_coordination_config()),
                lambda old, key=task_key: (set(old or ()) - {key}, None),
            )

        summary = self.async_manager.cleanup_completed_tasks()

        self.assertIn(active_key, summary["cleaned"], "An older active record should be adopted from the active registry")
        self.assertNotIn(inactive_key, summary["cleaned"], "An inactive out-of-index record should wait for an explicit task key")
        with patch.object(type(self.async_manager), "cleanup_dashboard_data", side_effect=OSError("interrupted")):
            with self.assertRaisesRegex(OSError, "interrupted"):
                self.async_manager.force_cleanup_task(inactive_key, reason="operator explicitly targeted legacy task")
        forced = self.async_manager.cleanup_completed_tasks()["cleaned"][inactive_key]
        self.assertEqual(forced["status"], "resumed", "The sweep should discover the adopted inactive task")
        self.assertEqual(forced["reason"], "operator explicitly targeted legacy task", "The explicit request reason should be retained")
        config = self.async_manager.get_coordination_config()
        index = ConditionalCache(self.async_manager.cache).get(task_index_key(config))
        self.assertTrue({active_key, inactive_key} <= index, "Both cleanup paths must adopt older tasks")

        marker_key = finished_key(config, active_key, active_identity.execution.id)
        marker = self.async_manager.cache.get(marker_key)
        self.async_manager.cache.set(marker_key, {**marker, "expires_at": timezone.now() - timedelta(seconds=1)}, timeout=None)
        self.async_manager.cleanup_completed_tasks()
        self.assertIsNone(self.async_manager.cache.get(identity_key(config, active_key)), "An adopted task must remain discoverable for retirement")

    def test_adoption_failure_preserves_ownership_and_membership(self):
        """An unindexed legacy task stays active if discovery cannot be recorded."""
        manager = self.async_manager
        reservations = Reservations(manager)
        task = "adoption-cache-failure"
        identity = self._retain_identity(task, f"{task}-execution")
        reservations.prepare(task, identity.execution.id)
        manager.add_active_task(task, {"app.Book": {123}})
        index = task_index_key(manager.get_coordination_config())
        reservations.store.change(index, lambda old: (set(old) - {task}, None))
        with patch("powercrud._coordinator.manager.register_task", side_effect=OSError("index unavailable")):
            summary = manager.cleanup_completed_tasks()
            with self.assertRaisesRegex(OSError, "index unavailable"):
                manager.force_cleanup_task(task, reason="adoption failure")

        self.assertIn(task, summary["failed"], "Discovery failure should be attributed to the candidate")
        self.assertIn(task, manager.get_active_tasks(), "Failed adoption must preserve active membership")
        self.assertEqual(reservations.owner("app.Book", 123), task, "Failed adoption must preserve the resource owner")

    def test_submission_and_retirement_faults_leave_other_candidates_running(self):
        """A sweep continues both reconciliation and retirement after individual cache failures."""
        manager = self.async_manager
        config = manager.get_coordination_config()
        reservations = Reservations(manager)
        read_fault = self._retain_identity("read-fault", "read-execution")
        reservations.prepare(read_fault.task_key, read_fault.execution.id)
        neighbour = self._retain_identity("healthy-cleanup", "healthy-cleanup-execution")
        broken = self._retain_identity("broken-retirement", "broken-retirement-execution")
        healthy = self._retain_identity("healthy-retirement", "healthy-retirement-execution")
        for identity in (neighbour, broken, healthy):
            finished_at = timezone.now() if identity == neighbour else timezone.now() - timedelta(days=2)
            publish_terminal(
                config, identity,
                Completion(identity.task_key, identity.execution, success=True, finality=True, finished_at=finished_at),
                for_cleanup=True,
            )
        # Use an ordered snapshot so a wrongly aborted retirement always hides the healthy candidate.
        reservations.store.change(task_index_key(config), lambda old: (
            [broken.task_key, healthy.task_key, read_fault.task_key, neighbour.task_key], None,
        ))
        cache_get, cache_delete = manager.cache.get, manager.cache.delete

        def get(key, *args, **kwargs):
            """Fail the execution-bound submission marker read for one task."""
            if key == submission_key(config, read_fault.task_key, read_fault.execution.id):
                raise OSError("submission marker unavailable")
            return cache_get(key, *args, **kwargs)

        def delete(key, *args, **kwargs):
            """Interrupt retirement while removing the broken task's artifacts."""
            if key == submission_key(config, broken.task_key, broken.execution.id):
                raise OSError("retirement unavailable")
            return cache_delete(key, *args, **kwargs)

        with patch.object(manager.cache, "get", side_effect=get), patch.object(manager.cache, "delete", side_effect=delete):
            summary = manager.cleanup_completed_tasks()

        self.assertIn("submission marker unavailable", summary["failed"][read_fault.task_key])
        self.assertIn("retirement unavailable", summary["failed"][broken.task_key])
        self.assertIn(neighbour.task_key, summary["cleaned"], "A healthy neighbour must still reconcile")
        self.assertEqual(manager.cache.get(retired_key(config, healthy.task_key))["phase"], "retired")
        self.assertEqual(manager.cache.get(retired_key(config, broken.task_key))["phase"], "retiring")
        manager.cleanup_completed_tasks()
        self.assertEqual(manager.cache.get(retired_key(config, broken.task_key))["phase"], "retired")

    def test_missing_result_and_retryable_failure_keep_resources_protected(self):
        """Neither a pruned q2 result nor a retryable failure proves execution finality."""
        tasks = []
        for suffix in ("missing", "retryable"):
            task_name = f"cleanup-{suffix}-result"
            execution_id = f"cleanup-{suffix}-result-execution"
            identity = TaskIdentity(
                task_name,
                self.async_manager.get_manager_spec(),
                self.async_manager.get_coordination_config().to_snapshot(),
                ExecutionRef("q2", execution_id, {"options": {"ack_failure": False}}),
            )
            self.async_manager.put_task_identity(identity)
            reservations = Reservations(self.async_manager)
            reservations.prepare(task_name, execution_id)
            self.async_manager.add_conflict_ids(task_name, {"coordinator_testapp.Book": {704 if suffix == "missing" else 705}})
            self.async_manager.add_active_task(task_name)
            reservations.claim(task_name, execution_id, retry=True, max_attempts=3)
            self.async_manager.cache.delete(f"{self.async_manager.progress_prefix}{task_name}")
            tasks.append((task_name, identity, reservations))

        retryable_completion = Completion(
            tasks[1][0],
            tasks[1][1].execution,
            success=False,
            result={"message": "attempt may retry"},
            finished_at=timezone.now(),
            q2_attempt_count=1,
        )
        with patch.object(self.async_manager._q2_adapter, "lookup", side_effect=[
            ResultLookup(kind="missing"),
            ResultLookup(kind="found", completion=retryable_completion),
        ]):
            summary = self.async_manager.cleanup_completed_tasks()

        self.assertIn(tasks[0][0], summary["uncertain"], "A pruned result must remain unresolved")
        self.assertIn(tasks[1][0], summary["uncertain"], "A retryable failure must remain unresolved")
        for index, (task_name, _identity, reservations) in enumerate(tasks):
            job = reservations.store.get(reservations._task_key(task_name))
            resource = reservations.resource_key("coordinator_testapp.Book", 704 + index)
            self.assertEqual(
                reservations.store.get(resource),
                (task_name, job["owner"], job["resources"][resource]),
                "Uncertain execution must retain its exact resource ownership",
            )

class TestTask3LaunchPattern(AsyncManagerTestMixin, TestCase):
    """Test the Task 3 launch pattern implementation."""

    def test_launch_async_task_success_without_conflicts(self):
        """Test successful launch without conflict detection."""

        def dummy_worker(message, task_key=None, **kwargs):
            return f"Processed: {message}"

        # Launch task without conflicts
        with patch("powercrud._coordinator.q2.async_task") as mock_async_task:
            mock_async_task.side_effect = q2_submission("django_q2_task_123")

            with patch.object(
                self.async_manager, "async_task_lifecycle"
            ) as mock_lifecycle:
                task_key = self.async_manager.launch(
                    dummy_worker, worker_kwargs={"message": "test message"}, user="test_user"
                )

            # Verify task_key is a UUID
            self.assertIsInstance(task_key, str)
            self.assertEqual(len(task_key), 36)  # UUID4 length

            # Verify async_task was called with correct parameters
            self.assertTrue(mock_async_task.called)
            call_args = mock_async_task.call_args

            # Check function and args
            self.assertEqual(call_args[0][0], dummy_worker)
            self.assertEqual(call_args[1]["message"], "test message")

            # Check hook and task_name
            self.assertEqual(
                call_args[1]["hook"], "powercrud._coordinator.q2.task_completion_hook"
            )
            self.assertEqual(call_args[1]["task_name"], task_key)

            # Check task_key passed to worker
            self.assertEqual(call_args[1]["task_key"], task_key)

            mock_lifecycle.assert_called()
            lifecycle_kwargs = mock_lifecycle.call_args.kwargs
            self.assertEqual(lifecycle_kwargs["event"], "create")
            self.assertEqual(lifecycle_kwargs["task_name"], task_key)
            self.assertEqual(
                lifecycle_kwargs["status"], self.async_manager.STATUSES.PENDING
            )
            self.assertEqual(lifecycle_kwargs["message"], "Preparing background task")

    def test_internal_launch_transports_snapshot_and_preserves_uuid_argument(self):
        """The core API carries reconstruction data without consuming worker args."""
        literal_uuid = str(uuid.uuid4())

        def dummy_worker(value, **kwargs):
            return value

        with patch("powercrud._coordinator.q2.async_task", side_effect=q2_submission("execution-id")) as enqueue:
            task_key = self.async_manager.launch(
                dummy_worker,
                literal_uuid,
                task_key="logical-key",
                execution_options={"sync": True},
            )
        self.assertEqual(task_key, "logical-key", "Core launch must return its logical key")
        self.assertEqual(enqueue.call_args.args[1], literal_uuid, "A UUID positional worker value must remain intact")
        kwargs = enqueue.call_args.kwargs
        self.assertEqual(kwargs["task_name"], "logical-key", "The logical key must be q2's task name")
        self.assertEqual(kwargs["task_key"], "logical-key", "The worker must receive the logical key")
        self.assertEqual(kwargs["manager_class"], f"{type(self.async_manager).__module__}.{type(self.async_manager).__qualname__}")
        self.assertEqual(kwargs["_coordinator_config"]["version"], 1, "The worker must receive a versioned snapshot")
        self.assertEqual(kwargs["hook"], "powercrud._coordinator.q2.task_completion_hook", "Core launch must use the internal hook")

    def test_launch_async_task_with_conflict_ids_success(self):
        """Test successful launch with conflict reservation."""

        def dummy_worker():
            return "success"

        conflict_ids = {"myapp.Book": {1, 2, 3}}

        with patch("powercrud._coordinator.q2.async_task") as mock_async_task:
            mock_async_task.side_effect = q2_submission("django_q2_task_456")

            task_key = self.async_manager.launch(
                dummy_worker,
                conflict_ids=conflict_ids,
                user="test_user",
                affected_objects=["Book:1", "Book:2", "Book:3"],
            )

            # Verify conflict locks were created
            reservations = Reservations(self.async_manager)
            for pk in range(1, 4):
                self.assertEqual(reservations.owner("myapp.Book", pk), task_key)
            self.assertEqual(len(reservations.resources(task_key)), 3)

            # Verify progress key was created
            progress_key = f"powercrud:async:progress:{task_key}"
            progress_value = self.async_manager.cache.get(progress_key)
            self.assertIsNotNone(progress_value)  # Should be empty string initially

            # Verify task is in active set
            active_tasks = self.async_manager.get_active_tasks()
            self.assertIn(task_key, active_tasks)

    def test_launch_blocks_on_conflict(self):
        """Test that launch fails BEFORE enqueuing if conflicts exist."""

        def dummy_worker():
            return "should not run"

        # Setup: Create existing conflict
        existing_task = "existing_task_123"
        self.async_manager.add_conflict_ids(existing_task, {"myapp.Book": {2, 3}})

        # Test: Try to launch with overlapping conflict
        conflict_ids = {"myapp.Book": {1, 2, 4}}  # 2 conflicts with existing

        deliver = Mock()

        def prepare_then_deliver(*args, **kwargs):
            """Represent the q2 boundary between preparation and delivery."""
            execution_id = q2_submission("conflict-execution")(*args, **kwargs)
            deliver()
            return execution_id

        with patch("powercrud._coordinator.q2.async_task", side_effect=prepare_then_deliver):
            with self.assertRaises(SubmissionRejected) as cm:
                self.async_manager.launch(
                    dummy_worker, conflict_ids=conflict_ids
                )

            # Verify exception message
            self.assertIn("conflicts detected", str(cm.exception))

            deliver.assert_not_called()

            # Verify no locks were created for the failed task
            lock_1 = self.async_manager.cache.get(
                "powercrud:conflict:model:myapp.Book:1"
            )
            lock_4 = self.async_manager.cache.get(
                "powercrud:conflict:model:myapp.Book:4"
            )
            self.assertIsNone(lock_1)
            self.assertIsNone(lock_4)

            # Verify existing lock is unchanged
            lock_2 = Reservations(self.async_manager).owner("myapp.Book", 2)
            self.assertEqual(lock_2, existing_task)

    def test_resolve_manager_from_path(self):
        path = f"{DummyCustomManager.__module__}.{DummyCustomManager.__name__}"
        instance = AsyncManager.resolve_manager(path)
        self.assertIsInstance(instance, DummyCustomManager)

    def test_resolve_manager_with_config(self):
        path = "coordinator_tests.managers.CoordinatorTrackingManager"
        instance = AsyncManager.resolve_manager(
            path,
            config={"record_model_path": "coordinator_testapp.AsyncTaskRecord"},
        )
        self.assertIsInstance(instance, ModelTrackingAsyncManager)

    def test_resolve_manager_fallback(self):
        from powercrud._coordinator.exceptions import AsyncConfigurationError

        with self.assertRaisesRegex(AsyncConfigurationError, "explicitly selected manager"):
            AsyncManager.resolve_manager("non.existent.Manager")

    def test_launch_distinguishes_rejection_from_uncertain_submission(self):
        """A preparation rejection and an opaque q2 error leave different evidence."""
        manager = self.async_manager
        conflicts = {"myapp.Book": {10}}
        lock_key = f"{manager.conflict_model_prefix}myapp.Book:10"

        with patch("powercrud._coordinator.q2.async_task", side_effect=q2_submission(None)):
            with self.assertRaisesRegex(SubmissionRejected, "did not prepare an execution identifier"):
                manager.launch("worker", task_key="rejected", conflict_ids=conflicts)
        self.assertIsNone(manager.cache.get(lock_key), "Rejection before preparation should acquire no lock")

        with patch("powercrud._coordinator.q2.async_task", side_effect=RuntimeError("Opaque q2 error")):
            with self.assertRaises(SubmissionUncertain) as raised:
                manager.launch("worker", task_key="unobserved", conflict_ids=conflicts)
        self.assertIsInstance(raised.exception.__cause__, RuntimeError, "Keep the original submission cause")
        self.assertIsNone(manager.cache.get(lock_key), "Unobserved preparation should acquire no lock")

    def test_uncertain_submission_preserves_reservations_and_prefers_worker_evidence(self):
        """A failed acknowledgement cannot clean up work the broker might deliver."""
        manager = self.async_manager
        task_key = "uncertain-submit"
        conflicts = {"myapp.Book": {10}}
        prepare = q2_submission("uncertain-execution")

        def deliver_with_lost_ack(*args, **kwargs):
            """Fire pre-enqueue then simulate an opaque broker exception."""
            prepare(*args, **kwargs)
            raise RuntimeError("Acknowledgement lost")

        with patch("powercrud._coordinator.q2.async_task", side_effect=deliver_with_lost_ack) as submit:
            with self.assertRaises(SubmissionUncertain):
                manager.launch("worker", task_key=task_key, conflict_ids=conflicts)
        submit.assert_called_once()
        self.assertTrue(manager.is_active_task(task_key), "Uncertain launches must remain tracked")
        self.assertEqual(manager.check_conflict(conflicts), {10}, "Uncertain submission must retain its lock")
        self.assertEqual(manager.get_task_observation(task_key)["reason"], "submission_uncertain")
        manager.update_progress(task_key, "Worker reached")
        self.assertEqual(manager.get_task_observation(task_key)["status"], "in_progress")

        with patch("powercrud._coordinator.q2.async_task", side_effect=prepare) as duplicate:
            with self.assertRaisesRegex(SubmissionRejected, "already has launch state"):
                manager.launch("worker", task_key=task_key, conflict_ids={"myapp.Book": {11}})
        duplicate.assert_not_called()
        self.assertEqual(manager.check_conflict({"myapp.Book": {10, 11}}), {10})
        self.assertEqual(manager.get_progress(task_key), "Worker reached")

    def test_duplicate_identity_is_rejected_even_without_live_state(self):
        """Retained identity prevents reuse after live cache entries disappear."""
        task_key = "retained-only"
        identity = self._retain_identity(task_key, "existing-execution")
        with patch("powercrud._coordinator.q2.async_task", side_effect=q2_submission("new-execution")):
            with self.assertRaisesRegex(SubmissionRejected, "already has a retained identity"):
                self.async_manager.launch("worker", task_key=task_key)
        self.assertEqual(self.async_manager.get_task_identity(task_key), identity)
        self.assertFalse(self.async_manager.is_active_task(task_key), "The rejected duplicate must leave no active entry")

    def test_sync_failure_remains_terminal_after_launch_raises(self):
        """The full launch API must preserve the q2 worker exception and cleanup."""
        manager = self.async_manager
        task_key = "sync-launch-failure"
        with self.assertRaisesRegex(RuntimeError, "sync launch business exception"):
            manager.launch(
                "coordinator_tests.workers.raise_task_exception",
                "sync launch business exception",
                task_key=task_key,
                execution_options={"sync": True},
                conflict_ids={"myapp.Book": {12}},
            )
        self.assertEqual(manager.get_task_observation(task_key)["status"], "failed")
        self.assertFalse(manager.is_active_task(task_key), "Terminal cleanup must survive launch return")
        self.assertEqual(manager.check_conflict({"myapp.Book": {12}}), set())

    def test_sync_success_keeps_completion_cleanup(self):
        """Run q2's inline worker and monitor before the launch API returns."""
        manager = self.async_manager
        task_key = "sync-launch-success"
        returned = manager.launch(
            "coordinator_tests.workers.signal_context_worker",
            "completed",
            task_key=task_key,
            execution_options={"sync": True, "save": False},
        )
        self.assertEqual(returned, task_key, "The public API must still return its logical key")
        observation = manager.get_task_observation(task_key)
        self.assertEqual(observation["status"], "success", "Launch return must preserve the inline outcome")
        self.assertFalse(manager.is_active_task(task_key), "Launch return must preserve monitor cleanup")
        self.assertIsNone(manager.get_progress(task_key), "Launch return must not restore pending progress")

    def test_task_key_consistency(self):
        """Test task_key flows consistently through all phases."""

        def dummy_worker(data, task_key=None, **kwargs):
            return f"Received task_key: {task_key}"

        with patch("powercrud._coordinator.q2.async_task") as mock_async_task:
            mock_async_task.side_effect = q2_submission("django_q2_task_789")

            returned_task_key = self.async_manager.launch(
                dummy_worker, worker_kwargs={"data": "test"}
            )

            # Verify the same task_key was used for task_name
            call_args = mock_async_task.call_args
            task_name_arg = call_args[1]["task_name"]
            task_key_kwarg = call_args[1]["task_key"]

            self.assertEqual(returned_task_key, task_name_arg)
            self.assertEqual(returned_task_key, task_key_kwarg)

            # Verify progress key uses same task_key
            progress_key = f"powercrud:async:progress:{returned_task_key}"
            self.assertIsNotNone(self.async_manager.cache.get(progress_key))

class TestTask3CompletionHooks(AsyncManagerTestMixin, TestCase):
    """Test the completion hook system."""

    def test_completion_hook_wired_correctly(self):
        """Test that completion hook string is properly wired."""

        def dummy_worker():
            return "test"

        with patch("powercrud._coordinator.q2.async_task") as mock_async_task:
            mock_async_task.side_effect = q2_submission("task_id_hook_test")

            self.async_manager.launch(dummy_worker)

            # Verify hook parameter was passed correctly
            call_args = mock_async_task.call_args
            hook_arg = call_args[1]["hook"]

            self.assertEqual(hook_arg, "powercrud._coordinator.q2.task_completion_hook")

    def test_core_completion_customizable(self):
        """Downstream core managers can override normalized completion behavior."""

        class CustomAsyncManager(AsyncManager):
            def __init__(self):
                super().__init__()
                self.completion_called = False
                self.completion_task_key = None

            def complete(self, completion):
                """Record the logical key supplied by normalized completion."""
                self.completion_called = True
                self.completion_task_key = completion.task_key

        custom_manager = CustomAsyncManager()
        custom_manager.complete(Completion(task_key="test_task_key_123", success=True))

        # Verify custom method was called
        self.assertTrue(custom_manager.completion_called)
        self.assertEqual(custom_manager.completion_task_key, "test_task_key_123")

    def test_lifecycle_events_fired(self):
        """Test that 'create' event is fired with correct metadata."""
        manager = LifecycleTrackingManager()

        with patch("powercrud._coordinator.q2.async_task") as mock_async_task:
            mock_async_task.side_effect = q2_submission("lifecycle_test_task")

            task_key = manager.launch(
                lambda: "test", user="test_user", affected_objects=["obj1", "obj2"]
            )

            # Verify 'create' event was fired
            self.assertEqual(len(manager.lifecycle_events), 1)

            event = manager.lifecycle_events[0]
            self.assertEqual(event["event"], "create")
            self.assertEqual(event["task_id"], task_key)
            self.assertEqual(event["kwargs"]["user"], "test_user")
            self.assertEqual(event["kwargs"]["affected_objects"], ["obj1", "obj2"])
            self.assertEqual(
                event["kwargs"]["django_q2_task_id"], "lifecycle_test_task"
            )

    def test_core_completion_emits_events(self):
        """Normalized successful completion preserves lifecycle payloads."""
        class TrackingManager(AsyncManager):
            def __init__(self):
                super().__init__()
                self.events = []

            def async_task_lifecycle(self, event, task_name, **kwargs):
                self.events.append((event, task_name, kwargs))

        manager = self.async_manager
        manager.events = []
        manager.async_task_lifecycle = lambda event, task_name, **kwargs: manager.events.append((event, task_name, kwargs))
        identity = self._retain_identity("task-123", "completion-success-id")
        with patch.object(manager, "remove_active_task", return_value=True):
            manager.complete(Completion(task_key="task-123", execution=identity.execution, success=True, result="ok", finality=True, finality_reason="q2_successful_return"))

        event_names = [call[0] for call in manager.events]
        self.assertIn("complete", event_names)
        self.assertIn("cleanup", event_names)
        complete_kwargs = next(
            kwargs for event, _, kwargs in manager.events if event == "complete"
        )
        self.assertEqual(complete_kwargs["status"], manager.STATUSES.SUCCESS)
        self.assertEqual(complete_kwargs["message"], "ok")

    def test_core_completion_failure_event(self):
        """Normalized failed completion preserves failure message and status."""
        class TrackingManager(AsyncManager):
            def __init__(self):
                super().__init__()
                self.events = []

            def async_task_lifecycle(self, event, task_name, **kwargs):
                self.events.append((event, task_name, kwargs))

        manager = self.async_manager
        manager.events = []
        manager.async_task_lifecycle = lambda event, task_name, **kwargs: manager.events.append((event, task_name, kwargs))
        identity = self._retain_identity("task-456", "completion-failure-id")
        with patch.object(manager, "remove_active_task", return_value=True):
            manager.complete(Completion(task_key="task-456", execution=identity.execution, success=False, result="boom", finality=True, finality_reason="failure_acknowledgement_policy"))

        event_names = [call[0] for call in manager.events]
        self.assertIn("fail", event_names)
        fail_kwargs = next(
            kwargs for event, _, kwargs in manager.events if event == "fail"
        )
        self.assertEqual(fail_kwargs["status"], manager.STATUSES.FAILED)
        self.assertIn("boom", fail_kwargs["message"])

class TestTask3ProgressIntegration(AsyncManagerTestMixin, TestCase):
    """Test progress API integration (prep for Task 4)."""

    def test_progress_key_lifecycle(self):
        """Test progress key creation, update, retrieval, cleanup."""
        task_key = "progress_test_123"

        # Test creation
        progress_key = self.async_manager.create_progress_key(task_key)
        expected_key = f"powercrud:async:progress:{task_key}"
        self.assertEqual(progress_key, expected_key)

        # Verify initial empty value
        initial_value = self.async_manager.get_progress(task_key)
        self.assertEqual(initial_value, self.async_manager.STATUSES.PENDING)

        # Test update
        self.async_manager.update_progress(task_key, "50% complete")
        updated_value = self.async_manager.get_progress(task_key)
        self.assertEqual(updated_value, "50% complete")

        # Test another update
        self.async_manager.update_progress(task_key, "100% complete")
        final_value = self.async_manager.get_progress(task_key)
        self.assertEqual(final_value, "100% complete")

        # Test cleanup
        self.async_manager.remove_progress_key(task_key)
        cleaned_value = self.async_manager.get_progress(task_key)
        self.assertIsNone(cleaned_value)

    def test_update_progress_emits_lifecycle(self):
        task_key = "lifecycle_progress"
        self.async_manager.create_progress_key(task_key)

        with patch.object(self.async_manager, "async_task_lifecycle") as mock_lifecycle:
            self.async_manager.update_progress(task_key, "50% complete")

        mock_lifecycle.assert_called()
        kwargs = mock_lifecycle.call_args.kwargs
        self.assertEqual(kwargs["event"], "progress")
        self.assertEqual(kwargs["task_name"], task_key)
        self.assertEqual(kwargs["status"], self.async_manager.STATUSES.IN_PROGRESS)
        self.assertEqual(kwargs["message"], "50% complete")

    def test_worker_receives_task_key(self):
        """Test that worker functions receive task_key in kwargs."""
        received_kwargs = {}

        def capturing_worker(**kwargs):
            received_kwargs.update(kwargs)
            return "captured"

        with patch("powercrud._coordinator.q2.async_task") as mock_async_task:
            mock_async_task.side_effect = q2_submission("worker_kwargs_test")

            task_key = self.async_manager.launch(
                capturing_worker, worker_kwargs={"test_param": "test_value"}
            )

            # Check that task_key was added to kwargs passed to async_task
            call_args = mock_async_task.call_args
            passed_kwargs = call_args[1]

            self.assertEqual(passed_kwargs["task_key"], task_key)
            self.assertEqual(passed_kwargs["test_param"], "test_value")

class TestTask3StatusMethods(AsyncManagerTestMixin, TestCase):
    """Test both blocking and non-blocking status methods."""

    def test_status_methods_behavior(self):
        """Test both blocking and non-blocking status methods."""
        task_id = "status_test_task"
        execution_id = "status-test-execution"
        self._retain_identity(task_id, execution_id)

        # Mock successful task
        mock_success_task = type("MockTask", (), {"success": True, "id": execution_id, "name": task_id})()

        # Mock running task
        mock_running_task = type("MockTask", (), {"success": None, "id": execution_id, "name": task_id})()

        # Test blocking method with successful task
        with patch("powercrud._coordinator.q2.fetch") as mock_fetch:
            mock_fetch.return_value = mock_success_task

            status = self.async_manager.get_task_status(task_id)
            self.assertEqual(status, "success")

            # Verify lookup uses the retained q2 execution ID, not the logical key.
            mock_fetch.assert_called_with(execution_id, wait=300, cached=False)

        # Test non-blocking method with running task
        self._retain_identity("other-running-task", "other-running-execution")
        mock_running_task.id = "other-running-execution"
        mock_running_task.name = "other-running-task"
        with patch("powercrud._coordinator.q2.fetch") as mock_fetch:
            mock_fetch.return_value = mock_running_task

            status = self.async_manager.get_task_status_nowait("other-running-task")
            self.assertEqual(status, "in_progress")

            # Verify it was called with wait=0 (non-blocking)
            mock_fetch.assert_called_with("other-running-execution", wait=0, cached=False)

        # Test no task found
        with patch("powercrud._coordinator.q2.fetch") as mock_fetch:
            mock_fetch.return_value = None

            status_blocking = self.async_manager.get_task_status(task_id)
            status_nowait = self.async_manager.get_task_status_nowait(task_id)

            self.assertEqual(status_blocking, "success")
            self.assertEqual(status_nowait, "success")

    def test_terminal_observation_outranks_late_progress_events(self):
        """Late pending/progress writes cannot hide a retained terminal outcome."""
        task_key = "monotonic-terminal-task"
        identity = self._retain_identity(task_key, "monotonic-terminal-execution")
        self.async_manager.complete(Completion(
            task_key=task_key,
            execution=identity.execution,
            success=True,
            result={"done": True},
            finality=True,
            finality_reason="q2_successful_return",
        ))
        self.async_manager.create_progress_key(task_key)
        self.async_manager.update_progress(task_key, "late progress")
        observation = self.async_manager.get_task_observation(task_key)
        self.assertEqual(observation["status"], "success", "Terminal status must be monotonic despite late lifecycle events")
        self.assertTrue(observation["terminal"], "Retained terminal evidence must remain observable after progress writes")

class TestTask3EndToEndIntegration(AsyncManagerTestMixin, TestCase):
    """Test the inline launch path while preserving its mocked execution assertions."""

    def test_e2e_launch_execute_cleanup_cycle(self):
        """Test launch registration and progress capture with mocked inline execution."""
        # Execute worker synchronously by patching async_task call
        progress_messages = []

        with patch("powercrud._coordinator.q2.async_task", side_effect=q2_submission("mock_django_q_task_id", execute=True)):
            task_key = self.async_manager.launch(
                simple_test_worker,
                worker_kwargs={"message": "E2E Test Message"},
                user="e2e_test_user",
            )
        progress_messages.append(self.async_manager.get_progress(task_key))

        # Verify task_key was returned
        self.assertIsInstance(task_key, str)
        self.assertEqual(len(task_key), 36)  # UUID length

        # Verify task is in active set
        active_tasks = self.async_manager.get_active_tasks()
        self.assertIn(task_key, active_tasks)

        # The synchronous worker run should have produced progress updates
        self.assertTrue(
            progress_messages, "Worker should update progress synchronously"
        )
        final_progress = progress_messages[-1]
        self.assertEqual(
            final_progress,
            "Processing completed",
            "Late launch registration must preserve synchronous worker progress.",
        )

class TestProgressPolling(AsyncManagerTestMixin, TestCase):
    """Test progress polling classmethods (as_view and get_url)."""

    def setUp(self):
        super().setUp()
        from django.test import RequestFactory

        self.factory = RequestFactory()
        self.task_name = str(uuid.uuid4())
        self.progress_data = '{"percent": 50, "message": "Processing books"}'

    def test_as_view_missing_task_name(self):
        """Test as_view returns 400 when task_name is missing."""
        view = AsyncManager.as_view(manager_factory=coordinator_manager_factory)
        request = self.factory.get("/progress/")
        response = view(request)

        self.assertEqual(response.status_code, 400)
        # JsonResponse doesn't have .json() method, need to parse content
        import json

        response_data = json.loads(response.content.decode("utf-8"))
        self.assertEqual(response_data, {"error": "task_name required"})

    def test_as_view_with_progress_data(self):
        """Test as_view returns progress when available."""
        # Setup progress data
        manager = AsyncManager()
        self._retain_identity(self.task_name, "progress-view-execution")
        manager.update_progress(self.task_name, self.progress_data)

        view = AsyncManager.as_view(manager_factory=coordinator_manager_factory)
        request = self.factory.get(f"/progress/?task_name={self.task_name}")
        response = view(request)

        self.assertEqual(response.status_code, 200)
        import json

        data = json.loads(response.content.decode("utf-8"))
        self.assertEqual(data["status"], "in_progress")
        self.assertEqual(data["progress"], self.progress_data)
        self.assertEqual(data["poll_interval"], 1000)

    def test_as_view_no_progress_fallback_status(self):
        """Retained terminal evidence completes cache-only polling."""
        identity = self._retain_identity(self.task_name, "finished-view-execution")
        self.async_manager.mark_task_finished(identity, finished_at=timezone.now())
        with patch.object(AsyncManager, "get_task_status_nowait", side_effect=AssertionError("cache-only polling must not query q2")):
            view = AsyncManager.as_view(manager_factory=coordinator_manager_factory)
            request = self.factory.get(f"/progress/?task_name={self.task_name}")
            response = view(request)

        self.assertEqual(response.status_code, 200)
        import json

        data = json.loads(response.content.decode("utf-8"))
        self.assertEqual(data["status"], "unknown")
        self.assertEqual(data["reason"], "retention_only_outcome_unavailable")
        self.assertFalse(data["terminal"])

    def test_as_view_unknown_status(self):
        """Missing identity remains unknown and cache-only polling does not query q2."""
        with patch.object(AsyncManager, "get_task_status_nowait", side_effect=AssertionError("cache-only polling must not query q2")):
            view = AsyncManager.as_view(manager_factory=coordinator_manager_factory)
            request = self.factory.get(f"/progress/?task_name={self.task_name}")
            response = view(request)

        self.assertEqual(response.status_code, 200)
        import json

        data = json.loads(response.content.decode("utf-8"))
        self.assertEqual(data["status"], "unknown")
        self.assertIsNone(data["progress"])
        self.assertIn("poll_interval", data)



    def test_as_view_error_handling(self):
        """Test as_view handles internal errors gracefully."""
        # Mock the get_progress method on the AsyncManager class
        with patch.object(
            AsyncManager, "get_progress", side_effect=Exception("Test error")
        ):
            view = AsyncManager.as_view(manager_factory=coordinator_manager_factory)
            request = self.factory.get(f"/progress/?task_name={self.task_name}")
            response = view(request)

        self.assertEqual(response.status_code, 200)
        import json

        response_data = json.loads(response.content.decode("utf-8"))
        self.assertEqual(response_data["status"], "unknown")

    def test_progress_polling_with_manual_data(self):
        """Test end-to-end polling flow with real progress update."""

        # Launch a mock task to get task_id
        def dummy_worker(task_key, **kwargs):
            manager = AsyncManager()
            manager.update_progress(task_key, self.progress_data)
            return "done"

        with patch("powercrud._coordinator.q2.async_task") as mock_async:
            mock_async.side_effect = q2_submission("mock_task_id", execute=True)
            task_id = self.async_manager.launch(dummy_worker)

        # Since we're mocking async_task, the dummy_worker doesn't actually run
        # So we need to manually set the progress data for this test
        self.async_manager.update_progress(task_id, self.progress_data)

        # Now test the view with this task_id
        view = AsyncManager.as_view(manager_factory=coordinator_manager_factory)
        request = self.factory.get(f"/progress/?task_name={task_id}")
        response = view(request)

        self.assertEqual(response.status_code, 286)
        import json

        data = json.loads(response.content.decode("utf-8"))
        self.assertEqual(data["status"], "success")
        self.assertTrue(data["terminal"])

    def test_as_view_post_method(self):
        """Test as_view works with POST requests (for hx-vals)."""
        manager = AsyncManager()
        manager.update_progress(self.task_name, self.progress_data)
        view = AsyncManager.as_view(manager_factory=coordinator_manager_factory)
        request = self.factory.post("/progress/", {"task_name": self.task_name})
        response = view(request)

        self.assertEqual(response.status_code, 200)  # Should work with POST data
        import json

        response_data = json.loads(response.content.decode("utf-8"))
        self.assertEqual(response_data["task_name"], self.task_name)

    def test_poll_interval_adaptive(self):
        """Test adaptive poll_interval based on status."""
        # Test in_progress (1000ms)
        manager = AsyncManager()
        identity = self._retain_identity(self.task_name, "adaptive-poll-execution")
        manager.update_progress(self.task_name, self.progress_data)
        view = AsyncManager.as_view(manager_factory=coordinator_manager_factory)
        request = self.factory.get(f"/progress/?task_name={self.task_name}")
        response = view(request)
        import json

        response_data = json.loads(response.content.decode("utf-8"))
        self.assertIn("poll_interval", response_data)

        # Test pending state (should continue polling)
        manager.remove_progress_key(self.task_name)
        manager.create_progress_key(self.task_name)
        request = self.factory.get(f"/progress/?task_name={self.task_name}")
        response = view(request)
        response_data = json.loads(response.content.decode("utf-8"))
        self.assertEqual(response_data["status"], "pending")
        self.assertIn("poll_interval", response_data)
        self.assertEqual(response_data["poll_interval"], 1000)

        # Test success (terminal state)
        manager.remove_progress_key(self.task_name)
        self.async_manager.mark_task_finished(identity, finished_at=timezone.now())
        with patch.object(AsyncManager, "get_task_status_nowait", side_effect=AssertionError("cache-only polling must not query q2")):
            response = view(request)
            response_data = json.loads(response.content.decode("utf-8"))
            self.assertEqual(response_data["status"], "unknown")
            self.assertFalse(response_data["terminal"])
            self.assertEqual(response.status_code, 200)

        # Test unknown after identity loss - q2 is not queried to fill the gap.
        from powercrud._coordinator.state import identity_key

        self.async_manager.cache.delete(
            identity_key(self.async_manager.get_coordination_config(), self.task_name)
        )
        with patch.object(AsyncManager, "get_task_status_nowait", side_effect=AssertionError("cache-only polling must not query q2")):
            response = view(request)
            response_data = json.loads(response.content.decode("utf-8"))
            self.assertEqual(response_data["status"], "unknown")
            self.assertIn("poll_interval", response_data)

class TestAsyncHookHelpers(TestCase):
    def test_extract_manager_class_from_dict_kwargs(self):
        task = SimpleNamespace(
            name="dummy",
            kwargs={"manager_class": "coordinator_tests.managers.CoordinatorAsyncManager"},
        )
        path, _config = Q2Adapter().extract_manager_metadata(task)
        self.assertEqual(path, "coordinator_tests.managers.CoordinatorAsyncManager")

    def test_extract_manager_class_from_serialized_kwargs(self):
        json_payload = '{"manager_class": "coordinator_tests.managers.CoordinatorAsyncManager"}'
        task = SimpleNamespace(name="dummy", kwargs=json_payload)
        path, _config = Q2Adapter().extract_manager_metadata(task)
        self.assertEqual(path, "coordinator_tests.managers.CoordinatorAsyncManager")

    def test_extract_manager_class_returns_none_for_unparseable_payload(self):
        task = SimpleNamespace(name="dummy", kwargs="not valid json")
        path, _config = Q2Adapter().extract_manager_metadata(task)
        self.assertIsNone(path)

class TestModelTrackingAsyncManager(AsyncManagerTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        AsyncTaskRecord.objects.all().delete()
        self.manager = ModelTrackingAsyncManager(
            config=AsyncDashboardConfig(record_model_path="coordinator_testapp.AsyncTaskRecord"),
        )

    def test_normal_and_force_cleanup_preserve_terminal_dashboard_history(self):
        """Both cleanup entry paths retain the terminal dashboard status and result."""
        from powercrud._coordinator.state import publish_terminal

        def prepare(task_name):
            """Create dashboard and reservation state bound to the tracking manager."""
            identity = TaskIdentity(
                task_name,
                self.manager.get_manager_spec(),
                self.manager.get_coordination_config().to_snapshot(),
                ExecutionRef("q2", f"{task_name}-execution", {}),
            )
            self.manager.put_task_identity(identity)
            Reservations(self.manager).prepare(task_name, identity.execution.id)
            self.manager.add_active_task(task_name)
            self.manager.async_task_lifecycle(event="create", task_name=task_name)
            completion = Completion(
                task_name,
                identity.execution,
                success=True,
                result={"saved": task_name},
                finality=True,
                finality_reason="q2_successful_return",
            )
            publish_terminal(self.manager.get_coordination_config(), identity, completion)
            self.manager.async_task_lifecycle(
                event="complete",
                task_name=task_name,
                status=AsyncTaskRecord.STATUS.SUCCESS,
                result=completion.result,
            )
            return identity, completion

        normal_key = "dash-normal-cleanup-history"
        normal_identity, normal_completion = prepare(normal_key)
        Reservations(self.manager).accept_terminal(normal_key, normal_identity.execution.id, normal_completion)
        normal_summary = self.manager.cleanup_completed_tasks()
        self.assertIn(normal_key, normal_summary["cleaned"], "Normal reconciliation should clean the terminal task")

        force_key = "dash-force-cleanup-history"
        force_identity, force_completion = prepare(force_key)
        Reservations(self.manager).accept_terminal(force_key, force_identity.execution.id, force_completion)
        force_result = self.manager.force_cleanup_task(force_key, reason="operator reviewed completed task")
        self.assertIn(force_result["status"], {"cleaned", "resumed"}, "Force cleanup should finish its reservation cleanup")

        for task_name in (normal_key, force_key):
            record = AsyncTaskRecord.objects.get(task_name=task_name)
            self.assertTrue(record.cleaned_up, "Cleanup should mark the dashboard row as cleaned")
            self.assertEqual(record.status, AsyncTaskRecord.STATUS.SUCCESS, "Cleanup must preserve the terminal dashboard status")
            stored = record.result_payload
            if isinstance(stored, str):
                stored = json.loads(stored)
            self.assertEqual(stored["value"], {"saved": task_name}, "Cleanup must preserve the terminal dashboard result")

    def test_pending_cleanup_recovers_expired_terminal_history(self):
        """Both public cleanup paths can finish a journal after result visibility ends."""
        manager = self.manager
        config = manager.get_coordination_config()
        reservations = Reservations(manager)
        for force in (True, False):
            with self.subTest(force=force):
                task = f"expired-dashboard-{force}"
                identity = TaskIdentity(
                    task, manager.get_manager_spec(), config.to_snapshot(),
                    ExecutionRef("q2", f"{task}-execution", {"lease_managed": True}),
                )
                manager.put_task_identity(identity)
                reservations.prepare(task, identity.execution.id)
                manager.add_active_task(task)
                manager.async_task_lifecycle(event="create", task_name=task)
                completion = Completion(
                    task, identity.execution, success=True, result={"saved": task},
                    finished_at=timezone.now() if force else timezone.now() - timedelta(days=2),
                    finality=True,
                )
                reservations.accept_terminal(task, identity.execution.id, completion)
                marker_key = finished_key(config, task, identity.execution.id)
                if force:
                    with patch.object(type(manager), "async_task_lifecycle", side_effect=OSError("dashboard offline")):
                        with self.assertRaisesRegex(OSError, "dashboard offline"):
                            manager.force_cleanup_task(task, reason="first operator reason")
                    marker = manager.cache.get(marker_key)
                    expiry = timezone.now() - timedelta(seconds=1)
                    manager.cache.set(marker_key, {**marker, "expires_at": expiry}, timeout=None)
                    self.assertFalse(manager.get_task_observation(task)["terminal"], "The published result should expire")
                    result = manager.force_cleanup_task(task, reason="retry reason")
                    repeated = manager.force_cleanup_task(task, reason="another retry")
                    self.assertEqual(repeated["status"], "already_cleaned", "Completion must follow a successful retry")
                    self.assertEqual(manager.cache.get(marker_key)["expires_at"], expiry, "Recovery must preserve expiry")
                    manager.cleanup_completed_tasks()
                else:
                    with patch("powercrud._coordinator.manager.publish_terminal", side_effect=OSError("result cache offline")):
                        with self.assertRaisesRegex(OSError, "result cache offline"):
                            manager.force_cleanup_task(task, reason="first operator reason")
                    self.assertIsNone(manager.cache.get(marker_key), "The unpublished result must exist only in the journal")
                    result = manager.cleanup_completed_tasks()["cleaned"][task]

                self.assertEqual(result["status"], "resumed", "The pending journal should finish after expiry")
                self.assertEqual(result["reason"], "first operator reason", "Recovery must preserve the original reason")
                self.assertFalse(result["execution_unknown"], "Expired public visibility does not erase cleanup evidence")
                row = AsyncTaskRecord.objects.get(task_name=task)
                self.assertTrue(row.cleaned_up, "The dashboard must reflect completed cleanup")
                self.assertEqual(row.status, AsyncTaskRecord.STATUS.SUCCESS, "Recovery must preserve the admitted outcome")
                payload = json.loads(row.result_payload) if isinstance(row.result_payload, str) else row.result_payload
                self.assertEqual(payload["value"], {"saved": task}, "Recovery must preserve the admitted result")
                self.assertEqual(manager.cache.get(retired_key(config, task))["phase"], "retired", "The finished journal should retire")
                self.assertFalse(manager.get_task_observation(task)["terminal"], "Retirement must not restore public visibility")

    def test_create_event_initialises_dashboard_record(self):
        self.manager.async_task_lifecycle(
            event="create",
            task_name="dash-create",
            user=SimpleNamespace(username="sarah"),
            affected_objects=["Book:1"],
            task_kwargs={"example": True},
            task_args=["arg1"],
            message="Task queued",
            status=AsyncTaskRecord.STATUS.PENDING,
        )

        record = AsyncTaskRecord.objects.get(task_name="dash-create")
        self.assertEqual(record.status, AsyncTaskRecord.STATUS.PENDING)
        self.assertEqual(record.user_label, "sarah")
        self.assertIn("Book:1", record.affected_objects)
        stored_kwargs = record.task_kwargs
        if isinstance(stored_kwargs, str):
            stored_kwargs = json.loads(stored_kwargs)
        self.assertEqual(stored_kwargs, {"example": True})
        self.assertEqual(record.task_args, ["arg1"])

    def test_progress_event_updates_progress_without_overwriting_message(self):
        self.manager.async_task_lifecycle(
            event="create",
            task_name="dash-progress",
            message="Queued",
            status=AsyncTaskRecord.STATUS.PENDING,
        )
        self.manager.async_task_lifecycle(
            event="progress",
            task_name="dash-progress",
            message="Working",  # should not clobber existing message
            progress_payload="50%",
        )

        record = AsyncTaskRecord.objects.get(task_name="dash-progress")
        self.assertEqual(record.status, AsyncTaskRecord.STATUS.IN_PROGRESS)
        self.assertEqual(record.progress_payload, "50%")
        self.assertEqual(record.message, "Queued")

    def test_completion_event_sets_result_and_timestamp(self):
        self.manager.async_task_lifecycle(event="create", task_name="dash-complete")
        ts = timezone.now()
        self.manager.async_task_lifecycle(
            event="complete",
            task_name="dash-complete",
            result={"count": 3},
            timestamp=ts,
        )

        record = AsyncTaskRecord.objects.get(task_name="dash-complete")
        self.assertEqual(record.status, AsyncTaskRecord.STATUS.SUCCESS)
        stored_result = record.result_payload
        if isinstance(stored_result, str):
            stored_result = json.loads(stored_result)
        self.assertEqual(stored_result, {"count": 3})
        self.assertEqual(record.completed_at, ts)

    def test_fail_event_marks_failure_and_preserves_timestamp(self):
        self.manager.async_task_lifecycle(event="create", task_name="dash-fail")
        ts = timezone.now()
        self.manager.async_task_lifecycle(
            event="fail",
            task_name="dash-fail",
            result="boom",
            message="Exploded",
            timestamp=ts,
        )

        record = AsyncTaskRecord.objects.get(task_name="dash-fail")
        self.assertEqual(record.status, AsyncTaskRecord.STATUS.FAILED)
        self.assertEqual(record.result_payload, "boom")
        self.assertEqual(record.failed_at, ts)
        self.assertEqual(record.message, "Exploded")

    def test_cleanup_event_marks_flag_without_status_regression(self):
        self.manager.async_task_lifecycle(event="create", task_name="dash-cleanup")
        self.manager.async_task_lifecycle(event="complete", task_name="dash-cleanup")
        self.manager.async_task_lifecycle(event="cleanup", task_name="dash-cleanup")

        record = AsyncTaskRecord.objects.get(task_name="dash-cleanup")
        self.assertTrue(record.cleaned_up)
        self.assertEqual(record.status, AsyncTaskRecord.STATUS.SUCCESS)

    def test_custom_formatters_are_applied(self):
        def format_user(user):
            return getattr(user, "email", "")

        def format_affected(objs):
            return "|".join(str(x) for x in objs) if objs else ""

        manager = ModelTrackingAsyncManager(
            config=AsyncDashboardConfig(
                record_model_path="coordinator_testapp.AsyncTaskRecord",
                format_user=format_user,
                format_affected=format_affected,
                format_payload=lambda payload: {"wrapped": payload},
            )
        )
        payload = {"key": "value"}
        manager.async_task_lifecycle(
            event="create",
            task_name="dash-format",
            user=SimpleNamespace(email="user@example.com"),
            affected_objects=["A", "B"],
            task_kwargs=payload,
        )

        record = AsyncTaskRecord.objects.get(task_name="dash-format")
        self.assertEqual(record.user_label, "user@example.com")
        self.assertEqual(record.affected_objects, "A|B")
        self.assertEqual(record.task_kwargs, {"wrapped": payload})
