"""Atomic preparation and attempt transactions for the database store."""

from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from functools import partial
from uuid import UUID, uuid4

from django.db import DatabaseError, InterfaceError, connections, transaction
from django.db.models import DateTimeField, Exists, ExpressionWrapper, OuterRef, Q
from django.db.models.functions import Now
from django.utils.dateparse import parse_datetime

from .database_resources import (
    ResourceContention, initialize_for_write, initialize_resources, lock_resources, release_resources,
    reserve_resources, resource_key_batches,
)
from .models import Attempt, AttemptGate, CoordinationLock, Execution, PendingAccess, Resource
from .exceptions import AsyncConfigurationError


class StopRequested(ResourceContention):
    """An exact Stop request interrupted the guarded operation."""


class CompletionLockBusy(ResourceContention):
    """Another transaction is holding the completion execution row."""


def validate_database_alias(alias):
    """Check the deployment's single writable alias and installed schema."""
    from django.conf import settings
    from django.db import connections, router
    from .checks import validate_database_capabilities

    if alias is None:
        raise AsyncConfigurationError("Background coordination requires TASK_COORDINATOR_DATABASE_ALIAS.")
    if not isinstance(alias, str) or not alias or alias != getattr(settings, "TASK_COORDINATOR_DATABASE_ALIAS", None) or alias not in connections:
        raise AsyncConfigurationError("The task's database alias differs from the live coordinator configuration.")
    connection = connections[alias]
    validate_database_capabilities(connection)
    models = (CoordinationLock, Execution, Attempt, AttemptGate, Resource, PendingAccess)
    tables = set(connection.introspection.table_names())
    if any(model._meta.db_table not in tables or not router.allow_migrate_model(alias, model) for model in models):
        raise AsyncConfigurationError("Install and route the coordinator tables on the writable alias.")


def read_execution_identity(alias, namespace, task_key):
    """Load trusted identity without observing a replica or changing state."""
    from .types import TaskIdentity

    mapping = Execution.objects.using(alias).filter(
        namespace=namespace, task_key=task_key,
    ).exclude(state="retired").values_list("identity", flat=True).first()
    return TaskIdentity.from_mapping(mapping) if mapping is not None else None


def read_execution_evidence(alias, execution_id):
    """Read the current execution and attempt for display without mutating either."""
    execution = Execution.objects.using(alias).annotate(database_now=Now()).filter(pk=execution_id).first()
    if execution is None:
        return None, None, False
    attempt = Attempt.objects.using(alias).annotate(database_now=Now()).filter(
        pk=execution.current_attempt, execution_id=execution_id,
    ).first()
    expired = bool(attempt and attempt.lease_expires_at and attempt.lease_expires_at <= attempt.database_now)
    return execution, attempt, expired


def reserve_pending_access(alias, namespace, task_key, principal=None):
    """Serialize preparation against other submissions for the same scoped key."""
    with transaction.atomic(using=alias):
        pending = PendingAccess.objects.using(alias).create(
            namespace=namespace, task_key=task_key, principal=principal,
        )
        if Execution.objects.using(alias).filter(namespace=namespace, task_key=task_key).exists():
            raise ResourceContention("The task key has already been used.")
        return pending


def prepare_execution(alias, *, namespace, identity, keys, queue_deadline=None, envelope_deadline=None, pending_id=None, timing=None):
    """Persist identity and ownership before making a delivery visible."""
    keys = set(keys)
    initialize_resources(alias, keys)
    with transaction.atomic(using=alias, durable=True):
        pending = (
            PendingAccess.objects.using(alias).select_for_update()
            .filter(namespace=namespace, task_key=identity.task_key).first()
        )
        if pending_id is None:
            matches = pending is None
            if matches:
                pending = reserve_pending_access(alias, namespace, identity.task_key)
        else:
            matches = (
                pending is not None and pending.pk == pending_id
                and pending.submission_issue is None
                and pending.principal == identity.execution.locator.get("requester")
            )
        if not matches:
            raise ResourceContention("The deferred submission no longer matches.")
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
        if timing is not None:
            prepared_at = Execution.objects.using(alias).annotate(
                database_now=Now(),
            ).values_list("database_now", flat=True).get(pk=execution.pk)
            execution.queue_deadline = prepared_at + timedelta(seconds=timing["QUEUE_WAIT"])
            execution.envelope_deadline = prepared_at + timedelta(seconds=timing["DELIVERY_WINDOW"])
            locator = {
                **identity.execution.locator,
                "claim_deadline": execution.envelope_deadline.timestamp(),
                "database_timing": timing,
            }
            identity = replace(identity, execution=replace(identity.execution, locator=locator))
            execution.identity = identity.to_mapping()
        execution.evidence = {"resource_generation": str(generation), "initial_resources": sorted(keys)}
        if "retirement_route" in identity.execution.locator:
            execution.evidence["submission_settlement"] = "in_flight"
        execution.save(using=alias, update_fields=["evidence", "identity", "queue_deadline", "envelope_deadline"])
        if pending is not None:
            pending.delete(using=alias)
        return execution


