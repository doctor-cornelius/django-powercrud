"""Verify the atomicity of the durable coordinator primitives."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from types import SimpleNamespace

from django.db import connection, connections, transaction
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from django_q.brokers import get_broker
from django_q.signing import SignedPackage
from django_q.signals import post_execute_in_worker, pre_execute

from task_coordinator.config import CoordinatorConfig
from task_coordinator.database_execution import (
    claim_execution, create_attempt, guarded_attempt, guarded_write, prepare_execution,
    reconcile_gate, recover_expired_attempt, release_fenced_execution, renew_attempt, request_stop,
)
from task_coordinator.database_resources import ResourceContention, ordinary_write, resource_key
from task_coordinator.models import Attempt, AttemptGate, CoordinationLock, Execution, PendingAccess, Resource
from task_coordinator.state import get_identity
from task_coordinator.types import ExecutionRef, TaskIdentity
from coordinator_tests.managers import CoordinatorAsyncManager


def save_covered_effect(key, *, task_key, **metadata):
    """Write observable test data through the normal q2 callable entry point."""
    Resource.objects.create(pk=key)
    if not task_key:
        raise ValueError("The delivery must include its logical task key.")
    return key


class DatabaseExecutionTests(TransactionTestCase):
    """Exercise the schema and transaction boundaries without a broker."""

    def setUp(self):
        """Restore the provisioned lock after TransactionTestCase flushes."""
        CoordinationLock.objects.get_or_create(pk=1)

    def prepare(self, key, resources, principal=None):
        """Prepare an execution using a minimal identity fixture."""
        identity = SimpleNamespace(
            execution=SimpleNamespace(id=key, locator={"requester": principal}),
            task_key=key,
            to_mapping=lambda: {"task_key": key},
        )
        deadline = timezone.now() + timedelta(minutes=1)
        return prepare_execution(
            "default", namespace="tests", identity=identity, keys=resources,
            queue_deadline=deadline, envelope_deadline=deadline,
        )

    def test_conflicting_preparation_leaves_no_partial_ownership(self):
        """Abort both execution creation and ownership on overlap."""
        self.prepare("first", {"shared"})
        with self.assertRaises(ResourceContention):
            self.prepare("second", {"shared", "other"})
        self.assertFalse(Execution.objects.filter(pk="second").exists(), "Rejected execution must roll back")
        self.assertIsNone(Resource.objects.get(pk="other").execution_id, "Disjoint row must remain unowned")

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
        self.assertEqual(get_identity(config, task_key).execution.id, execution.pk, "Identity must be read from the write database")
        self.assertEqual(Resource.objects.get(pk=resource).execution_id, execution.pk, "The delivery must be reserved")
        worker = delivered["func"]
        pre_execute.send(sender=None, task=delivered, func=worker)
        result = worker(*delivered["args"], **delivered["kwargs"])
        delivered.update(result=result, success=True)
        post_execute_in_worker.send(sender=None, task=delivered, func=worker)
        self.assertEqual(result, "covered-effect", "The database-admitted worker must run the original callable")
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
            self.prepare("deferred", set(), ["auth.user", "2"])
        self.assertTrue(PendingAccess.objects.filter(pk=pending.pk).exists(), "Pending access must survive rejection")
        self.prepare("deferred", set(), principal)
        self.assertFalse(PendingAccess.objects.filter(pk=pending.pk).exists(), "Preparation must consume pending access")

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
        execution = self.prepare("unreported", {"resource"})
        attempt = claim_execution("default", execution.pk, ttl=60, max_attempts=1)
        with guarded_attempt("default", execution.pk, attempt.pk):
            Resource.objects.create(pk="effect")
        Attempt.objects.filter(pk=attempt.pk).update(lease_expires_at=timezone.now() - timedelta(seconds=1))
        manager = CoordinatorAsyncManager(coordination_config=CoordinatorConfig(
            enabled=True, key_namespace="tests", database_alias="default",
        ))
        result = manager.cleanup_completed_tasks()
        self.assertIn("unreported", result["cleaned"], "Manager must discover and release the recovered commit")
        self.assertIsNone(Resource.objects.get(pk="resource").execution_id, "Recovery must safely release ownership")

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
        if connection.vendor != "postgresql":
            self.skipTest("Requires PostgreSQL row locks")

        def submit():
            """Attempt preparation on a different connection from the edit."""
            try:
                with self.assertRaises(ResourceContention):
                    self.prepare("overlap", {"resource"})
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
