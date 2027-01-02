"""Compact settled database executions and resolve their late deliveries."""

from datetime import timedelta
from uuid import UUID

from django.core.signing import BadSignature
from django.db import transaction
from django.db.models import Q
from django.db.models.functions import Now
from django.utils.dateparse import parse_datetime

from .database_execution import _lock_gate, attempt_outcome_settled, lock_completion_execution
from .models import Attempt, AttemptGate, Execution, PendingAccess, Resource
from .types import TaskIdentity


def marker(alias, namespace, task_key):
    """Read the minimum permanent terminal observation for a scoped key."""
    return Execution.objects.using(alias).filter(
        namespace=namespace, task_key=task_key, state="retired",
    ).values("id", "evidence").first()


def package_matches(payload, identity):
    """Check a broker package against the immutable scoped delivery identity."""
    from django_q.signing import SignedPackage

    package = SignedPackage.loads(payload)
    if (package.get("id"), package.get("name")) != (identity.execution.id, identity.task_key):
        return False
    signed = TaskIdentity.from_mapping(package.get("_coordinator_identity"))
    return (
        signed.execution.id == identity.execution.id
        and signed.task_key == identity.task_key
        and signed.coordination["key_namespace"] == identity.coordination["key_namespace"]
        and signed.coordination["database_alias"] == identity.coordination["database_alias"]
        and signed.execution.locator.get("retirement_route") == identity.execution.locator.get("retirement_route")
    )


def orm_queue(route):
    """Use the original writable ORM alias, independent of the recovery cluster."""
    from django_q.models import OrmQ

    return OrmQ.objects.using(route["alias"]).filter(key=route["queue"])


def retire_execution(config, execution_id, adapter):
    """Compact one exact execution atomically or return its deferral reason."""
    alias = config.database_alias
    attempts = Attempt.objects.using(alias).filter(execution_id=execution_id)
    executions = Execution.objects.using(alias).filter(
        pk=execution_id, namespace=config.key_namespace, state="closed",
    )
    with transaction.atomic(using=alias, durable=True):
        ids = list(attempts.order_by("pk").values_list("pk", flat=True))
        gates = [_lock_gate(alias, attempt_id) for attempt_id in ids]
        row = lock_completion_execution(executions.annotate(database_now=Now()))
        if row is None:
            return None
        data = row.evidence
        identity = TaskIdentity.from_mapping(row.identity)
        route = identity.execution.locator.get("retirement_route")
        if not route or route["kind"] not in {"orm", "redis"}:
            return None
        outcome = data.get("outcome")
        ttl = identity.coordination.get("terminal_result_ttl")
        if not outcome and (type(ttl) is not int or ttl <= 0):
            return "Retained result visibility lifetime is invalid."
        deadline = parse_datetime(outcome["expires_at"]) if outcome else (
            row.closed_at + timedelta(seconds=ttl)
            if row.closed_at else None
        )
        if deadline is None:
            return "Final visibility deadline is missing."
        if deadline > row.database_now:
            return None
        if data.get("submission_settlement") not in {"confirmed", "rejected"}:
            return "Submission settlement is unproved."
        if data["submission_settlement"] == "rejected" and data.get("closure_reason") != "submission_rejected":
            return "Submission rejection contradicts the final closure."
        if (identity.task_key, identity.execution.id, identity.coordination["key_namespace"],
                identity.coordination["database_alias"]) != (row.task_key, row.pk, row.namespace, alias):
            return "Retained identity differs from the execution."
        observed_attempts = list(attempts.order_by("pk"))
        if row.claim_count != len(ids) or [a.pk for a in observed_attempts] != ids or (
            bool(ids) != bool(row.current_attempt) or (ids and row.current_attempt not in ids)
        ):
            return "Attempt count or current attempt is inconsistent."
        for attempt, gate in zip(observed_attempts, gates):
            effects = "committed" if gate.committed_at else "rolled_back"
            if (not attempt_outcome_settled(row, attempt, gate) or gate.barred_at is None
                    or attempt.evidence.get("effects") != effects
                    or attempt.evidence.get("conflicting_effects")
                    or (attempt.pk != row.current_attempt and effects != "rolled_back")
                    or (attempt.pk == row.current_attempt and data.get("covered_effects") != effects)):
                return "Attempt end, fence or effects are unproved."
        if not ids and (outcome or data.get("closure_reason") not in {"cancelled", "expired", "submission_rejected"}):
            return "Zero-claim finality is unproved."
        if data.get("release_override") or data.get("released") is not True:
            return "Ordinary protection release is unproved."
        if PendingAccess.objects.using(alias).filter(namespace=row.namespace, task_key=row.task_key).exists():
            return "A pending submission conflicts with the retained execution."
        initial = data.get("initial_resources")
        try:
            generation = UUID(data.get("resource_generation", ""))
        except (TypeError, ValueError, AttributeError):
            return "Resource reservation generation is missing or invalid."
        resources = Resource.objects.using(alias)
        if (not isinstance(initial, list) or resources.filter(pk__in=initial).count() != len(initial)
                or resources.filter(Q(execution_id=row.pk) | Q(generation=generation)).exists()):
            return "Resource reservation or release evidence is inconsistent."
        if outcome:
            if (outcome.get("task_key"), outcome.get("execution_id")) != (row.task_key, row.pk):
                return "Canonical outcome identity is inconsistent."
            if (data.get("publication_pending") is not False or data.get("external_cleanup_pending") is not False
                    or (data.get("callback_claimed") is not True and data.get("callback_skipped") is not True)):
                return "Completion obligations remain pending."
            if (outcome.get("execution_outcome") == "success") != (data.get("covered_effects") == "committed"):
                return "Canonical outcome contradicts the admitted effects."
        elif data.get("covered_effects") == "committed" or data.get("closure_reason") == "unresolved":
            return "Canonical outcome is missing."
        if route["kind"] == "orm":
            for receipt, payload in orm_queue(route).values_list("pk", "payload").iterator():
                try:
                    if package_matches(payload, identity):
                        return "A matching ORM broker receipt remains."
                except BadSignature:
                    return f"ORM receipt {receipt} has an unverifiable signature."
                except Exception as exc:
                    return f"ORM receipt {receipt} could not be inspected ({type(exc).__name__})."
        status = "success" if data.get("covered_effects") == "committed" else "failed"
        unknown = bool(ids and status == "failed" and not identity.execution.locator.get("supports_rollback_evidence"))
        manager = None
        if not outcome and data.get("external_cleanup_pending") is not False:
            manager = adapter.run_database_cleanup_hooks(
                identity, status, row.closed_at, canonical_terminal=True,
            )
        AttemptGate.objects.using(alias).filter(pk__in=ids).delete()
        attempts.delete()
        executions.update(
            state="retired", identity={}, evidence={"status": status, "outcome_unknown": unknown},
            claim_count=0, current_attempt=None, queue_deadline=None, envelope_deadline=None,
            retry_deadline=None, closed_at=None,
        )
        if manager is not None:
            adapter.delete_database_progress_on_commit(manager, identity.task_key)
        return "retired"