def settle_submission(alias, namespace, task_key, execution_id, settlement):
    """Record the publisher's disposition independently of worker admission."""
    with transaction.atomic(using=alias):
        execution = Execution.objects.using(alias).select_for_update().filter(
            pk=execution_id, namespace=namespace, task_key=task_key,
            evidence__submission_settlement="in_flight",
        ).first()
        if execution is not None:
            execution.evidence = {**execution.evidence, "submission_settlement": settlement}
            execution.save(using=alias, update_fields=["evidence"])


def record_submission_issue(alias, namespace, task_key, issue, *, execution_id=None, pending_id=None):
    """Settle only the exact pending submission or still-unclaimed execution."""
    with transaction.atomic(using=alias):
        execution = Execution.objects.using(alias).select_for_update().filter(
            pk=execution_id, namespace=namespace, task_key=task_key,
        ).first()
        if execution is None:
            if pending_id is not None:
                PendingAccess.objects.using(alias).filter(
                    pk=pending_id, namespace=namespace, task_key=task_key, submission_issue__isnull=True,
                ).update(submission_issue=issue)
            return False
        if execution.claim_count or execution.state != "queued":
            return bool(execution.claim_count)
        evidence = {**execution.evidence, "submission_issue": issue}
        if issue == "rejected":
            release_resources(
                alias, evidence["initial_resources"], execution.pk, UUID(evidence["resource_generation"]),
            )
            execution.state = "closed"
            execution.closed_at = Now()
            evidence.update(closure_reason="submission_rejected", released=True)
        execution.evidence = evidence
        execution.save(using=alias, update_fields=["state", "evidence", "closed_at"])
        return False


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
    keys = execution.evidence.get("initial_resources")
    generation = execution.evidence.get("resource_generation")
    if not isinstance(keys, list) or not generation:
        return False
    try:
        generation = UUID(str(generation))
    except ValueError:
        return False
    owned = Resource.objects.using(alias).filter(
        execution_id=execution.pk, generation=generation,
    )
    return sum(
        owned.filter(pk__in=batch).count()
        for batch in resource_key_batches(keys, fixed_binds=2)
    ) == len(keys)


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
        if execution is None or (max_attempts and execution.claim_count >= max_attempts):
            return None
        admission = (
            Q(state="queued", queue_deadline__gt=Now(), claim_count=0)
            | Q(state="retry_eligible", retry_deadline__gt=Now())
        )
        eligible = executions.filter(pk=execution_id, envelope_deadline__gt=Now()).filter(
            admission, _before_unresolved_deadline(alias),
        )
        if not _owns_initial_resources(alias, execution) or not eligible.filter(claim_count=execution.claim_count).update(state="running"):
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
        if execution.state in {"closed", "outcome_recorded", "retired"}:
            return "final"
        if attempt_id is None:
            if execution.state != "queued" or execution.claim_count:
                return "stale"
            release_resources(
                alias, execution.evidence["initial_resources"], execution.pk,
                UUID(execution.evidence["resource_generation"]),
            )
            execution.state = "closed"
            execution.closed_at = Now()
            execution.evidence = {**execution.evidence, "closure_reason": "cancelled", "released": True}
            execution.save(using=alias, update_fields=["state", "evidence", "closed_at"])
            return "cancelled"
        attempt = Attempt.objects.using(alias).filter(pk=attempt_id, execution_id=execution_id)
        if not attempt.exists():
            return "missing"
        attempt.filter(stopped_at__isnull=True).update(stopped_at=Now())
        if execution.state == "retry_eligible":
            execution.state = "closed"
            execution.closed_at = Now()
            execution.evidence = {**execution.evidence, "closure_reason": "retry_stopped"}
            execution.save(using=alias, update_fields=["state", "evidence", "closed_at"])
        return "accepted"


