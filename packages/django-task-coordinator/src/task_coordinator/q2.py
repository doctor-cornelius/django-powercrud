"""Lazy django-q2 execution and result adapter."""

import ast
import importlib
import importlib.util
import json
import logging
import sys
import time
import uuid
from contextvars import ContextVar
from dataclasses import dataclass, replace
from collections.abc import Mapping
from typing import Any, Callable

from django.apps import apps
from django.conf import settings
from django.core.cache import caches
from django.core.exceptions import AppRegistryNotReady

from .exceptions import AsyncConfigurationError, SubmissionRejected, SubmissionUncertain

from .types import BusinessOutcome, Completion, ExecutionRef, ManagerSpec, ResultLookup, TaskCall, TaskIdentity
from .lifecycle import retry_permitted, rollback_reason


@dataclass
class _SubmissionBinding:
    """Process-local capture state for one q2 submission call."""

    adapter: object
    call: TaskCall
    prepared: dict[str, Any]
    identity: TaskIdentity | None = None
    sync_failure: Completion | None = None
    before_delivery: Callable[[TaskIdentity], None] | None = None
    prepare_delivery: Callable[[TaskIdentity], TaskIdentity] | None = None

    @property
    def managed(self):
        """Whether the delivery must pass coordinator admission."""
        return self.before_delivery is not None or self.prepare_delivery is not None


_submission_binding: ContextVar[_SubmissionBinding | None] = ContextVar(
    "powercrud_q2_submission_binding", default=None
)
_worker_binding: ContextVar[object | None] = ContextVar(
    "powercrud_q2_worker_binding", default=None
)
_delivery: ContextVar[dict | None] = ContextVar("powercrud_q2_delivery", default=None)
_SUPPRESSED = object()
_signal_receivers: list[Callable[..., Any]] = []

log = logging.getLogger(__name__)


class _UnclassifiableDelivery:
    """Stop q2 inside its execution handler before it calls a legacy function."""

    def keys(self):
        """Prevent expansion of this delivery's keyword arguments."""
        raise AsyncConfigurationError("Queued coordinator delivery requires receipt recovery.")


def replace_completion(completion: Completion, **changes) -> Completion:
    """Return an immutable completion with selected normalized evidence."""
    return replace(completion, **changes)



def _post_execute_monitor(sender, task=None, **kwargs):
    """Repair result retention and callback dispatch from q2 monitor evidence."""
    adapter = Q2Adapter()
    try:
        raw_task = task if task is not None else kwargs.get("task")
        if isinstance(raw_task, Mapping):
            parsed = dict(raw_task)
            raw_kwargs = parsed.get("kwargs")
            if isinstance(raw_kwargs, str):
                parsed["kwargs"] = adapter.parse_task_kwargs(_TaskMapping(raw_task))
            worker_kwargs = parsed.get("kwargs")
            identity_mapping = worker_kwargs.get("_coordinator_identity") if isinstance(worker_kwargs, Mapping) else None
            if identity_mapping is None:
                return
            identity = TaskIdentity.from_mapping(identity_mapping)
            if identity.coordination.get("database_alias") is not None and worker_kwargs.get("_coordinator_retry_receipt"):
                from .database_execution import observe_retry

                receipt = worker_kwargs["_coordinator_retry_receipt"]
                if parsed.get("success") is False and _matches_orm_receipt({**parsed, "ack_id": receipt}, identity):
                    observe_retry(
                        identity.coordination["database_alias"], identity.execution.id,
                        worker_kwargs.get("_coordinator_attempt"), receipt,
                    )
                return
            saved = None
            try:
                model = adapter._load_task_model()
                candidate = model.objects.filter(id=identity.execution.id, name=identity.task_key).first()
                if (
                    identity.coordination.get("database_alias") is None
                    and candidate is not None and getattr(candidate, "stopped", None) == parsed.get("stopped")
                ):
                    saved = candidate
            except Exception:
                log.debug("No matching saved q2 result for task %s", identity.task_key, exc_info=True)
            if saved is not None:
                raw_task = saved
            else:
                values = {
                    key: value for key, value in parsed.items()
                    if key in {field.attname for field in adapter._load_task_model()._meta.concrete_fields}
                }
                raw_task = adapter._load_task_model()(**values)
                raw_task._state.adding = True
                raw_task._state.db = None
        adapter.dispatch_completion(raw_task)
    except Exception:
        log.exception("Coordinator monitor receiver failed; q2 result handling continues")


class _TaskMapping:
    """Small attribute view used to share the legacy q2 kwargs parser."""

    def __init__(self, values):
        self.values = values

    def __getattr__(self, name):
        return self.values.get(name)


def _pre_enqueue(sender, task, **kwargs):
    """Persist and add identity to the matching q2 task before delivery."""
    binding = _submission_binding.get()
    if binding is None or binding.identity is not None or not isinstance(task, dict):
        return
    task_kwargs = task.get("kwargs")
    if not isinstance(task_kwargs, dict) or task_kwargs.get("task_key") != binding.call.task_key:
        return
    if tuple(task.get("args", ())) != tuple(binding.call.args):
        return
    if task_kwargs.get("manager_class", binding.call.manager.class_path) != binding.call.manager.class_path:
        return
    if task_kwargs.get("_coordinator_config", binding.call.coordination) != binding.call.coordination:
        return
    if task.get("name") not in (None, binding.call.task_key):
        return
    try:
        _prepare_delivery(binding, task, task_kwargs)
    except SubmissionRejected:
        raise
    except Exception as exc:
        raise SubmissionRejected(binding.call.task_key, str(exc)) from exc


def _prepare_delivery(binding, task, task_kwargs):
    """Bind a prepared q2 envelope before signing or delivery starts."""
    if "_coordinator_identity" in task_kwargs or "_coordinator_identity" in task:
        raise AsyncConfigurationError("_coordinator_identity is reserved for the coordinator.")
    task_id = task.get("id")
    if not task_id:
        raise AsyncConfigurationError("django-q2 did not prepare an execution identifier before delivery.")
    options = binding.prepared
    cached = task.get("cached", options.get("cached", False))
    cluster = task.get("cluster", options.get("cluster"))
    result_alias = options.get("q2_result_cache")
    locator_options = dict(options.get("locator_options", {}))
    locator = {
        "cached": cached,
        "cluster": cluster,
        "result_cache": result_alias,
        "options": locator_options,
        "lease_managed": binding.managed,
        "retry_enabled": options.get("retry_enabled", False),
        "max_attempts": options.get("max_attempts", 0),
        "guarded_alias": binding.call.guarded_alias,
        "safe_replay": binding.call.safe_replay,
        "supports_rollback_evidence": binding.call.supports_rollback_evidence,
    }
    if binding.prepare_delivery is not None:
        locator["retirement_route"] = options["retirement_route"]
    user = binding.call.user
    if binding.call.subject is not None:
        locator["subject"] = dict(binding.call.subject)
    if getattr(user, "is_authenticated", False) and getattr(user, "pk", None) is not None:
        locator["requester"] = [user._meta.label_lower, str(user.pk)]
    execution = ExecutionRef(id=str(task_id), locator=locator)
    from .state import attach_execution

    identity = attach_execution(
        task_key=binding.call.task_key,
        manager=binding.call.manager,
        coordination=dict(binding.call.coordination),
        execution=execution,
    )
    from .config import CoordinatorConfig
    from .state import put_identity

    config = CoordinatorConfig.from_snapshot(identity.coordination)
    if binding.managed and binding.prepare_delivery is None:
        locator["claim_deadline"] = time.time() + 2 * config.conflict_ttl
    if binding.prepare_delivery is not None:
        from .database_execution import validate_database_alias

        validate_database_alias(config.database_alias)
        identity = binding.prepare_delivery(identity)
    else:
        if config.database_alias is not None:
            raise AsyncConfigurationError("Database-backed delivery requires atomic preparation.")
        put_identity(config, identity, require_new=binding.managed)
    binding.identity = identity
    task["_coordinator_identity"] = identity.to_mapping()
    if binding.before_delivery is not None:
        binding.before_delivery(identity)
    if binding.managed:
        task["_coordinator_callable"] = task.get("func", binding.call.func)
        task["func"] = _execute_reserved


