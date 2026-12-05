"""Atomic preparation and attempt transactions for the database store."""

from contextlib import contextmanager
from uuid import uuid4

from django.db import DatabaseError, transaction
from django.db.models.functions import Now

from .database_resources import ResourceContention, initialize_resources, reserve_resources
from .models import Attempt, AttemptGate, Execution, PendingAccess


def prepare_execution(alias, *, namespace, identity, keys, queue_deadline, envelope_deadline):
    """Persist identity and ownership before making a delivery visible."""
    keys = set(keys)
    initialize_resources(alias, keys)
    with transaction.atomic(using=alias, durable=True):
        pending = (
            PendingAccess.objects.using(alias).select_for_update()
            .filter(namespace=namespace, task_key=identity.task_key).first()
        )
        if pending is not None and pending.principal != identity.execution.locator.get("requester"):
            raise ResourceContention("The deferred submission belongs to another principal.")
        execution = Execution.objects.using(alias).create(
            id=identity.execution.id,
            namespace=namespace,
            task_key=identity.task_key,
            identity=identity.to_mapping(),
            state="queued",
            queue_deadline=queue_deadline,
            envelope_deadline=envelope_deadline,
        )
        generation = reserve_resources(alias, keys, execution.pk)
        execution.evidence = {"resource_generation": str(generation), "initial_resources": sorted(keys)}
        execution.save(using=alias, update_fields=["evidence"])
        if pending is not None:
            pending.delete(using=alias)
        return execution


def create_attempt(alias, execution, *, lease_expires_at):
    """Create an attempt and gate while the caller holds the execution lock."""
    attempt = Attempt.objects.using(alias).create(
        id=uuid4().hex, execution=execution, lease_expires_at=lease_expires_at,
    )
    AttemptGate.objects.using(alias).create(attempt=attempt)
    execution.current_attempt = attempt.pk
    execution.claim_count += 1
    execution.state = "running"
    execution.save(using=alias, update_fields=["current_attempt", "claim_count", "state"])
    return attempt


def _lock_gate(alias, attempt_id):
    """Take the exact gate without poisoning the outer transaction on contention."""
    gates = AttemptGate.objects.using(alias)
    try:
        with transaction.atomic(using=alias):
            gates.select_for_update(nowait=True).get(pk=attempt_id)
    except (DatabaseError, AttemptGate.DoesNotExist) as exc:
        raise ResourceContention("The attempt gate could not be acquired.") from exc
    return gates.get(pk=attempt_id)


@contextmanager
def guarded_write(alias, attempt_id, checkpoint):
    """Commit covered mutations and the attempt marker in the same transaction."""
    with transaction.atomic(using=alias, durable=True):
        gate = _lock_gate(alias, attempt_id)
        if gate.barred_at is not None or gate.committed_at is not None:
            raise ResourceContention("The attempt is barred from writing.")
        checkpoint()
        yield
        checkpoint()
        AttemptGate.objects.using(alias).filter(pk=attempt_id).update(committed_at=Now())


def reconcile_gate(alias, attempt_id, settle):
    """Fence the attempt and persist the caller's decision in one transaction."""
    with transaction.atomic(using=alias, durable=True):
        gate = _lock_gate(alias, attempt_id)
        if gate.barred_at is None:
            AttemptGate.objects.using(alias).filter(pk=attempt_id).update(barred_at=Now())
        return settle(gate.committed_at is not None)