def expire_queued_execution(alias, execution_id):
    """Close only an expired zero-claim execution and release exact ownership."""
    executions = Execution.objects.using(alias)
    with transaction.atomic(using=alias):
        execution = executions.select_for_update().filter(
            pk=execution_id, state="queued", claim_count=0,
        ).first()
        if execution is None or not executions.filter(pk=execution_id).filter(
            Q(queue_deadline__lte=Now()) | Q(envelope_deadline__lte=Now())
        ).exists():
            return False
        release_resources(
            alias, execution.evidence["initial_resources"], execution.pk,
            UUID(execution.evidence["resource_generation"]),
        )
        execution.state = "closed"
        execution.closed_at = Now()
        execution.evidence = {**execution.evidence, "closure_reason": "expired", "released": True}
        execution.save(using=alias, update_fields=["state", "evidence", "closed_at"])
        return True


def close_execution_admission(alias, execution_id, reason):
    """Close admission while retaining ownership of any claimed execution."""
    with transaction.atomic(using=alias):
        execution = Execution.objects.using(alias).select_for_update().get(pk=execution_id)
        if execution.state == "retired":
            return True
        if execution.state in {"closed", "outcome_recorded"}:
            return bool(execution.evidence.get("released"))
        evidence = {**execution.evidence, "closure_reason": reason}
        if reason == "unresolved":
            evidence["unresolved_closure"] = False
        if execution.claim_count == 0:
            release_resources(alias, evidence["initial_resources"], execution_id, UUID(evidence["resource_generation"]))
            evidence["released"] = True
        execution.state = "closed"
        execution.closed_at = Now()
        execution.evidence = evidence
        execution.save(using=alias, update_fields=["state", "evidence", "closed_at"])
        return bool(evidence.get("released"))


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
def guarded_write(alias, attempt_id, checkpoint, *, on_commit_error=None):
    """Commit covered mutations and the attempt marker in the same transaction."""
    connection = transaction.get_connection(alias)
    if connection.in_atomic_block or not connection.get_autocommit():
        raise RuntimeError("A guarded attempt requires its own outer transaction.")
    committing = False
    try:
        with transaction.atomic(using=alias, durable=True):
            gate = _lock_gate(alias, attempt_id)
            if gate.barred_at is not None or gate.committed_at is not None:
                raise ResourceContention("The attempt is barred from writing.")
            checkpoint()
            yield
            checkpoint()
            AttemptGate.objects.using(alias).filter(pk=attempt_id).update(committed_at=Now())
            committing = True
    except (DatabaseError, InterfaceError):
        if committing and on_commit_error is not None:
            on_commit_error()
        raise


def reconcile_gate(alias, attempt_id, settle):
    """Fence the attempt and persist the caller's decision in one transaction."""
    with transaction.atomic(using=alias, durable=True):
        gate = _lock_gate(alias, attempt_id)
        if gate.barred_at is None:
            AttemptGate.objects.using(alias).filter(pk=attempt_id).update(barred_at=Now())
        return settle(gate.committed_at is not None)


def check_attempt(alias, execution_id, attempt_id):
    """Verify admission, ownership and Stop on the writer's own connection."""
    execution = Execution.objects.using(alias).filter(
        pk=execution_id, current_attempt=attempt_id, state="running",
    ).first()
    attempt = Attempt.objects.using(alias).filter(
        pk=attempt_id, execution_id=execution_id, lease_expires_at__gt=Now(), ended_at__isnull=True,
    ).first()
    if execution is None or attempt is None or not _owns_initial_resources(alias, execution):
        raise ResourceContention("The attempt no longer owns its covered work.")
    if attempt.stopped_at is not None:
        raise StopRequested("Stop was requested for this attempt.")


class DatabaseLeaseReservations:
    """Connect the existing renewal loop to exact database ownership."""

    def __init__(self, alias, execution_id, ttl):
        """Bind to the already authenticated execution and writable database."""
        self.alias = alias
        self.execution_id = execution_id
        self.ttl = ttl

    def renew(self, task, attempt):
        """Renew the matching execution and attempt."""
        return renew_attempt(self.alias, self.execution_id, attempt, ttl=self.ttl)

    def owns(self, task, attempt):
        """Read exact current attempt and ownership without acquiring locks."""
        try:
            check_attempt(self.alias, self.execution_id, attempt)
        except StopRequested:
            return True
        except ResourceContention:
            return False
        return True