def _pre_execute(sender, task=None, func=None, **kwargs):
    """Reconstruct the retained manager and establish worker task context."""
    task = task if task is not None else kwargs.get("task")
    if isinstance(task, dict):
        task.pop("_coordinator_ack_suppressed", None)
        if func is _execute_reserved:
            _delivery.set(task)
            return
        mapping = task.get("_coordinator_identity")
        worker_kwargs = task.get("kwargs", {})
        if not task.get("sync") and (
            task.get("hook") in (
                "task_coordinator.q2.task_completion_hook", "powercrud.async_hooks.task_completion_hook",
            )
            or isinstance(worker_kwargs, Mapping) and "_coordinator_config" in worker_kwargs
            or "_coordinator_identity" in task or "_coordinator_callable" in task
        ):
            try:
                managed = TaskIdentity.from_mapping(mapping).execution.locator.get("lease_managed")
                if managed is not False and (managed is not None or task.get("ack_id") is not None):
                    raise ValueError("Unclassifiable legacy coordinator delivery")
                _bind_worker(task)
            except Exception:
                _log_receipt_recovery(task)
                task["kwargs"] = _UnclassifiableDelivery()
            return
    _bind_worker(task)


def _bind_worker(task, *, for_delivery=False):
    """Bind the retained identity inside the managed execution error handler."""
    mapping = task.get("_coordinator_identity") if isinstance(task, dict) else None
    if mapping is None:
        if for_delivery:
            raise ValueError("Managed q2 delivery is missing its coordinator identity")
        return
    try:
        identity = TaskIdentity.from_mapping(mapping)
        from .config import CoordinatorConfig
        from .context import bind_task_context
        from .reconstruction import construct_manager
        from .state import get_cleanup_identity, get_identity, worker_started_key

        config = CoordinatorConfig.from_snapshot(identity.coordination)
        if config.database_alias is not None:
            from .database_execution import validate_database_alias

            validate_database_alias(config.database_alias)
        read_identity = get_cleanup_identity if for_delivery else get_identity
        if (
            read_identity(config, identity.task_key) != identity
            or for_delivery and (
                identity.execution.backend != "q2" or identity.execution.id != task.get("id")
                or identity.task_key != task.get("name") or identity.execution.locator.get("lease_managed") is not True
                or "_coordinator_callable" not in task
            )
        ):
            raise AsyncConfigurationError("Task identity is missing or differs from the q2 task envelope.")
        manager = construct_manager(
            identity.manager,
            coordination_config=config,
            executor=Q2Adapter(),
            legacy=False,
            prepare_config=lambda manager_cls, value: manager_cls.prepare_manager_config(value),
        )
        from .write_protection import guarded_handover_alias

        guarded_alias = guarded_handover_alias(config)
        if identity.execution.locator.get("guarded_alias") != guarded_alias:
            raise AsyncConfigurationError("The queued task's guarded handover policy differs from the worker deployment.")
        if guarded_alias is not None:
            manager.validate_guarded_callable(
                task.get("_coordinator_callable"), task.get("args", ()), task.get("kwargs", {}), guarded_alias,
            )
        task_token = bind_task_context(
            identity.task_key,
            identity.manager.class_path,
            manager=manager,
            manager_spec=identity.manager,
            coordination_config=config,
        )
        binding_record = [task_token, identity, manager, None]
        binding_record[3] = _worker_binding.set(binding_record)
        if not identity.execution.locator.get("lease_managed"):
            try:
                caches[config.cache_name].set(
                    worker_started_key(config, identity), True, timeout=config.progress_ttl
                )
            except Exception:
                log.warning("Could not retain worker start for task %s", identity.task_key, exc_info=True)
    except Exception:
        log.exception("Could not reconstruct coordinator identity before q2 worker execution")
        raise


def _log_receipt_recovery(task):
    """Identify a delivery for operator review without logging its payload."""
    log.warning(
        "Coordinator suppressed delivery pending recovery: task=%s execution=%s cluster=%s receipt=%s",
        task.get("name"), task.get("id"), task.get("cluster"), task.get("ack_id"),
    )


def _matches_orm_receipt(task, identity, *, database_errors_fatal=False):
    """Verify the monitor's ORM receipt refers to this signed execution."""
    from django_q.brokers import get_broker
    from django_q.brokers.orm import ORM
    from django_q.conf import Conf
    from django_q.signing import SignedPackage
    from django.db import DatabaseError, InterfaceError, connections

    receipt = task.get("ack_id")
    if type(receipt) is not int or receipt <= 0:
        return False
    try:
        broker = get_broker()
        if type(broker) is not ORM or task.get("cluster") not in (None, broker.list_key):
            return False
        payload = broker.get_connection().filter(pk=receipt, key=broker.list_key).values_list("payload", flat=True).first()
        if payload is None:
            return False
        package = SignedPackage.loads(payload)
        return (
            package.get("id") == identity.execution.id
            and package.get("name") == identity.task_key
            and TaskIdentity.from_mapping(package.get("_coordinator_identity")) == identity
        )
    except (DatabaseError, InterfaceError):
        if database_errors_fatal:
            if isinstance(Conf.ORM, str) and Conf.ORM in connections:
                connections[Conf.ORM].close()
            raise
        log.warning("Could not verify the ORM receipt for task %s", identity.task_key, exc_info=True)
        return False
    except Exception:
        log.warning("Could not verify the ORM receipt for task %s", identity.task_key, exc_info=True)
        return False


def _execute_reserved(*args, **kwargs):
    """Claim ownership and invoke the originally submitted callable."""
    from pydoc import locate

    from .context import get_current_task
    from .lease import WorkerLease
    from .reservations import Reservations
    from .state import worker_started_key

    task = _delivery.get()
    _delivery.set(None)
    if task is None:
        raise RuntimeError("No coordinator delivery was bound to this worker.")
    try:
        if _retired_delivery(task):
            return _SUPPRESSED
        _bind_worker(task, for_delivery=True)
        _, identity, manager, _ = _worker_binding.get()
        if manager.get_coordination_config().database_alias is not None:
            return _execute_database_reserved(task, identity, manager, args, kwargs)
        reservations = Reservations(manager)
        locator = identity.execution.locator
        status, attempt = reservations.claim(
            identity.task_key, identity.execution.id, locator.get("retry_enabled"), locator.get("max_attempts", 0),
            envelope_deadline=locator.get("claim_deadline"), classify_delivery=True,
        )
    except Exception:
        if _retired_delivery(task):
            return _SUPPRESSED
        _log_receipt_recovery(task)
        return _SUPPRESSED
    if status == "receipt_safe":
        task["_coordinator_ack_suppressed"] = _matches_orm_receipt(task, identity)
        if not task["_coordinator_ack_suppressed"]:
            _log_receipt_recovery(task)
        return _SUPPRESSED
    if status == "suppressed":
        return _SUPPRESSED
    if status == "recovery":
        _log_receipt_recovery(task)
        return _SUPPRESSED
    if status == "expired_running":
        from .state import record_unresolved

        try:
            record_unresolved(
                manager.get_coordination_config(), identity, reason="attempt_effects_unconfirmed",
                observed_at=manager._current_timestamp(),
            )
        except Exception:
            _log_receipt_recovery(task)
        return _SUPPRESSED
    confirmed_at = time.monotonic()
    if status == "expired":
        if not _matches_orm_receipt(task, identity):
            task.pop("ack_id", None)
        message = "The background task reservation expired before it could start."
        return BusinessOutcome(status="failed", message=message)
    if status != "claimed" or not reservations.renew(identity.task_key, attempt):
        return _SUPPRESSED
    config = manager.get_coordination_config()
    manager.cache.set(worker_started_key(config, identity), True, timeout=config.progress_ttl)
    lease = WorkerLease(manager, identity.task_key, attempt, confirmed_at)
    get_current_task().lease = lease
    try:
        lease.check()
        func = task["_coordinator_callable"]
        if not callable(func):
            func = locate(func)
        if func is None:
            raise ValueError("The background task callable could not be loaded.")
        return func(*args, **kwargs)
    finally:
        lease.close()


def _retired_delivery(task):
    """Resolve a matching marker without reconstructing the submitted manager."""
    from .config import CoordinatorConfig
    from .retirement import marker

    try:
        identity = TaskIdentity.from_mapping(task.get("_coordinator_identity"))
        config = CoordinatorConfig.from_snapshot(identity.coordination)
        if (not config.database_alias or identity.execution.backend != "q2"
                or identity.execution.locator.get("lease_managed") is not True
                or (task.get("name"), task.get("id")) != (identity.task_key, identity.execution.id)
                or config.database_alias != getattr(settings, "TASK_COORDINATOR_DATABASE_ALIAS", None)):
            return False
        retired = marker(config.database_alias, config.key_namespace, identity.task_key)
        if retired and retired["id"] == identity.execution.id:
            _dispose_final_receipt(task, identity)
            return True
    except Exception:
        _log_receipt_recovery(task)
    return False


