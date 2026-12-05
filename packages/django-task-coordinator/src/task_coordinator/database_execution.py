"""Atomic preparation and attempt transactions for the database store."""

from contextlib import contextmanager
from datetime import timedelta
from uuid import UUID, uuid4

from django.db import DatabaseError, transaction
from django.db.models import DateTimeField, ExpressionWrapper, Q
from django.db.models.functions import Now

from .database_resources import ResourceContention, initialize_resources, release_resources, reserve_resources
from .models import Attempt, AttemptGate, Execution, PendingAccess, Resource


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


def _owns_initial_resources(alias, execution):
    """Read committed initial ownership without locking resources during renewal."""
    keys = execution.evidence["initial_resources"]
    return Resource.objects.using(alias).filter(
        pk__in=keys,
        execution_id=execution.pk,
        generation=execution.evidence["resource_generation"],
    ).count() == len(keys)


def _lease_deadline(ttl):
    """Compute a lease deadline using database time."""
    if ttl <= 0:
        raise ValueError("The lease duration must be positive.")
    return ExpressionWrapper(Now() + timedelta(seconds=ttl), output_field=DateTimeField())


def claim_execution(alias, execution_id, *, ttl, max_attempts):
    """Admit one attempt against current state, deadlines and ownership."""
    executions = Execution.objects.using(alias)
    with transaction.atomic(using=alias):
        execution = executions.select_for_update().filter(pk=execution_id).first()
        if execution is None or execution.claim_count >= max_attempts:
            return None
        admission = (
            Q(state="queued", queue_deadline__gt=Now(), claim_count=0)
            | Q(state="retry_eligible", retry_deadline__gt=Now())
        )
        eligible = executions.filter(pk=execution_id, envelope_deadline__gt=Now()).filter(admission)
        if not eligible.exists() or not _owns_initial_resources(alias, execution):
            return None
        return create_attempt(alias, execution, lease_expires_at=_lease_deadline(ttl))


def renew_attempt(alias, execution_id, attempt_id, *, ttl):
    """Renew an unexpired lease only for the current exact owner."""
    with transaction.atomic(using=alias):
        execution = Execution.objects.using(alias).select_for_update().filter(
            pk=execution_id, state="running", current_attempt=attempt_id,
        ).first()
        if execution is None or not _owns_initial_resources(alias, execution):
            return False
        return Attempt.objects.using(alias).filter(
            pk=attempt_id, execution_id=execution_id, lease_expires_at__gt=Now(), ended_at__isnull=True,
        ).update(lease_expires_at=_lease_deadline(ttl)) == 1


def request_stop(alias, execution_id, attempt_id):
    """Order an exact-target Stop against first claim and retry admission."""
    with transaction.atomic(using=alias):
        execution = Execution.objects.using(alias).select_for_update().filter(pk=execution_id).first()
        if execution is None:
            return "missing"
        if execution.current_attempt != attempt_id:
            return "stale"
        if execution.state in {"closed", "outcome_recorded"}:
            return "final"
        if attempt_id is None:
            if execution.state != "queued" or execution.claim_count:
                return "stale"
            release_resources(
                alias, execution.evidence["initial_resources"], execution.pk,
                UUID(execution.evidence["resource_generation"]),
            )
            execution.state = "closed"
            execution.evidence = {**execution.evidence, "closure_reason": "cancelled", "released": True}
            execution.save(using=alias, update_fields=["state", "evidence"])
            return "cancelled"
        attempt = Attempt.objects.using(alias).filter(pk=attempt_id, execution_id=execution_id)
        if not attempt.exists():
            return "missing"
        attempt.filter(stopped_at__isnull=True).update(stopped_at=Now())
        if execution.state == "retry_eligible":
            execution.state = "closed"
            execution.evidence = {**execution.evidence, "closure_reason": "retry_stopped"}
            execution.save(using=alias, update_fields=["state", "evidence"])
        return "accepted"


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