@contextmanager
def guarded_attempt(alias, execution_id, attempt_id, *, on_commit_error=None):
    """Apply the full entry and final checks around covered mutations."""
    def checkpoint():
        """Recheck the exact attempt at transaction entry and before commit."""
        check_attempt(alias, execution_id, attempt_id)

    with guarded_write(alias, attempt_id, checkpoint, on_commit_error=on_commit_error):
        yield partial(_protect_descendants, alias, execution_id, attempt_id)


def _protect_descendants(alias, execution_id, attempt_id, keys):
    """Reserve discovered resources on the open writer transaction before mutation."""
    if not transaction.get_connection(alias).in_atomic_block:
        raise RuntimeError("Dynamic protection requires the guarded write transaction.")
    check_attempt(alias, execution_id, attempt_id)
    execution = Execution.objects.using(alias).get(pk=execution_id)
    generation = UUID(execution.evidence["resource_generation"])
    keys = set(keys)
    initialize_for_write(alias, keys)
    rows = lock_resources(alias, keys)
    if any(row.execution_id is not None and (
        row.execution_id != execution_id or row.generation != generation
    ) for row in rows):
        raise ResourceContention("A discovered resource is already reserved.")
    for batch in resource_key_batches((row.pk for row in rows), fixed_binds=2):
        Resource.objects.using(alias).filter(pk__in=batch, execution_id__isnull=True).update(
            execution_id=execution_id, generation=generation,
        )


def _settlement_identity(execution, attempt, effects):
    """Bind recovery proof to the exact attempt and resource generation."""
    return {
        "execution": execution.pk, "attempt": attempt.pk,
        "generation": execution.evidence.get("resource_generation"), "effects": effects,
    }


def _supports_recovery_settlement(execution):
    """Check the admitted identity without extending coverage to legacy rows."""
    from .types import TaskIdentity

    try:
        identity = TaskIdentity.from_mapping(execution.identity)
    except ValueError:
        return False
    return identity.execution.locator.get("supports_rollback_evidence") is True


def recovery_settled_at(execution, attempt, gate):
    """Return the verified recovery timestamp for a covered, fenced attempt."""
    if not gate or gate.attempt_id != attempt.pk or attempt.execution_id != execution.pk or not gate.barred_at:
        return None
    settlement = attempt.evidence.get("recovery_settlement")
    if not isinstance(settlement, dict) or attempt.evidence.get("conflicting_effects"):
        return None
    effects = "committed" if gate.committed_at is not None else "rolled_back"
    expected = _settlement_identity(execution, attempt, effects)
    if (
        not _supports_recovery_settlement(execution)
        or attempt.evidence.get("effects") != effects
        or not expected["generation"]
        or any(settlement.get(key) != value for key, value in expected.items())
    ):
        return None
    try:
        timestamp = parse_datetime(settlement["settled_at"])
    except (KeyError, TypeError, ValueError):
        return None
    if timestamp and timestamp.tzinfo and attempt.lease_expires_at:
        if timestamp >= max(gate.barred_at, attempt.lease_expires_at):
            return timestamp
    return None


def attempt_outcome_settled(execution, attempt, gate):
    """Accept worker end evidence or equivalent durable recovery proof."""
    return attempt.ended_at is not None or recovery_settled_at(execution, attempt, gate) is not None