def _dispose_final_receipt(task, identity):
    """Remove only the verified ORM row and leave no token for monitor deletion."""
    from .retirement import orm_queue, package_matches

    route = identity.execution.locator.get("retirement_route")
    receipt = task.get("ack_id")
    if not receipt:
        return
    try:
        if route and route["kind"] == "orm" and type(receipt) is int and receipt > 0:
            from django_q.brokers import get_broker
            from django_q.brokers.orm import ORM
            from django_q.conf import Conf

            broker = get_broker()
            if (type(broker) is ORM and Conf.ORM == route["alias"] and broker.list_key == route["queue"]
                    and task.get("cluster") in (None, route["queue"])):
                rows = orm_queue(route).filter(pk=receipt)
                payload = rows.values_list("payload", flat=True).first()
                if payload is None:
                    from django_q.models import OrmQ

                    if not OrmQ.objects.using(route["alias"]).filter(pk=receipt).exists():
                        return
                if payload is not None and package_matches(payload, identity) and rows.filter(payload=payload).delete()[0] == 1:
                    return
    except Exception:
        log.exception("Could not verify final ORM receipt disposition.")
    _log_receipt_recovery(task)


def _execute_database_reserved(task, identity, manager, args, kwargs):
    """Run a database-admitted delivery and retain its attempt evidence."""
    from functools import partial
    from pydoc import locate
    from contextlib import contextmanager

    from .context import get_current_task
    from django.db import DatabaseError, InterfaceError, OperationalError, connections
    from .database_execution import DatabaseLeaseReservations, claim_execution, guarded_attempt
    from .database_resources import ResourceContention, resource_key
    from .lease import WorkerLease
    from .models import Attempt, Execution

    locator = identity.execution.locator
    if locator.get("subject") is not None:
        manager.validate_guarded_callable(task["_coordinator_callable"], args, kwargs, manager.get_coordination_config().database_alias)
    func = task["_coordinator_callable"]
    if not callable(func):
        func = locate(func)
    if func is None:
        raise AsyncConfigurationError("The database task callable could not be loaded.")
    alias = manager.get_coordination_config().database_alias
    execution_id = identity.execution.id
    confirmed_at = time.monotonic()
    retry_enabled = locator.get("retry_enabled") and not task.get("sync")
    timing = locator.get("database_timing", {})
    lease_ttl = timing.get("LEASE_DURATION", manager.conflict_ttl)
    max_attempts = timing.get("RETRY_ATTEMPTS", locator.get("max_attempts", 0)) if retry_enabled else 1
    attempt = claim_execution(alias, execution_id, ttl=lease_ttl, max_attempts=max_attempts)
    if attempt is None:
        if _retired_delivery(task):
            return _SUPPRESSED
        execution = Execution.objects.using(alias).filter(pk=execution_id, state="closed").first()
        if execution is not None and execution.evidence.get("released"):
            ended = Attempt.objects.using(alias).filter(
                pk=execution.current_attempt, execution_id=execution_id, ended_at__isnull=False,
            ).exists()
            if execution.claim_count == 0 or ended:
                if identity.execution.locator.get("retirement_route"):
                    evidence = execution.evidence
                    safely_final = (
                        not evidence.get("release_override")
                        and (evidence.get("covered_effects") in {"committed", "rolled_back"}
                             if ended else evidence.get("closure_reason") in {"cancelled", "expired", "submission_rejected"})
                    )
                    if safely_final:
                        _dispose_final_receipt(task, identity)
                    else:
                        _log_receipt_recovery(task)
                elif _matches_orm_receipt(task, identity):
                    task["_coordinator_ack_suppressed"] = True
        return _SUPPRESSED
    factory = partial(DatabaseLeaseReservations, alias, execution_id, lease_ttl)
    lease = WorkerLease(manager, identity.task_key, attempt.pk, confirmed_at, reservation_factory=factory, ttl=lease_ttl)
    context = get_current_task()
    context.lease = lease
    failure = None
    result = None
    ambiguous_commit = False

    def mark_commit_error():
        """Remember an exception from the guarded transaction's commit phase."""
        nonlocal ambiguous_commit
        ambiguous_commit = True

    @contextmanager
    def write():
        """Expose descendant protection only during the attempt transaction."""
        with guarded_attempt(alias, execution_id, attempt.pk, on_commit_error=mark_commit_error) as protect:
            def protect_models(label, ids):
                """Use the same resource keys as preparation and ordinary writes."""
                from django.db import router

                model = apps.get_model(label)
                if router.db_for_write(model) != alias:
                    raise AsyncConfigurationError("Protected descendants must use the coordinator alias.")
                protect(resource_key(manager.conflict_model_prefix, label, pk) for pk in ids)

            context.protect_resources = protect_models
            try:
                yield
                lease.check()
            finally:
                context.protect_resources = None

    try:
        if locator.get("subject") is not None:
            context.database_write = write
            result = func(*args, **kwargs)
        else:
            with write():
                result = func(*args, **kwargs)
                if isinstance(result, BusinessOutcome) and result.status in {"failed", "partial"}:
                    raise RuntimeError(result.message or "The guarded callable reported an unsuccessful result.")
    except Exception as exc:
        failure = exc
    finally:
        context.protect_resources = None
        context.database_write = None
        context.lease = None
        lease.close()
    try:
        connection = connections[alias]
        if ambiguous_commit or connection.closed_in_transaction or connection.connection is None:
            raise OperationalError("The guarded writer connection was lost.") from failure
        return _finish_database_attempt(task, identity, manager, attempt, result, failure, retry_enabled, max_attempts)
    except (DatabaseError, InterfaceError, ResourceContention):
        connections[alias].close()
        _log_receipt_recovery(task)
        return _SUPPRESSED


def _finish_database_attempt(task, identity, manager, attempt, result, failure, retry_enabled, max_attempts):
    """Report finalisation only while the exact attempt can be checked."""
    from django.db.models.functions import Now
    from .database_execution import StopRequested, admit_outcome, record_attempt_end, recover_expired_attempt, release_fenced_execution
    from .database_resources import ResourceContention
    from .models import Attempt, Execution
    from .state import terminal_snapshot

    config = manager.get_coordination_config()
    alias = config.database_alias
    execution_id = identity.execution.id
    locator = identity.execution.locator
    timing = locator.get("database_timing", {})
    unsuccessful = isinstance(result, BusinessOutcome) and result.status in {"failed", "partial"}
    receipt = task.get("ack_id") if _matches_orm_receipt(task, identity, database_errors_fatal=True) else None
    route = locator.get("retirement_route")
    if route and route["kind"] == "orm" and task.get("ack_id") and receipt is None:
        _log_receipt_recovery(task)
        task.pop("ack_id", None)
    retry_failure = None
    if (
        retry_enabled and (failure is not None or unsuccessful)
        and not isinstance(failure, (ResourceContention, AsyncConfigurationError))
        and (not max_attempts or Execution.objects.using(alias).get(pk=execution_id).claim_count < max_attempts)
        and receipt is not None
    ):
        retry_failure = {"message": str(failure or result.message)}
    if not record_attempt_end(
        alias, execution_id, attempt.pk,
        stop_rollback=isinstance(failure, StopRequested), receipt=receipt, retry_failure=retry_failure,
        retry_ttl=timing.get("RETRY_WINDOW", manager.conflict_ttl),
        fixed_retry_window=bool(timing),
    ):
        return _SUPPRESSED
    effects = recover_expired_attempt(alias, execution_id, attempt.pk)
    if effects is None:
        return _SUPPRESSED
    if retry_failure and effects == "rolled_back":
        execution = Execution.objects.using(alias).get(pk=execution_id)
        if (
            (not max_attempts or execution.claim_count < max_attempts)
            and execution.state == "ended"
            and Execution.objects.using(alias).filter(pk=execution_id, retry_deadline__gt=Now()).exists()
            and Attempt.objects.using(alias).filter(pk=attempt.pk, stopped_at__isnull=True).exists()
        ):
            task["_database_retry_candidate"] = attempt.pk
            return BusinessOutcome(status="failed", message=retry_failure["message"])
    if effects == "committed" and (failure is not None or unsuccessful):
        result = BusinessOutcome(status="success", message="Application changes committed.", value={"reporting_error": str(failure or result.message)})
    elif failure is not None and not unsuccessful:
        result = BusinessOutcome(status="failed", message=str(failure))
    reason = "confirmed_commit" if effects == "committed" else rollback_reason(locator)
    if reason == "covered_rollback" and isinstance(result, BusinessOutcome):
        scope = "The guarded database writes rolled back. Wider effects are unknown."
        result = replace(result, message=f"{result.message} {scope}" if result.message else scope)
    completion = Completion(
        task_key=identity.task_key, execution=identity.execution, attempt=attempt.pk,
        success=effects == "committed", result=result, finality=True,
        finality_reason=reason,
        finished_at=Attempt.objects.using(alias).values_list("ended_at", flat=True).get(pk=attempt.pk),
    )
    record = terminal_snapshot(manager.get_coordination_config(), identity, completion, for_cleanup=True)
    for key in ("finished_at", "expires_at"):
        record[key] = record[key].isoformat()
    admitted = admit_outcome(alias, execution_id, attempt.pk, record)
    if not admitted or not release_fenced_execution(alias, execution_id, attempt.pk):
        return _SUPPRESSED
    task["ack_failure"] = True
    task["_database_attempt_finished"] = attempt.pk
    return result


