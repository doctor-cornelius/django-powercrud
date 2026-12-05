"""Verify the atomicity of the durable coordinator primitives."""

from types import SimpleNamespace

from django.db import transaction
from django.test import TransactionTestCase

from task_coordinator.database_execution import create_attempt, guarded_write, prepare_execution, reconcile_gate
from task_coordinator.database_resources import ResourceContention
from task_coordinator.models import AttemptGate, CoordinationLock, Execution, Resource


class DatabaseExecutionTests(TransactionTestCase):
    """Exercise the schema and transaction boundaries without a broker."""

    def setUp(self):
        """Restore the provisioned lock after TransactionTestCase flushes."""
        CoordinationLock.objects.get_or_create(pk=1)

    def prepare(self, key, resources):
        """Prepare an execution using a minimal identity fixture."""
        identity = SimpleNamespace(
            execution=SimpleNamespace(id=key),
            task_key=key,
            to_mapping=lambda: {"task_key": key},
        )
        return prepare_execution(
            "default", namespace="tests", identity=identity, keys=resources,
            queue_deadline=None, envelope_deadline=None,
        )

    def test_conflicting_preparation_leaves_no_partial_ownership(self):
        """Abort both execution creation and ownership on overlap."""
        self.prepare("first", {"shared"})
        with self.assertRaises(ResourceContention):
            self.prepare("second", {"shared", "other"})
        self.assertFalse(Execution.objects.filter(pk="second").exists(), "Rejected execution must roll back")
        self.assertIsNone(Resource.objects.get(pk="other").execution_id, "Disjoint row must remain unowned")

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