def recover_expired_attempt(alias, execution_id, attempt_id):
    """Record covered effects after fencing an expired current attempt."""
    with transaction.atomic(using=alias, durable=True):
        gate = _lock_gate(alias, attempt_id)
        execution = Execution.objects.using(alias).select_for_update().filter(
            pk=execution_id, current_attempt=attempt_id,
            state__in=("running", "ownership_lost", "ended", "retry_eligible", "outcome_recorded", "closed"),
        ).first()
        if execution is None:
            return None
        attempts = Attempt.objects.using(alias).filter(pk=attempt_id, execution_id=execution_id)
        attempt = attempts.filter(Q(lease_expires_at__lte=Now()) | Q(ended_at__isnull=False)).first()
        if attempt is None:
            return None
        if gate.barred_at is None:
            AttemptGate.objects.using(alias).filter(pk=attempt_id).update(barred_at=Now())
        effects = "committed" if gate.committed_at is not None else "rolled_back"
        previous = attempt.evidence.get("effects")
        if previous and previous != effects:
            attempts.update(evidence={**attempt.evidence, "conflicting_effects": [previous, effects]})
            return None
        if attempt.evidence.get("conflicting_effects"):
            return None
        evidence = {**attempt.evidence, "effects": effects}
        if attempt.ended_at is None and not evidence.get("recovery_settlement"):
            generation = execution.evidence.get("resource_generation")
            if (
                _supports_recovery_settlement(execution)
                and not execution.evidence.get("released")
                and _owns_initial_resources(alias, execution)
                and not Resource.objects.using(alias).filter(execution_id=execution_id).exclude(generation=generation).exists()
            ):
                now = attempts.annotate(database_now=Now()).get().database_now
                evidence["recovery_settlement"] = {
                    **_settlement_identity(execution, attempt, effects), "settled_at": now.isoformat(),
                }
        attempts.update(evidence=evidence)
        if effects == "committed" and execution.state not in {"closed", "ended", "outcome_recorded"}:
            execution.state = "outcome_recorded"
            execution.save(using=alias, update_fields=["state"])
        elif execution.state == "running":
            execution.state = "ownership_lost"
            execution.save(using=alias, update_fields=["state"])
        return effects


def record_attempt_end(
    alias, execution_id, attempt_id, *,
    stop_rollback=False, receipt=None, retry_failure=None, retry_ttl=None, fixed_retry_window=False,
):
    """Record that the matching callable returned or completed exception handling."""
    attempts = Attempt.objects.using(alias)
    with transaction.atomic(using=alias):
        execution = Execution.objects.using(alias).select_for_update().filter(
            pk=execution_id, current_attempt=attempt_id,
        ).first()
        if execution is None:
            return False
        attempt = attempts.filter(pk=attempt_id, execution_id=execution_id).first()
        if attempt is None:
            return False
        if attempt.ended_at is None:
            evidence = dict(attempt.evidence)
            if stop_rollback and attempt.stopped_at is not None:
                evidence["stop_rollback"] = True
            if receipt is not None:
                evidence["receipt"] = receipt
            if retry_failure is not None:
                evidence["retry_failure"] = retry_failure
            attempts.filter(pk=attempt_id).update(ended_at=Now(), evidence=evidence)
        if execution.state in ("running", "ownership_lost"):
            execution.state = "ended"
            if retry_failure is None:
                execution.retry_deadline = None
            elif execution.retry_deadline is None or not fixed_retry_window:
                ended_at = attempts.values_list("ended_at", flat=True).get(pk=attempt_id)
                execution.retry_deadline = min(ended_at + timedelta(seconds=retry_ttl), execution.envelope_deadline)
            execution.save(using=alias, update_fields=["state", "retry_deadline"])
        return True


def _before_unresolved_deadline(alias):
    """Keep admission and the recovery deadline in the same SQL decision."""
    return ~Exists(Attempt.objects.using(alias).filter(
        pk=OuterRef("current_attempt"), execution_id=OuterRef("pk"), unresolved_deadline__lte=Now(),
    ))


def track_unresolved_attempt(alias, execution_id, attempt_id, *, limit, start=True):
    """Start or close recovery for a matching attempt without taking its write gate."""
    executions = Execution.objects.using(alias)
    with transaction.atomic(using=alias):
        execution = executions.select_for_update().filter(
            pk=execution_id, current_attempt=attempt_id,
            state__in=("running", "ownership_lost", "ended", "retry_eligible", "outcome_recorded"),
        ).first()
        if execution is None or execution.evidence.get("outcome") or execution.evidence.get("released"):
            return False
        attempts = Attempt.objects.using(alias).filter(pk=attempt_id, execution_id=execution_id)
        eligible = attempts.filter(Q(lease_expires_at__lte=Now()) | Q(ended_at__isnull=False))
        attempt = eligible.first()
        if attempt is None:
            return False
        if attempt.unresolved_at is None:
            if not start:
                return False
            if (
                execution.state in {"ended", "retry_eligible"} and attempt.stopped_at is None
                and attempt.evidence.get("retry_failure") and attempt.evidence.get("effects") == "rolled_back"
                and attempt.evidence.get("receipt")
                and not attempt.evidence.get("conflicting_effects")
                and AttemptGate.objects.using(alias).filter(
                    pk=attempt_id, barred_at__isnull=False, committed_at__isnull=True,
                ).exists()
                and _owns_initial_resources(alias, execution)
                and executions.filter(pk=execution_id, retry_deadline__gt=Now()).exists()
            ):
                return False
            eligible.filter(unresolved_at__isnull=True).update(
                unresolved_at=Now(), unresolved_deadline=_lease_deadline(limit),
            )
        return bool(executions.filter(pk=execution_id).exclude(_before_unresolved_deadline(alias)).update(
            state="closed", closed_at=Now(),
            evidence={**execution.evidence, "closure_reason": "unresolved", "unresolved_closure": True},
        ))