def _suppress_worker_result(task):
    """Let q2 discard the delivery without changing the live attempt's receipt."""
    if not task.pop("_coordinator_ack_suppressed", False):
        task.pop("ack_id", None)
    for key in ("group", "chain", "hook", "_coordinator_identity", "_coordinator_callable"):
        task.pop(key, None)
    task.update(save=False, cached=False, success=True, result=None, kwargs={})


def _post_execute_in_worker(sender, task=None, func=None, **kwargs):
    """Retain worker evidence before q2 result storage or application hooks."""
    active_exception = sys.exception()
    task = task if task is not None else kwargs.get("task")
    active = _worker_binding.get()
    if active is None:
        if isinstance(task, dict) and (
            task.get("result") is _SUPPRESSED or isinstance(task.get("kwargs"), _UnclassifiableDelivery)
        ):
            _suppress_worker_result(task)
        return
    token, identity, manager, worker_token = active
    try:
        if isinstance(task, dict):
            if "_coordinator_callable" in task:
                task["func"] = task.pop("_coordinator_callable")
            if task.get("result") is _SUPPRESSED:
                _suppress_worker_result(task)
                return
            retry_candidate = task.pop("_database_retry_candidate", None)
            if retry_candidate is not None:
                task["success"] = False
                task["kwargs"] = {
                    **task["kwargs"],
                    "_coordinator_identity": identity.to_mapping(),
                    "_coordinator_attempt": retry_candidate,
                    "_coordinator_retry_receipt": task.get("ack_id"),
                }
                task.pop("hook", None)
                return
            database_attempt = task.pop("_database_attempt_finished", None)
            if database_attempt is not None:
                task["kwargs"] = {
                    **task["kwargs"],
                    "_coordinator_identity": identity.to_mapping(),
                    "_coordinator_attempt": database_attempt,
                    "_coordinator_final_failure": True,
                }
                return
            from .context import get_current_task

            context = get_current_task()
            lease = context.lease if context else None
            if lease is not None:
                failed = active_exception is not None or task.get("success") is False
                locator = identity.execution.locator
                business = task.get("result")
                if context.effects == "committed" and (
                    failed or isinstance(business, BusinessOutcome) and business.status == "failed"
                ):
                    task["result"] = BusinessOutcome(
                        status="success", message="Application changes committed.",
                        errors=business.errors if isinstance(business, BusinessOutcome) else [],
                        value={"reporting_error": str(active_exception or business)},
                    )
                    task["success"] = True
                can_replay = retry_permitted(context.effects, safe_replay=locator.get("safe_replay"))
                if (
                    can_replay and locator.get("retry_enabled") and not task.get("sync")
                    and isinstance(business, BusinessOutcome) and business.status == "failed"
                ):
                    failed = True
                    task["success"] = False
                failure = None
                if failed and can_replay and locator.get("retry_enabled") and not task.get("sync"):
                    result = business if active_exception is None else BusinessOutcome(
                        status="failed", message=str(active_exception),
                    )
                    failure = replace_completion(
                        manager._q2_adapter.completion_from_mapping(task, identity=identity),
                        attempt=lease.attempt, result=result, success=False,
                    )
                stopped, retry = lease.reservations.stop(
                    identity.task_key, lease.attempt,
                    retryable=bool(failed and can_replay and locator.get("retry_enabled") and not task.get("sync")),
                    max_attempts=locator.get("max_attempts", 0),
                    failure=failure,
                )
                if not stopped:
                    _suppress_worker_result(task)
                    return
                if failed and not retry and not task.get("sync"):
                    task["ack_failure"] = True
            task_kwargs = task.get("kwargs")
            task["kwargs"] = dict(task_kwargs) if isinstance(task_kwargs, dict) else {}
            task["kwargs"]["_coordinator_identity"] = identity.to_mapping()
            if lease is not None:
                task["kwargs"]["_coordinator_attempt"] = lease.attempt
                task["kwargs"]["_coordinator_final_failure"] = bool(failed and not retry)
            completion = manager._q2_adapter.completion_from_mapping(task, identity=identity)
            if (
                active_exception is not None
                and _submission_binding.get() is not None
                and _submission_binding.get().identity == identity
                and _submission_binding.get().prepared.get("sync") is True
                and task.get("success") is None
                and task.get("result") is None
                and task.get("stopped") is None
            ):
                failure = Completion(
                    task_key=identity.task_key,
                    execution=identity.execution,
                    success=False,
                    result={
                        "exception_type": f"{type(active_exception).__module__}.{type(active_exception).__qualname__}",
                        "message": str(active_exception),
                    },
                    finished_at=manager._current_timestamp(),
                    finality=True,
                    finality_reason="synchronous_exception_observed",
                    attempt=lease.attempt if lease is not None else None,
                )
                _submission_binding.get().sync_failure = failure
                manager._q2_adapter.retain_completion(identity, failure, manager=manager)
            else:
                completion = manager._q2_adapter.finalize_completion(completion, identity=identity)
                if lease is not None and task.get("ack_failure") and completion.success is False:
                    completion = replace_completion(completion, finality=True, finality_reason="worker_attempt_stopped")
                if completion.finality:
                    manager._q2_adapter.retain_completion(identity, completion, manager=manager)
                elif completion.success is False:
                    from .state import record_unresolved

                    record_unresolved(
                        manager.get_coordination_config(), identity,
                        reason=completion.finality_reason or "failed_attempt_finality_uncertain",
                        observed_at=manager._current_timestamp(),
                    )
    except Exception:
        log.exception("Could not attach coordinator identity to q2 worker result metadata")
    finally:
        from .context import reset_task_context

        reset_task_context(token)
        _worker_binding.reset(worker_token)


def _restore_submission_worker_context(binding):
    """Clean a synchronous worker binding if another q2 receiver aborted post signal."""
    active = _worker_binding.get()
    if active is None or binding.identity is None or active[1] != binding.identity:
        return
    from .context import reset_task_context

    reset_task_context(active[0])
    _worker_binding.reset(active[3])


def register_signals() -> None:
    """Connect the q2 identity/context receivers once in each process."""
    from django_q import signals

    if not all(
        hasattr(signals, signal_name)
        for signal_name in ("pre_enqueue", "pre_execute", "post_execute_in_worker", "post_execute")
    ):
        return

    registrations = (
        (signals.pre_enqueue, _pre_enqueue, "powercrud_coordinator_pre_enqueue_v1"),
        (signals.pre_execute, _pre_execute, "powercrud_coordinator_pre_execute_v1"),
        (signals.post_execute_in_worker, _post_execute_in_worker, "powercrud_coordinator_post_execute_worker_v1"),
        (signals.post_execute, _post_execute_monitor, "powercrud_coordinator_post_execute_monitor_v1"),
    )
    for signal, callback, dispatch_uid in registrations:
        signal.connect(callback, dispatch_uid=dispatch_uid, weak=False)
        if callback not in _signal_receivers:
            _signal_receivers.append(callback)


def async_task(*args, **kwargs):
    """Call q2 submission through a narrow patchable lazy seam."""
    return importlib.import_module("django_q.tasks").async_task(*args, **kwargs)


def fetch(*args, **kwargs):
    """Call q2 fetch through a narrow patchable lazy seam."""
    return importlib.import_module("django_q.tasks").fetch(*args, **kwargs)


def fetch_cached(*args, **kwargs):
    """Call q2 cached fetch through a narrow patchable lazy seam."""
    return importlib.import_module("django_q.tasks").fetch_cached(*args, **kwargs)


def delete_cached(*args, **kwargs):
    """Delete a q2 cached result through a narrow lazy seam."""
    return importlib.import_module("django_q.tasks").delete_cached(*args, **kwargs)


def task_model():
    """Return the q2 Task model through a narrow lazy seam."""
    return importlib.import_module("django_q.models").Task


