"""Versioned create-only task identity and retention marker contracts."""

from datetime import datetime, timedelta, timezone

from django.core.cache import caches
from django.test import SimpleTestCase

from powercrud._coordinator.config import CoordinatorConfig
from powercrud._coordinator.state import (
    finished_key,
    get_identity,
    identity_key,
    mark_finished,
    get_terminal_record,
    publish_terminal,
    put_identity,
    reclaim_expired_terminal,
    retired_key,
)
from powercrud._coordinator.types import BusinessOutcome, Completion, ExecutionRef, ManagerSpec, TaskIdentity

from coordinator_tests.managers import COORDINATOR_CONFIG


class TestTaskIdentityState(SimpleTestCase):
    """Exercise identity reads and create-only writes in the selected cache."""

    def setUp(self):
        """Clear the namespaced test identity before each state contract."""
        self.cache = caches[COORDINATOR_CONFIG.cache_name]
        self.config = CoordinatorConfig(
            **{
                **COORDINATOR_CONFIG.__dict__,
                "key_namespace": "identity-state-tests",
            }
        )
        self.task_key = "logical-task"
        self.cache.delete(identity_key(self.config, self.task_key))
        self.cache.delete(finished_key(self.config, self.task_key, "execution-1"))
        self.cache.delete(f"{self.config.key_namespace}:async:task:{self.task_key}:unresolved:execution-1")
        self.cache.delete(retired_key(self.config, self.task_key))
        self.cache.delete(f"{self.config.key_namespace}:async:task-index:v1")
        self.identity = TaskIdentity(
            self.task_key,
            ManagerSpec("coordinator_tests.managers.CoordinatorAsyncManager", {"app": (1, 2)}, "legacy"),
            self.config.to_snapshot(),
            ExecutionRef("q2", "execution-1", {"cached": False, "result_cache": "default"}),
        )

    def test_identity_round_trip_is_versioned_and_create_only(self):
        """An identical retry is idempotent and a competing route is rejected."""
        stored = put_identity(self.config, self.identity)
        self.assertEqual(stored, self.identity, "A newly retained identity must round-trip unchanged")
        self.assertEqual(get_identity(self.config, self.task_key), self.identity, "Identity reads must use the selected location")
        self.assertEqual(self.cache.get(identity_key(self.config, self.task_key))["version"], 1, "Stored identities must use mapping version 1")
        self.assertEqual(put_identity(self.config, self.identity), self.identity, "An identical internal write must be idempotent")
        conflict = TaskIdentity(
            self.task_key,
            self.identity.manager,
            self.identity.coordination,
            ExecutionRef("q2", "execution-2", {}),
        )
        with self.assertRaisesRegex(RuntimeError, "conflicting task identity"):
            put_identity(self.config, conflict)

    def test_missing_identity_in_other_namespace_stays_unknown(self):
        """Stored metadata cannot redirect a lookup to another namespace."""
        put_identity(self.config, self.identity)
        other = CoordinatorConfig(
            **{
                **self.config.__dict__,
                "key_namespace": "another-namespace",
            }
        )
        self.assertIsNone(get_identity(other, self.task_key), "A different selected namespace must not discover this identity")

    def test_identity_in_another_configured_cache_alias_stays_unknown(self):
        """A task key cannot leak across coordination cache locations."""
        put_identity(self.config, self.identity)
        other = CoordinatorConfig(
            **{
                **self.config.__dict__,
                "cache_name": "default",
            }
        )
        self.assertIsNone(get_identity(other, self.task_key), "A different selected cache alias must not discover this identity")

    def test_identity_cannot_be_written_into_another_cache_or_namespace(self):
        """The identity snapshot cannot redirect a write from its selected location."""
        other = CoordinatorConfig(
            **{
                **self.config.__dict__,
                "cache_name": "default",
                "key_namespace": "redirected-namespace",
            }
        )
        redirected = TaskIdentity(
            self.task_key,
            self.identity.manager,
            other.to_snapshot(),
            self.identity.execution,
        )
        with self.assertRaisesRegex(ValueError, "cannot redirect"):
            put_identity(self.config, redirected)
        self.assertIsNone(self.cache.get(identity_key(self.config, self.task_key)))

    def test_silently_failed_create_is_rejected(self):
        """A cache add that claims failure without a stored record blocks delivery."""
        from unittest.mock import patch

        with patch.object(self.cache, "add", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "could not be retained"):
                put_identity(self.config, self.identity)

    def test_discovery_is_registered_before_identity_creation(self):
        """An interrupted identity write remains visible to the indexed reconciler."""
        from unittest.mock import patch

        from powercrud._coordinator.cache_operations import ConditionalCache
        from powercrud._coordinator.state import task_index_key

        with patch.object(self.cache, "add", side_effect=OSError("identity write interrupted")):
            with self.assertRaisesRegex(OSError, "identity write interrupted"):
                put_identity(self.config, self.identity)

        self.assertIn(
            self.task_key,
            ConditionalCache(self.cache).get(task_index_key(self.config)),
            "Discovery must be registered before a partial identity write can be abandoned",
        )

    def test_corrupt_version_is_rejected(self):
        """Unknown stored schemas cannot be reconstructed as a valid manager."""
        self.cache.set(identity_key(self.config, self.task_key), {"version": 9}, timeout=None)
        with self.assertRaisesRegex(ValueError, "version"):
            get_identity(self.config, self.task_key)

    def test_finished_marker_sets_absolute_expiry_without_refresh(self):
        """Duplicate finish events cannot move a task's retention deadline."""
        put_identity(self.config, self.identity)
        finished = datetime.now(timezone.utc)
        mark_finished(self.config, self.identity, finished_at=finished)
        key = finished_key(self.config, self.task_key, "execution-1")
        marker = self.cache.get(key)
        self.assertEqual(marker["expires_at"], finished + timedelta(seconds=self.config.terminal_result_ttl), "Retention expiry must be absolute from the first finish event")
        mark_finished(self.config, self.identity, finished_at=finished + timedelta(hours=1))
        self.assertEqual(self.cache.get(key), marker, "A duplicate finish event must not refresh the first marker")

    def test_expired_identity_is_unknown(self):
        """An expired logical retention deadline does not imply task success."""
        put_identity(self.config, self.identity)
        self.cache.set(
            finished_key(self.config, self.task_key, "execution-1"),
            {"version": 1, "finished_at": datetime.now(timezone.utc) - timedelta(days=2), "expires_at": datetime.now(timezone.utc) - timedelta(days=1)},
            timeout=None,
        )
        self.assertIsNone(get_identity(self.config, self.task_key), "Expired identity must be reported as unknown")

    def test_reclaim_expired_terminal_keeps_a_permanent_single_use_marker(self):
        """Expired result payloads are reclaimed without permitting task-key reuse."""
        put_identity(self.config, self.identity)
        old = datetime.now(timezone.utc) - timedelta(days=2)
        self.cache.set(
            finished_key(self.config, self.task_key, "execution-1"),
            {"version": 2, "task_key": self.task_key, "execution_id": "execution-1", "status": "success", "expires_at": old},
            timeout=None,
        )

        result = reclaim_expired_terminal(self.config)

        self.assertEqual(result["reclaimed"], 1, "The expired terminal payload should be reclaimed")
        self.assertIsNone(self.cache.get(finished_key(self.config, self.task_key, "execution-1")), "The expired payload should be removed")
        self.assertIsNone(get_identity(self.config, self.task_key), "A retired task key should no longer reconstruct as active identity")
        with self.assertRaisesRegex(RuntimeError, "already has a retained identity"):
            put_identity(self.config, self.identity, require_new=True)
        from powercrud._coordinator.manager import AsyncManager
        from powercrud._coordinator.reservations import ReservationError, Reservations

        manager = AsyncManager(coordination_config=self.config)
        with self.assertRaisesRegex(ReservationError, "already been retired"):
            Reservations(manager).prepare(self.task_key, "replacement-execution")
        manager.create_progress_key(self.task_key)
        manager.update_progress(self.task_key, "stale writer")
        self.assertIsNone(manager.get_progress(self.task_key), "Retired state writers must not recreate progress")

    def test_retirement_retry_keeps_identity_until_execution_artifacts_are_removed(self):
        """An artifact-delete failure resumes from the retirement journal on the next sweep."""
        from unittest.mock import patch

        from powercrud._coordinator.state import submission_key, task_index_key

        put_identity(self.config, self.identity)
        old = datetime.now(timezone.utc) - timedelta(days=2)
        self.cache.set(
            finished_key(self.config, self.task_key, "execution-1"),
            {"version": 2, "task_key": self.task_key, "execution_id": "execution-1", "status": "success", "expires_at": old},
            timeout=None,
        )
        original_delete = self.cache.delete
        submission = submission_key(self.config, self.task_key, "execution-1")

        def fail_one_artifact(key, *args, **kwargs):
            if key == submission:
                raise RuntimeError("injected retirement interruption")
            return original_delete(key, *args, **kwargs)

        with patch.object(self.cache, "delete", side_effect=fail_one_artifact):
            with self.assertRaisesRegex(RuntimeError, "injected retirement interruption"):
                reclaim_expired_terminal(self.config)

        self.assertIsNotNone(self.cache.get(identity_key(self.config, self.task_key)), "Full identity must remain while artifact deletion is incomplete")
        self.assertEqual(self.cache.get(retired_key(self.config, self.task_key))["phase"], "retiring", "The retirement journal must remain resumable")
        result = reclaim_expired_terminal(self.config)

        self.assertEqual(result["reclaimed"], 1, "The next sweep should complete the interrupted retirement")
        self.assertIsNone(self.cache.get(identity_key(self.config, self.task_key)), "Completed retirement should remove the full identity")
        self.assertEqual(self.cache.get(retired_key(self.config, self.task_key))["phase"], "retired", "The compact single-use marker should remain")
        self.assertNotIn(self.task_key, self.cache.get(task_index_key(self.config)), "The discovery index should be removed last")

    def test_terminal_snapshot_is_bounded_immutable_and_preserves_both_outcomes(self):
        """A business refusal is terminal while q2 execution itself succeeded."""
        put_identity(self.config, self.identity)
        outcome = BusinessOutcome(
            status="partial",
            processed_count=2,
            total_count=5,
            message="Partially updated",
            errors=[{"field": "title", "message": "blocked"}],
            value={"sample": "value" * 4000},
        )
        completion = Completion(
            self.task_key,
            self.identity.execution,
            success=True,
            result=outcome,
            finality=True,
            finality_reason="q2_successful_return",
        )
        first = publish_terminal(self.config, self.identity, completion)
        second = publish_terminal(self.config, self.identity, completion)
        self.assertEqual(first, second, "Duplicate terminal delivery must retain the first complete snapshot")
        self.assertEqual(first["execution_outcome"], "success", "Explicit business failure must not rewrite q2 execution success")
        self.assertEqual(first["business_outcome"], "partial", "Partial business outcome must remain explicit")
        self.assertEqual(first["status"], "failed", "The settled public status maps partial work to failed")
        self.assertEqual(first["details"]["processed_count"], 2, "Counts must survive display payload truncation")
        self.assertTrue(first["truncated"], "Large result details must be explicitly marked truncated")
        import json
        self.assertLessEqual(len(json.dumps(first["details"]).encode()), self.config.terminal_result_max_bytes, "Retained display data must respect the configured byte bound")
        self.assertEqual(get_terminal_record(self.config, self.identity), first, "Observation must read the accepted terminal snapshot")

    def test_expired_terminal_event_is_not_recreated(self):
        """A late callback cannot restart the completion-based retention period."""
        put_identity(self.config, self.identity)
        expired = datetime.now(timezone.utc) - timedelta(days=2)
        completion = Completion(
            self.task_key,
            self.identity.execution,
            success=True,
            result=None,
            finished_at=expired,
            finality=True,
            finality_reason="q2_successful_return",
        )
        self.assertIsNone(publish_terminal(self.config, self.identity, completion), "An expired completion timestamp must be rejected")
        self.assertIsNone(self.cache.get(finished_key(self.config, self.task_key, "execution-1")), "Expired evidence must not create a new cache record")

    def test_business_outcome_rejects_invalid_counts(self):
        """Explicit business outcomes cannot carry negative or boolean counts."""
        with self.assertRaisesRegex(ValueError, "nonnegative integer"):
            BusinessOutcome(status="failed", processed_count=-1)
        with self.assertRaisesRegex(ValueError, "nonnegative integer"):
            BusinessOutcome(status="success", total_count=True)