def observe_retry(alias, execution_id, attempt_id, receipt):
    """Open the retry window only for a monitor-observed, fenced failure."""
    executions = Execution.objects.using(alias)
    with transaction.atomic(using=alias):
        execution = executions.select_for_update().filter(
            pk=execution_id, current_attempt=attempt_id, state="ended",
        ).first()
        if execution is None or not _owns_initial_resources(alias, execution):
            return False
        attempt = Attempt.objects.using(alias).filter(
            pk=attempt_id, execution_id=execution_id, stopped_at__isnull=True,
            ended_at__isnull=False,
        ).first()
        if attempt is None:
            return False
        if (
            receipt is None or attempt.evidence.get("receipt") != receipt
            or not attempt.evidence.get("retry_failure") or attempt.evidence.get("effects") != "rolled_back"
        ):
            return False
        if not AttemptGate.objects.using(alias).filter(
            pk=attempt_id, barred_at__isnull=False, committed_at__isnull=True,
        ).exists():
            return False
        opened = executions.filter(_before_unresolved_deadline(alias), pk=execution_id, retry_deadline__gt=Now()).update(
            state="retry_eligible",
        )
        if opened:
            Attempt.objects.using(alias).filter(pk=attempt_id).update(unresolved_at=None, unresolved_deadline=None)
        return opened == 1


def _is_unresolved_deadline_closure(execution, attempt):
    """Recognize automatic closure, including rows written before it was tagged."""
    if execution.evidence.get("closure_reason") != "unresolved":
        return False
    recorded = execution.evidence.get("unresolved_closure")
    if recorded is not None:
        return recorded
    return bool(
        attempt and attempt.unresolved_deadline and execution.closed_at
        and attempt.unresolved_deadline <= execution.closed_at
    )


def admit_outcome(alias, execution_id, attempt_id, record):
    """Admit one outcome, including matching proof after unresolved closure."""
    with transaction.atomic(using=alias):
        execution = Execution.objects.using(alias).select_for_update().filter(
            pk=execution_id, current_attempt=attempt_id, state__in={"ended", "outcome_recorded", "closed", "ownership_lost"},
        ).first()
        if execution is None or execution.evidence.get("outcome") is not None:
            return False
        evidence = {
            **execution.evidence,
            "outcome": record,
            "publication_pending": True,
            "external_cleanup_pending": True,
        }
        if execution.state in {"closed", "ownership_lost"}:
            attempt = Attempt.objects.using(alias).filter(pk=attempt_id, execution_id=execution_id).first()
            if execution.state == "closed" and not _is_unresolved_deadline_closure(execution, attempt):
                return False
            gate = AttemptGate.objects.using(alias).filter(pk=attempt_id, barred_at__isnull=False).first()
            if attempt is None or gate is None or attempt.evidence.get("conflicting_effects"):
                return False
            if gate.committed_at is not None:
                if attempt.evidence.get("effects") != "committed" or record.get("reason") != "confirmed_commit":
                    return False
            elif (
                not attempt_outcome_settled(execution, attempt, gate) or attempt.evidence.get("effects") != "rolled_back"
                or (execution.state == "ownership_lost" and not recovery_settled_at(execution, attempt, gate))
                or record.get("reason") not in {"confirmed_rollback", "covered_rollback"}
            ):
                return False
            elif execution.state == "closed":
                evidence["callback_skipped"] = True
        if execution.state != "closed":
            execution.state = "outcome_recorded"
        execution.evidence = evidence
        execution.save(using=alias, update_fields=["state", "evidence"])
        return True