class Q2Adapter:
    """Own q2 imports, option handling, result access, hooks, and probes."""

    def __init__(
        self,
        *,
        probe_timeout_ms: int = 300,
        broker_factory: Callable[[], object] | None = None,
    ) -> None:
        """Create a lazy adapter without loading q2 or reading its settings."""
        self.probe_timeout_ms = probe_timeout_ms
        self.broker_factory = broker_factory
        self._cluster_settings_override: dict[str, Any] | None = None

    @property
    def cluster_settings(self) -> dict[str, Any]:
        """Return the configured q2 cluster mapping on first use."""
        if self._cluster_settings_override is not None:
            return self._cluster_settings_override
        return getattr(settings, "Q_CLUSTER", {})

    @cluster_settings.setter
    def cluster_settings(self, value: dict[str, Any]) -> None:
        """Keep a legacy-assigned cluster mapping without changing Django settings."""
        self._cluster_settings_override = value

    def _load_task_model(self):
        """Load the q2 Task model only when ORM access is requested."""
        return task_model()

    def _resolve_broker(self, ref: ExecutionRef):
        """Recreate a configured broker for cached lookup when one was supplied."""
        if self.broker_factory:
            return self.broker_factory()
        return None

    def _effective_cluster_settings(self):
        """Return the configured q2 cluster mapping, including the legacy override."""
        cluster = self.cluster_settings
        if cluster is None:
            return {}
        if not isinstance(cluster, Mapping):
            raise AsyncConfigurationError("Q_CLUSTER must be a mapping when defined.")
        return dict(cluster)

    def _prepared_submission(self, call, options=None):
        """Resolve q2's actual option precedence without enqueueing a task."""
        selected_options = call.execution_options if options is None else options
        if not isinstance(selected_options, Mapping):
            raise AsyncConfigurationError("django-q2 execution options must be a mapping.")
        if not isinstance(call.kwargs, Mapping):
            raise AsyncConfigurationError("Async worker keyword arguments must be a mapping.")
        task_options = dict(selected_options)
        worker_kwargs = dict(call.kwargs)
        worker_kwargs.setdefault("task_key", call.task_key)
        save_value = worker_kwargs.pop("save", "not_set")
        local_timeout = task_options.pop("timeout", None)
        if local_timeout is None:
            local_timeout = self._effective_cluster_settings().get("timeout", 60)

        q_options = task_options.pop("q_options", None)
        if q_options is not None and not isinstance(q_options, Mapping):
            raise AsyncConfigurationError("django-q2 option 'q_options' must be a mapping.")
        q_options = dict(q_options) if q_options else {}
        async_task_kwargs = {
            "hook": task_options.pop(
                "hook", "task_coordinator.q2.task_completion_hook"
            ),
            "group": task_options.pop("group", None),
            "timeout": local_timeout,
            "sync": task_options.pop("sync", False),
            "cached": task_options.pop("cached", False),
            "broker": task_options.pop("broker", None),
            "task_name": task_options.pop("task_name", call.task_key),
            "q_options": q_options,
            **task_options,
            **worker_kwargs,
        }
        if save_value != "not_set":
            async_task_kwargs["save"] = save_value

        effective_options = dict(async_task_kwargs)
        effective_options.update(q_options)
        effective_options["task_name"] = async_task_kwargs["task_name"]
        return async_task_kwargs, q_options, effective_options

    @staticmethod
    def _validate_option_value(name, value):
        """Validate q2 option values while preserving documented value forms."""
        if value is None:
            return
        if name in {"sync", "save", "ack_failure"} and not isinstance(value, bool):
            raise AsyncConfigurationError(f"django-q2 option '{name}' must be a boolean.")
        if name == "cached" and not (
            isinstance(value, bool)
            or (isinstance(value, int) and not isinstance(value, bool) and value >= 0)
        ):
            raise AsyncConfigurationError(
                "django-q2 option 'cached' must be a boolean or non-negative cache lifetime."
            )
        if name == "timeout" and (
            isinstance(value, bool) or not isinstance(value, int) or value <= 0
        ):
            raise AsyncConfigurationError(
                "django-q2 option 'timeout' must be a positive integer."
            )
        if name == "iter_count" and (
            isinstance(value, bool) or not isinstance(value, int) or value < 0
        ):
            raise AsyncConfigurationError(
                "django-q2 option 'iter_count' must be a non-negative integer."
            )
        if name == "iter_cached" and not isinstance(value, bool):
            raise AsyncConfigurationError("django-q2 option 'iter_cached' must be a boolean.")
        if name == "chain" and not isinstance(value, (list, tuple)):
            raise AsyncConfigurationError("django-q2 option 'chain' must be a list or tuple.")
        if name == "hook" and not (
            callable(value) or (isinstance(value, str) and bool(value.strip()))
        ):
            raise AsyncConfigurationError(
                "django-q2 option 'hook' must be a callable or non-empty import path."
            )
        if name in {"group", "cluster", "task_name"} and not isinstance(value, str):
            raise AsyncConfigurationError(f"django-q2 option '{name}' must be a string.")
        if name in {"group", "cluster", "task_name"} and not value.strip():
            raise AsyncConfigurationError(f"django-q2 option '{name}' cannot be empty.")

    def validate_configuration(self, *, call=None, options=None):
        """Validate q2 configuration and selected dependencies without probing."""
        if not getattr(settings, "configured", False):
            raise AsyncConfigurationError(
                "Django settings are not configured; configure Django before using django-q2."
            )
        if not apps.ready:
            raise AsyncConfigurationError(
                "Django's app registry is not ready; call django.setup() before using django-q2."
            )
        try:
            available = importlib.util.find_spec("django_q") is not None
        except (ImportError, ValueError):
            available = False
        if not available:
            raise AsyncConfigurationError(
                "django-q2 is not installed; install the django-q2 optional dependency to launch background tasks."
            )
        try:
            from importlib.metadata import version

            installed_version = tuple(
                int(part) for part in version("django-q2").split(".")[:3]
            )
            signals = importlib.import_module("django_q.signals")
            if installed_version < (1, 11, 1) or installed_version >= (2, 0, 0) or not all(
                hasattr(signals, signal_name)
                for signal_name in ("pre_enqueue", "pre_execute", "post_execute_in_worker")
            ):
                raise ValueError("required q2 signals are unavailable")
        except Exception as exc:
            raise AsyncConfigurationError(
                "django-q2>=1.11.1,<2 with pre_enqueue, pre_execute, and post_execute_in_worker signals is required."
            ) from exc
        if not apps.is_installed("django_q"):
            raise AsyncConfigurationError(
                "django-q2 is installed but 'django_q' is missing from INSTALLED_APPS."
            )

        cluster = self._effective_cluster_settings()
        orm = cluster.get("orm")
        if orm is True:
            database_alias = "default"
        elif isinstance(orm, str):
            database_alias = orm
            if not database_alias.strip():
                raise AsyncConfigurationError("Q_CLUSTER['orm'] must name a configured database alias.")
        elif orm is not None and orm is not False:
            raise AsyncConfigurationError(
                "Q_CLUSTER['orm'] must be a boolean or configured database alias."
            )
        else:
            database_alias = None
        if database_alias is not None:
            if database_alias not in getattr(settings, "DATABASES", {}):
                raise AsyncConfigurationError(
                    f"Q_CLUSTER['orm'] refers to unknown database alias '{database_alias}'."
                )

        if "sqs" in cluster and cluster["sqs"] is not None and not isinstance(cluster["sqs"], Mapping):
            raise AsyncConfigurationError("Q_CLUSTER['sqs'] must be a mapping when defined.")

        cache_alias = cluster.get("cache", "default")
        if not isinstance(cache_alias, str) or not cache_alias.strip():
            raise AsyncConfigurationError("Q_CLUSTER['cache'] must name a configured cache alias.")
        try:
            from django.core.cache import caches

            caches[cache_alias]
        except Exception as exc:
            raise AsyncConfigurationError(
                f"Q_CLUSTER['cache'] refers to unavailable cache alias '{cache_alias}'."
            ) from exc

        broker_module = None
        custom_broker = cluster.get("broker_class")
        if custom_broker is not None:
            if not isinstance(custom_broker, str) or "." not in custom_broker:
                raise AsyncConfigurationError("Q_CLUSTER['broker_class'] must be a dotted import path.")
            broker_module = custom_broker.rsplit(".", 1)[0]
        elif cluster.get("iron_mq"):
            broker_module = "django_q.brokers.ironmq"
        elif isinstance(cluster.get("sqs"), dict):
            broker_module = "django_q.brokers.aws_sqs"
        elif cluster.get("orm"):
            broker_module = "django_q.brokers.orm"
        elif cluster.get("mongo"):
            broker_module = "django_q.brokers.mongo"
        else:
            broker_module = "django_q.brokers.redis_broker"
        try:
            broker_module_object = importlib.import_module(broker_module)
            if custom_broker and not hasattr(
                broker_module_object, custom_broker.rsplit(".", 1)[1]
            ):
                raise ImportError("configured broker class was not found")
        except Exception as exc:
            raise AsyncConfigurationError(
                f"The configured django-q2 broker dependency '{broker_module}' is unavailable."
            ) from exc

        if call is None:
            return
        _, q_options, effective = self._prepared_submission(call, options)
        if call.coordination.get("database_alias") is not None and not effective.get("sync"):
            from .config import q2_cluster_for_queue, validate_orm_timing

            validate_orm_timing(
                q2_cluster_for_queue(cluster, effective.get("cluster")),
                timeout=effective.get("timeout"),
            )
        for source in (q_options, effective):
            for name in (
                "timeout", "sync", "cached", "save", "ack_failure", "group",
                "cluster", "task_name", "hook", "iter_count", "iter_cached", "chain",
            ):
                if name in source:
                    self._validate_option_value(name, source[name])

    def submit(
        self,
        call: TaskCall,
        *,
        options: dict[str, Any] | None = None,
        before_delivery: Callable[[TaskIdentity], None] | None = None,
        prepare_delivery: Callable[[TaskIdentity], TaskIdentity] | None = None,
    ) -> ExecutionRef:
        """Submit the original callable and arguments directly to q2."""
        if prepare_delivery is not None and (call.manager is None or before_delivery is not None):
            raise AsyncConfigurationError("Atomic delivery preparation requires one managed preparation callback.")
        async_task_kwargs, _, effective_options = self._prepared_submission(call, options)

        binding_token = None
        binding = None
        if call.manager is not None:
            cluster = self._effective_cluster_settings()
            from .config import is_orm_route, q2_cluster_for_queue
            route = None
            if prepare_delivery is not None and not effective_options.get("sync"):
                from django_q.brokers import get_broker
                from django_q.brokers.orm import ORM
                from django_q.conf import Conf

                broker = effective_options.get("broker") or get_broker(effective_options.get("cluster"))
                async_task_kwargs["q_options"].pop("broker", None)
                async_task_kwargs["broker"] = broker
                if not cluster.get("broker_class"):
                    if type(broker) is ORM:
                        route = {"kind": "orm", "alias": Conf.ORM, "queue": broker.list_key}
                    elif (type(broker).__module__, type(broker).__name__) == ("django_q.brokers.redis_broker", "Redis"):
                        route = {"kind": "redis"}
            retry_requested = effective_options.get("ack_failure", cluster.get("ack_failures", False)) is False
            if (before_delivery is not None or prepare_delivery is not None) and retry_requested and not (
                call.safe_replay or call.supports_rollback_evidence or effective_options.get("sync")
            ):
                log.warning(
                    "Automatic retry disabled for %s because it has no rollback evidence path or safe_replay declaration.",
                    call.task_key,
                )
                async_task_kwargs["ack_failure"] = True
                async_task_kwargs["q_options"]["ack_failure"] = True
                effective_options["ack_failure"] = True
            cache_name = cluster.get("cache", "default")
            locator_options = {
                key: value
                for key, value in effective_options.items()
                if key in {"group", "timeout", "sync", "cached", "task_name", "q_options", "save", "cluster", "ack_failure"}
            }
            locator_options.setdefault(
                "ack_failure",
                effective_options.get(
                    "ack_failure", self._effective_cluster_settings().get("ack_failures", False)
                ),
            )
            q_options = locator_options.get("q_options")
            if isinstance(q_options, dict):
                locator_options["q_options"] = {
                    key: value for key, value in q_options.items()
                    if key not in {"broker", "hook"}
                }
            binding = _SubmissionBinding(
                adapter=self,
                call=call,
                prepared={
                    "retirement_route": route,
                    "cached": effective_options.get("cached", False),
                    "sync": effective_options.get("sync", False),
                    "cluster": effective_options.get("cluster"),
                    "q2_result_cache": cache_name,
                    "locator_options": locator_options,
                    "retry_enabled": (
                        effective_options.get("ack_failure", cluster.get(
                            "ack_failures", False if prepare_delivery is not None else None,
                        )) is False
                        and (prepare_delivery is None or is_orm_route(
                            q2_cluster_for_queue(cluster, effective_options.get("cluster"))
                        ))
                    ),
                    "max_attempts": cluster.get("max_attempts", 0),
                },
                before_delivery=before_delivery,
                prepare_delivery=prepare_delivery,
            )
            binding_token = _submission_binding.set(binding)
        try:
            task_id = async_task(call.func, *call.args, **async_task_kwargs)
        except BaseException as exc:
            if binding is not None and binding.identity is not None and binding.sync_failure is not None:
                try:
                    self.dispatch_completion_evidence(binding.identity, binding.sync_failure)
                except Exception:
                    log.exception("Could not dispatch captured synchronous task failure")
                raise
            if binding is not None and isinstance(exc, Exception) and not isinstance(exc, SubmissionRejected):
                raise SubmissionUncertain(call.task_key, "Background task submission could not be confirmed.") from exc
            raise
        finally:
            if binding_token is not None:
                _restore_submission_worker_context(binding)
                _submission_binding.reset(binding_token)
        if binding is not None:
            if binding.identity is None:
                raise SubmissionUncertain(
                    call.task_key, "q2 submission did not expose the task at pre_enqueue."
                )
            if not task_id or binding.identity.execution.id != str(task_id):
                raise SubmissionUncertain(
                    call.task_key, "q2 returned an execution identifier different from its pre_enqueue identity."
                )
            if prepare_delivery is not None:
                from functools import partial
                from django.db import transaction
                from .database_execution import settle_submission

                identity = binding.identity
                route = identity.execution.locator.get("retirement_route")
                settle = partial(
                    settle_submission, identity.coordination["database_alias"],
                    identity.coordination["key_namespace"], identity.task_key, identity.execution.id, "confirmed",
                )
                try:
                    if route and route["kind"] == "orm":
                        transaction.on_commit(settle, using=route["alias"])
                    else:
                        settle()
                except Exception as exc:
                    raise SubmissionUncertain(call.task_key, "Could not record submission settlement.") from exc
            return binding.identity.execution
        # q2 applies q_options over individual values, while explicit task_name
        # remains authoritative. Preserve that effective route separately from
        # the original options dict passed unchanged into q2.
        serializable_option_names = {
            "group",
            "timeout",
            "sync",
            "cached",
            "task_name",
            "q_options",
            "save",
            "cluster",
            "ack_failure",
        }
        locator_options = {
            key: value
            for key, value in effective_options.items()
            if key in serializable_option_names
        }
        if isinstance(locator_options.get("q_options"), dict):
            locator_options["q_options"] = {
                key: value
                for key, value in locator_options["q_options"].items()
                if key not in {"broker", "hook"}
            }
        locator = {
            "cached": effective_options.get("cached", False),
            "cluster": effective_options.get("cluster"),
            "result_cache": self._effective_cluster_settings().get("cache", "default"),
            "options": locator_options,
        }
        return ExecutionRef(id=str(task_id) if task_id else None, locator=locator)

    def to_completion(
        self, raw_task: object, *, task_key: str | None = None
    ) -> Completion:
        """Translate a raw q2 task into plain completion data."""
        if isinstance(raw_task, Mapping):
            get = raw_task.get
            saved = False
        else:
            get = lambda name, default=None: getattr(raw_task, name, default)
            saved = not getattr(getattr(raw_task, "_state", None), "adding", True)
        key = task_key or str(get("name") or get("id", ""))
        task_id = get("id")
        execution = ExecutionRef(id=str(task_id) if task_id is not None else None)
        return Completion(
            task_key=key,
            execution=execution,
            success=get("success"),
            result=get("result"),
            started_at=get("started"),
            finished_at=get("stopped"),
            q2_attempt_count=get("attempt_count"),
            q2_result_saved=saved,
            attempt=self.parse_task_kwargs(raw_task).get("_coordinator_attempt"),
        )

    def completion_from_mapping(self, task: Mapping[str, Any], *, identity: TaskIdentity) -> Completion:
        """Normalize a q2 worker mapping against its retained identity."""
        return Completion(
            task_key=identity.task_key,
            execution=identity.execution,
            success=task.get("success"),
            result=task.get("result"),
            started_at=task.get("started"),
            finished_at=task.get("stopped"),
            q2_attempt_count=task.get("attempt_count"),
            q2_result_saved=False,
            attempt=task.get("kwargs", {}).get("_coordinator_attempt"),
        )

    def finalize_completion(
        self, completion: Completion, *, identity: TaskIdentity, raw_task=None
    ) -> Completion:
        """Apply only q2-backed finality evidence to normalized completion."""
        if completion.success is True:
            return replace_completion(completion, finality=True, finality_reason="q2_successful_return")
        if completion.success is not False:
            return replace_completion(completion, finality=False, finality_reason="q2_result_has_no_final_success_flag")
        if raw_task is not None and identity.execution.locator.get("lease_managed"):
            if self.parse_task_kwargs(raw_task).get("_coordinator_final_failure") is True:
                return replace_completion(completion, finality=True, finality_reason="worker_attempt_stopped")
        options = identity.execution.locator.get("options", {})
        ack_failure = options.get("ack_failure", self._effective_cluster_settings().get("ack_failures", False))
        if ack_failure is True:
            return replace_completion(completion, finality=True, finality_reason="failure_acknowledgement_policy")
        if (raw_task is not None and not isinstance(raw_task, Mapping)) or completion.q2_result_saved:
            attempt_count = getattr(raw_task, "attempt_count", None) if raw_task is not None else completion.q2_attempt_count
            saved = getattr(raw_task, "pk", None) is not None and not getattr(getattr(raw_task, "_state", None), "adding", True) if raw_task is not None else completion.q2_result_saved
            try:
                maximum = self._effective_cluster_settings().get("max_attempts", 0)
            except Exception:
                maximum = 0
            if saved and type(attempt_count) is int and type(maximum) is int and maximum > 0 and attempt_count >= maximum:
                return replace_completion(completion, finality=True, finality_reason="q2_saved_attempt_limit_reached")
        return replace_completion(completion, finality=False, finality_reason="failed_attempt_may_be_retried")

    def retain_completion(self, identity: TaskIdentity, completion: Completion, *, manager):
        """Publish terminal or unresolved execution evidence in the selected cache."""
        from .config import CoordinatorConfig
        from .state import record_unresolved

        config = CoordinatorConfig.from_snapshot(identity.coordination)
        if completion.finality:
            return manager._retain_final_completion(identity, completion)
        if completion.success is False:
            return record_unresolved(
                config, identity,
                reason=completion.finality_reason or "failed_attempt_finality_uncertain",
                observed_at=completion.finished_at or __import__("django.utils.timezone", fromlist=["now"]).now(),
            )
        return None

    def dispatch_completion_evidence(self, identity: TaskIdentity, completion: Completion):
        """Dispatch captured completion evidence through the selected manager."""
        from .config import CoordinatorConfig
        from .reconstruction import construct_manager

        manager = construct_manager(
            identity.manager,
            coordination_config=CoordinatorConfig.from_snapshot(identity.coordination),
            executor=self,
            legacy=False,
            prepare_config=lambda manager_cls, value: manager_cls.prepare_manager_config(value),
        )
        try:
            from .reservations import Reservations

            reservations = Reservations(manager)
            if reservations.is_closed(identity.task_key, identity.execution.id):
                return
            record = self.retain_completion(identity, completion, manager=manager)
            if not completion.finality or record is None:
                return
            from django.utils import timezone
            from .state import claim_completion_dispatch

            if not claim_completion_dispatch(
                CoordinatorConfig.from_snapshot(identity.coordination),
                identity,
                claimed_at=timezone.now(),
            ):
                return
            if getattr(manager, "completion_style", "legacy") == "core":
                manager.complete(completion)
            else:
                manager.handle_task_completion(self._unsaved_task(completion, identity), identity.task_key)
        except Exception:
            log.exception("Coordinator completion callback failed for task %s", identity.task_key)

    def _unsaved_task(self, completion: Completion, identity: TaskIdentity):
        """Build a genuine unsaved q2 Task for legacy completion overrides."""
        model = self._load_task_model()
        values = {
            "id": identity.execution.id,
            "name": identity.task_key,
            "success": completion.success,
            "result": completion.result,
            "started": completion.started_at,
            "stopped": completion.finished_at,
            "kwargs": {"_coordinator_identity": identity.to_mapping(), "_coordinator_attempt": completion.attempt},
        }
        allowed = {field.attname for field in model._meta.concrete_fields}
        instance = model(**{key: value for key, value in values.items() if key in allowed})
        instance._state.adding = True
        instance._state.db = None
        return instance

    def lookup(
        self, ref: ExecutionRef, *, wait_ms: int = 0
    ) -> ResultLookup:
        """Look up an execution by its q2 ID and recorded result route."""
        if ref.id is None:
            return ResultLookup(kind="missing")
        try:
            if ref.locator.get("cached"):
                recorded_cache = ref.locator.get("result_cache")
                configured_cache = self._effective_cluster_settings().get("cache", "default")
                if recorded_cache is not None and recorded_cache != configured_cache and not self.broker_factory:
                    raise AsyncConfigurationError(
                        "The recorded q2 result-cache alias differs from the configured lookup route."
                    )
                raw_task = fetch_cached(
                    ref.id, broker=self._resolve_broker(ref)
                )
            else:
                raw_task = fetch(ref.id, wait=wait_ms, cached=False)
            if raw_task is None:
                return ResultLookup(kind="missing")
            return ResultLookup(
                kind="found", completion=self.to_completion(raw_task)
            )
        except Exception as exc:
            return ResultLookup(kind="unavailable", reason=str(exc))

    def lookup_legacy_name(
        self,
        task_key: str,
        *,
        wait_ms: int = 0,
        orm_only: bool = False,
        raise_errors: bool = False,
    ) -> ResultLookup:
        """Look up a task by its legacy q2 name, optionally using ORM only."""
        try:
            if orm_only:
                raw_task = self._load_task_model().objects.filter(name=task_key).first()
            else:
                raw_task = fetch(task_key, wait=wait_ms)
            if raw_task is None:
                return ResultLookup(kind="missing")
            return ResultLookup(
                kind="found",
                completion=self.to_completion(raw_task, task_key=task_key),
            )
        except Exception as exc:
            if raise_errors:
                raise
            return ResultLookup(kind="unavailable", reason=str(exc))

    def parse_task_kwargs(self, raw_task: object) -> dict[str, Any]:
        """Parse q2's dict or serialized kwargs using legacy parser order."""
        raw_kwargs = getattr(raw_task, "kwargs", None)
        if not raw_kwargs:
            return {}
        if isinstance(raw_kwargs, Mapping):
            return dict(raw_kwargs)
        if isinstance(raw_kwargs, str):
            for parser in (json.loads, ast.literal_eval):
                try:
                    parsed_kwargs = parser(raw_kwargs)
                    if isinstance(parsed_kwargs, Mapping):
                        return dict(parsed_kwargs)
                except Exception:
                    continue
        log.debug(
            "Could not parse q2 kwargs for task %s; using legacy manager fallback",
            getattr(raw_task, "name", "unknown"),
        )
        return {}

    def extract_manager_metadata(
        self, raw_task: object
    ) -> tuple[str | None, dict[str, Any] | None]:
        """Return the legacy manager path and dict-only manager config."""
        kwargs = self.parse_task_kwargs(raw_task)
        manager_config = kwargs.get("manager_config")
        if not isinstance(manager_config, dict):
            manager_config = None
        return kwargs.get("manager_class"), manager_config

    def resume_database_completion(self, identity, attempt):
        """Resume completion using the admitted outcome and retained manager."""
        from django.utils.dateparse import parse_datetime

        from .config import CoordinatorConfig
        from .models import Execution

        alias = CoordinatorConfig.from_snapshot(identity.coordination).database_alias
        execution = Execution.objects.using(alias).filter(
            pk=identity.execution.id, current_attempt=attempt, evidence__released=True,
        ).first()
        record = execution.evidence.get("outcome") if execution else None
        if not record:
            return
        details = record["details"]
        result = details.get("value")
        if record.get("business_outcome"):
            result = BusinessOutcome(
                status=record["business_outcome"], message=details.get("message"),
                processed_count=details.get("processed_count"), total_count=details.get("total_count"),
                errors=details.get("errors"), value=result,
            )
        completion = Completion(
            task_key=identity.task_key, execution=identity.execution, attempt=attempt,
            success=record["execution_outcome"] == "success", result=result,
            finished_at=parse_datetime(record["finished_at"]), finality=True,
            finality_reason=record["reason"],
        )
        return self.dispatch_completion(self._unsaved_task(completion, identity))

    def cleanup_database_display(self, identity, status, timestamp, *, canonical_terminal, manager=None):
        """Run required external cleanup and return the manager for cache deletion."""
        if manager is None:
            from .config import CoordinatorConfig
            from .reconstruction import construct_manager

            manager = construct_manager(
                identity.manager, coordination_config=CoordinatorConfig.from_snapshot(identity.coordination),
                executor=self, legacy=False,
                prepare_config=lambda manager_cls, value: manager_cls.prepare_manager_config(value),
            )
        manager.cleanup_dashboard_data(identity.task_key)
        manager._emit_lifecycle(
            event="cleanup", task_name=identity.task_key, required=manager._requires_cleanup_lifecycle,
            status=status, timestamp=timestamp, canonical_terminal=canonical_terminal,
        )
        return manager

    def delete_database_progress_on_commit(self, manager, task_key):
        """Delete optional progress after durable cleanup has committed."""
        from django.db import transaction

        def delete():
            """Keep a cache failure from interfering with other commit callbacks."""
            try:
                manager.cache.delete(f"{manager.progress_prefix}{task_key}")
            except Exception:
                log.warning("Could not delete cached progress for database task %s", task_key, exc_info=True)

        transaction.on_commit(delete, using=manager.get_coordination_config().database_alias)

    def _dispatch_database_completion(self, manager, identity, attempt, completion, raw_task):
        """Publish admitted evidence and dispatch each independent obligation."""
        from django.db import transaction
        from django.utils.dateparse import parse_datetime

        from .database_execution import CompletionLockBusy, lock_completion_execution, update_outcome_obligation
        from .models import Execution

        alias = manager.get_coordination_config().database_alias
        execution = identity.execution.id
        matching = Execution.objects.using(alias).filter(
            pk=execution, current_attempt=attempt, evidence__released=True,
        )
        if not matching.exists():
            return

        def update(key, expected, value):
            """Advance the obligation for the matching admitted attempt."""
            return update_outcome_obligation(
                alias, execution, attempt, key, expected=expected, value=value, nowait=True,
            )

        def deferred():
            """Leave the busy execution for the next scheduled recovery pass."""
            log.info("Completion for database task %s deferred to recovery because its row is busy.", identity.task_key)
            return "deferred"

        publication_failed = False
        try:
            published = update("publication_pending", True, False)
        except CompletionLockBusy:
            return deferred()
        except Exception:
            published = False
            publication_failed = True
            log.exception("Could not publish database task %s", identity.task_key)
        try:
            with transaction.atomic(using=alias, durable=True):
                claimed = update("callback_claimed", None, True)
        except CompletionLockBusy:
            return deferred()
        if claimed:
            try:
                if manager.completion_style == "core":
                    manager.complete(replace_completion(completion, attempt=attempt, finality=True))
                else:
                    manager.handle_task_completion(raw_task, identity.task_key)
            except Exception:
                log.exception("Coordinator completion callback failed for task %s", identity.task_key)

        cleaned = False
        try:
            with transaction.atomic(using=alias):
                row = lock_completion_execution(matching)
                if row and row.evidence.get("external_cleanup_pending") in (True, "running"):
                    record = row.evidence["outcome"]
                    self.cleanup_database_display(
                        identity, record["status"], parse_datetime(record["finished_at"]),
                        canonical_terminal=True, manager=manager,
                    )
                    cleaned = update("external_cleanup_pending", row.evidence["external_cleanup_pending"], False)
                    if cleaned:
                        self.delete_database_progress_on_commit(manager, identity.task_key)
        except CompletionLockBusy:
            return deferred()
        if publication_failed:
            return "pending"
        if published or claimed or cleaned:
            return "settled"

    def dispatch_completion(
        self,
        raw_task: object,
        *,
        legacy_factory: Callable[[str | None, dict[str, Any] | None], object] | None = None,
    ) -> None:
        """Dispatch either snapshot-based core completion or a legacy raw task."""
        completion = self.to_completion(raw_task)
        task_key = completion.task_key
        kwargs = self.parse_task_kwargs(raw_task)
        identity_mapping = kwargs.get("_coordinator_identity")
        if identity_mapping is not None:
            identity = TaskIdentity.from_mapping(identity_mapping)
            from .config import CoordinatorConfig
            from .reconstruction import construct_manager
            from .state import get_identity

            if identity.task_key != task_key:
                raise AsyncConfigurationError("q2 completion task name does not match retained identity.")
            config = CoordinatorConfig.from_snapshot(identity.coordination)
            task_execution_id = completion.execution.id if completion.execution else None
            retained = get_identity(config, identity.task_key)
            if retained != identity:
                if config.database_alias and task_execution_id == identity.execution.id:
                    from .retirement import marker

                    retired = marker(config.database_alias, config.key_namespace, identity.task_key)
                    if retired and retired["id"] == identity.execution.id:
                        return
                raise AsyncConfigurationError("q2 completion identity is missing, expired, or mismatched.")
            if task_execution_id is not None and str(task_execution_id) != identity.execution.id:
                raise AsyncConfigurationError("q2 completion execution does not match retained identity.")
            attempt = kwargs.get("_coordinator_attempt")
            reservations = None
            from .reservations import Reservations

            manager = construct_manager(
                identity.manager, coordination_config=config, executor=self, legacy=False,
                prepare_config=lambda manager_cls, value: manager_cls.prepare_manager_config(value),
            )
            if config.database_alias is not None:
                return self._dispatch_database_completion(manager, identity, attempt, completion, raw_task)
            reservations = Reservations(manager)
            if reservations.is_closed(task_key, identity.execution.id):
                return
            if attempt is not None and identity.execution.locator.get("lease_managed"):
                if not reservations.accepts_result(task_key, attempt):
                    return
            completion = self.finalize_completion(completion, identity=identity, raw_task=raw_task)
            record = self.retain_completion(identity, completion, manager=manager)
            if not completion.finality:
                if reservations is not None and completion.success is False:
                    reservations.allow_retry(task_key, attempt)
                return
            if record is None:
                return
            from django.utils import timezone
            from .state import claim_completion_dispatch

            if not claim_completion_dispatch(config, identity, claimed_at=timezone.now()):
                return
            manager = construct_manager(
                identity.manager,
                coordination_config=config,
                executor=self,
                legacy=False,
                prepare_config=lambda manager_cls, value: manager_cls.prepare_manager_config(value),
            )
            completion_style = getattr(manager, "completion_style", "legacy")
            if completion_style == "core":
                manager.complete(replace_completion(completion, task_key=identity.task_key))
            else:
                manager.handle_task_completion(raw_task, identity.task_key)
            return
        snapshot = kwargs.get("_coordinator_config")
        if isinstance(snapshot, dict):
            from .config import CoordinatorConfig
            from .reconstruction import construct_manager
            from .types import ManagerSpec

            manager_path = kwargs.get("manager_class")
            manager_config = kwargs.get("manager_config")
            config = CoordinatorConfig.from_snapshot(snapshot)
            manager = construct_manager(
                ManagerSpec(class_path=manager_path, config=manager_config),
                coordination_config=config,
                executor=self,
                legacy=True,
                fallback_class_path="task_coordinator.manager.TaskCoordinator",
                prepare_config=lambda manager_cls, value: manager_cls.prepare_manager_config(value)
                if hasattr(manager_cls, "prepare_manager_config")
                else value,
            )
        else:
            manager_path, manager_config = self.extract_manager_metadata(raw_task)
            if legacy_factory is None:
                from .config import CoordinatorConfig
                from .reconstruction import construct_manager
                from .types import ManagerSpec

                manager = construct_manager(
                    ManagerSpec(class_path=manager_path, config=manager_config),
                    coordination_config=CoordinatorConfig(),
                    executor=self,
                    legacy=True,
                    fallback_class_path="task_coordinator.manager.TaskCoordinator",
                )
            else:
                manager = legacy_factory(manager_path, manager_config)

        completion_style = getattr(manager, "completion_style", "legacy")
        if completion_style == "core":
            manager.complete(self.to_completion(raw_task, task_key=task_key))
        else:
            manager.handle_task_completion(raw_task, task_key)


    def probe(self, *, timeout_ms: int | None = None) -> bool:
        """Run a q2 task/result probe; synchronous mode may execute it inline."""
        if timeout_ms is None:
            timeout_ms = self.probe_timeout_ms
        task_model_class = None
        task_name = f"q2_probe_{uuid.uuid4().hex}"
        task_id = None

        def cleanup() -> bool:
            success = True
            try:
                task_model_class.objects.filter(name=task_name).delete()
            except Exception as exc:
                log.warning("Could not delete probe ORM record %s: %s", task_name, exc)
                success = False
            try:
                if not self.cluster_settings.get("orm"):
                    delete_cached(task_name)
            except Exception as exc:
                log.warning("Could not delete cached probe %s: %s", task_name, exc)
                success = False
            return success

        try:
            task_model_class = self._load_task_model()
            task_id = async_task(
                "math.floor", 1, group="qcluster_testing", task_name=task_name
            )
            start = time.perf_counter()
            log.debug("Enqueued q2 probe %s with ID %s", task_name, task_id)
            while (time.perf_counter() - start) * 1000 < timeout_ms:
                task = fetch(task_id, wait=0)
                if task:
                    return getattr(task, "success", False)
                time.sleep(0.02)
            log.warning("Q cluster probe %s timed out after %s ms", task_name, timeout_ms)
            return False
        except Exception as exc:
            log.error("qcluster appears to not be running: %s", exc)
            return False
        finally:
            if task_id and not cleanup():
                log.warning("Could not clean up q2 probe %s", task_name)

    @staticmethod
    def is_available() -> bool:
        """Return false quietly when Django or q2 is unavailable or unready."""
        try:
            return (
                getattr(settings, "configured", False)
                and apps.ready
                and importlib.util.find_spec("django_q") is not None
                and apps.is_installed("django_q")
            )
        except (AppRegistryNotReady, ImportError, ValueError):
            return False


def task_completion_hook(raw_task: object) -> None:
    """Internal q2 hook for jobs submitted through the coordinator API."""
    Q2Adapter().dispatch_completion(raw_task)
