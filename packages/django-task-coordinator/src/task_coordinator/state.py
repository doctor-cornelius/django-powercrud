"""Read durable task identity and construct terminal outcome snapshots."""

from datetime import datetime, timedelta, timezone
from typing import Any

from .config import CoordinatorConfig
from .types import (
    BusinessOutcome,
    Completion,
    ExecutionRef,
    ManagerSpec,
    TaskIdentity,
    bounded_business_payload,
)


def retired_key(config: CoordinatorConfig, task_key: str) -> str:
    """Return the compact permanent marker for an expired single-use task key."""
    return f"{config.key_namespace}:async:task:{task_key}:retired"


def get_cleanup_identity(config: CoordinatorConfig, task_key: str) -> TaskIdentity | None:
    """Read an unretired identity even after its public result expires."""
    if config.database_alias is None:
        return None
    from .database_execution import read_execution_identity

    identity = read_execution_identity(config.database_alias, config.key_namespace, task_key)
    if identity is not None:
        retained = CoordinatorConfig.from_snapshot(identity.coordination)
        if (retained.database_alias, retained.key_namespace, identity.task_key) != (
            config.database_alias, config.key_namespace, task_key,
        ):
            raise ValueError("Stored task identity differs from the configured coordinator location")
    return identity


def get_identity(config: CoordinatorConfig, task_key: str) -> TaskIdentity | None:
    """Read identity retained by the coordinator database."""
    return get_cleanup_identity(config, task_key)


def _aware(value: datetime) -> datetime:
    """Normalize a naive q2 timestamp to UTC without changing aware values."""
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def terminal_snapshot(
    config: CoordinatorConfig,
    identity: TaskIdentity,
    completion: Completion,
    *,
    status: str | None = None,
    observed_at: datetime | None = None,
    for_cleanup: bool = False,
) -> dict[str, Any] | None:
    """Construct the bounded terminal observation without changing retained state."""
    if completion.execution and completion.execution.id != identity.execution.id:
        raise ValueError("Completion execution does not match retained identity")
    if completion.finality is not True:
        return None
    finished_at = _aware(completion.finished_at or observed_at or datetime.now(timezone.utc))
    ttl = config.terminal_result_ttl
    if isinstance(ttl, bool) or not isinstance(ttl, int) or ttl <= 0:
        raise ValueError("terminal_result_ttl must be a positive integer")
    if isinstance(config.terminal_result_max_bytes, bool) or not isinstance(config.terminal_result_max_bytes, int) or config.terminal_result_max_bytes < 1024:
        raise ValueError("terminal_result_max_bytes must be an integer of at least 1024")
    expires_at = finished_at + timedelta(seconds=ttl)
    if not for_cleanup and expires_at <= datetime.now(timezone.utc):
        return None
    result = completion.result
    business = result if isinstance(result, BusinessOutcome) else None
    if status is None:
        if business is not None:
            status = "success" if business.status == "success" else "failed"
        elif completion.success is True:
            status = "success"
        elif completion.success is False:
            status = "failed"
        else:
            status = "unknown"
    payload, truncated, unrepresentable = bounded_business_payload(
        business, result=None if business else result,
        max_bytes=config.terminal_result_max_bytes,
    )
    return {
        "version": 2,
        "task_key": identity.task_key,
        "execution_id": identity.execution.id,
        "execution_outcome": "success" if completion.success is True else "failed" if completion.success is False else "unknown",
        "business_outcome": business.status if business else None,
        "status": status,
        "reason": completion.finality_reason,
        "finished_at": finished_at,
        "expires_at": expires_at,
        "details": payload,
        "truncated": truncated,
        "unrepresentable": unrepresentable,
    }


def attach_execution(
    *,
    task_key: str,
    manager: ManagerSpec,
    coordination: dict[str, Any],
    execution: ExecutionRef,
) -> TaskIdentity:
    """Build the complete identity after q2 assigns its execution reference."""
    if not execution.id:
        raise ValueError("Cannot attach a missing q2 execution identifier")
    return TaskIdentity(task_key, manager, dict(coordination), execution)