def _is_completion_lock_collision(vendor, error):
    """Match the supported drivers' lock diagnostics without hiding other failures."""
    driver_error = error.__cause__ or error
    first, *rest = driver_error.args or (None,)
    if vendor == "postgresql":
        return (getattr(driver_error, "sqlstate", None) or getattr(driver_error, "pgcode", None)) == "55P03"
    if vendor == "mysql":
        # MySQL reports ER_LOCK_NOWAIT; MariaDB can report ER_LOCK_WAIT_TIMEOUT.
        return first in (3572, 1205)
    if vendor == "oracle":
        return getattr(first, "code", None) == 54
    if vendor in {"microsoft", "mssql"}:
        # pyodbc puts the native server code in parentheses in the diagnostic.
        return any(isinstance(message, str) and "(1222)" in message for message in rest)
    return False


def lock_completion_execution(queryset, *, nowait=True):
    """Distinguish a NOWAIT collision from other database failures."""
    try:
        return queryset.select_for_update(nowait=nowait).first()
    except DatabaseError as exc:
        if nowait and _is_completion_lock_collision(connections[queryset.db].vendor, exc):
            raise CompletionLockBusy("The completion execution row is busy.") from exc
        raise


def update_outcome_obligation(alias, execution_id, attempt_id, key, *, expected, value, nowait=False):
    """Change one obligation without overwriting another or touching a newer attempt."""
    with transaction.atomic(using=alias):
        matching = Execution.objects.using(alias).filter(
            pk=execution_id, current_attempt=attempt_id,
        )
        execution = lock_completion_execution(matching, nowait=nowait)
        if execution is None or not execution.evidence.get("outcome") or execution.evidence.get(key) != expected:
            return False
        if key == "callback_claimed" and execution.evidence.get("callback_skipped"):
            return False
        execution.evidence = {**execution.evidence, key: value}
        execution.save(using=alias, update_fields=["evidence"])
        return True


def release_fenced_execution(alias, execution_id, attempt_id, *, actor=None, reason=None):
    """Release exact ownership after covered commit or an audited guarded override."""
    if (actor is None) != (reason is None) or reason == "":
        raise ValueError("A guarded override requires an actor and reason.")
    with transaction.atomic(using=alias, durable=True):
        gate = _lock_gate(alias, attempt_id)
        execution = Execution.objects.using(alias).select_for_update().filter(
            pk=execution_id, current_attempt=attempt_id,
        ).first()
        attempt = Attempt.objects.using(alias).filter(
            pk=attempt_id, execution_id=execution_id,
        ).first()
        if execution is None or attempt is None:
            return False
        if execution.evidence.get("released"):
            return True
        committed = gate.committed_at is not None
        rollback_ended = attempt_outcome_settled(execution, attempt, gate) and attempt.evidence.get("effects") == "rolled_back"
        if actor is None and attempt.evidence.get("recovery_settlement") and attempt.ended_at is None:
            if not recovery_settled_at(execution, attempt, gate) or not execution.evidence.get("outcome"):
                return False
        if actor is None and (gate.barred_at is None or not (committed or rollback_ended)):
            return False
        if actor is None and _is_unresolved_deadline_closure(execution, attempt) and not execution.evidence.get("outcome"):
            return False
        if actor is None and not committed and attempt.stopped_at is None and execution.state in {"ended", "retry_eligible"}:
            if Execution.objects.using(alias).filter(pk=execution_id, retry_deadline__gt=Now()).exists():
                return False
        if not _owns_initial_resources(alias, execution):
            return False
        generation = UUID(execution.evidence["resource_generation"])
        resources = Resource.objects.using(alias).filter(execution_id=execution_id)
        if actor is None and attempt.ended_at is None and attempt.evidence.get("recovery_settlement"):
            if resources.exclude(generation=generation).exists():
                return False
        keys = set(resources.values_list("pk", flat=True))
        release_resources(alias, keys, execution_id, generation)
        if gate.barred_at is None:
            AttemptGate.objects.using(alias).filter(pk=attempt_id).update(barred_at=Now())
        evidence = {**execution.evidence, "released": True}
        if actor is not None:
            from django.utils import timezone

            evidence["release_override"] = {
                "actor": actor, "reason": reason, "at": timezone.now().isoformat(),
                "execution": execution_id, "attempt": attempt_id, "generation": str(generation),
                "resources": sorted(keys), "effects": "committed" if committed else "unconfirmed",
            }
        if committed:
            evidence["covered_effects"] = "committed"
        elif rollback_ended:
            evidence["covered_effects"] = "rolled_back"
        execution.state = "closed"
        if execution.closed_at is None:
            execution.closed_at = Now()
        execution.evidence = evidence
        execution.save(using=alias, update_fields=["state", "evidence", "closed_at"])
        return True
