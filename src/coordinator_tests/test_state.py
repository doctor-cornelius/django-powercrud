"""Verify terminal snapshot behavior independently of storage."""

from datetime import datetime, timedelta, timezone

from django.test import SimpleTestCase

from powercrud.task_coordinator.config import CoordinatorConfig
from powercrud.task_coordinator.state import terminal_snapshot
from powercrud.task_coordinator.types import BusinessOutcome, Completion, ExecutionRef, ManagerSpec, TaskIdentity


class TestTerminalSnapshot(SimpleTestCase):
    """Preserve terminal display semantics for durable publication."""

    def setUp(self):
        """Provide a stable identity for snapshot construction."""
        self.config = CoordinatorConfig()
        self.task_key = "task"
        self.identity = TaskIdentity(
            self.task_key, ManagerSpec("powercrud.task_coordinator.manager.TaskCoordinator"),
            self.config.to_snapshot(), ExecutionRef("execution-1"),
        )

    def test_terminal_snapshot_is_bounded_and_preserves_both_outcomes(self):
        """A business refusal is terminal while q2 execution itself succeeded."""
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
        first = terminal_snapshot(self.config, self.identity, completion)
        self.assertEqual(first["execution_outcome"], "success", "Explicit business failure must not rewrite q2 execution success")
        self.assertEqual(first["business_outcome"], "partial", "Partial business outcome must remain explicit")
        self.assertEqual(first["status"], "failed", "The settled public status maps partial work to failed")
        self.assertEqual(first["details"]["processed_count"], 2, "Counts must survive display payload truncation")
        self.assertTrue(first["truncated"], "Large result details must be explicitly marked truncated")
        import json
        self.assertLessEqual(len(json.dumps(first["details"]).encode()), self.config.terminal_result_max_bytes, "Retained display data must respect the configured byte bound")

    def test_expired_terminal_event_is_not_recreated(self):
        """A late callback cannot restart the completion-based retention period."""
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
        self.assertIsNone(terminal_snapshot(self.config, self.identity, completion), "An expired completion timestamp must be rejected")

    def test_business_outcome_rejects_invalid_counts(self):
        """Explicit business outcomes cannot carry negative or boolean counts."""
        with self.assertRaisesRegex(ValueError, "nonnegative integer"):
            BusinessOutcome(status="failed", processed_count=-1)
        with self.assertRaisesRegex(ValueError, "nonnegative integer"):
            BusinessOutcome(status="success", total_count=True)
