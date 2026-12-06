"""Explicit coordination configuration and versioned snapshots."""

from dataclasses import asdict, dataclass
from os import environ
from typing import Any, Mapping

from django.conf import settings

from .exceptions import AsyncConfigurationError


DATABASE_TIMING_DEFAULTS = {
    "QUEUE_WAIT": 3600,
    "DELIVERY_WINDOW": 7200,
    "LEASE_DURATION": 120,
    "RETRY_ATTEMPTS": 2,
    "RETRY_WINDOW": 900,
    "UNRESOLVED_LIMIT": 900,
    "RECOVERY_INTERVAL": 300,
    "RESOURCE_INIT_WAIT": 2,
}


def database_timing(queue_wait=3600):
    """Resolve database timing overrides and validate the resulting policy."""
    configured = getattr(settings, "TASK_COORDINATOR_TIMING", {})
    if not isinstance(configured, Mapping) or configured.keys() - DATABASE_TIMING_DEFAULTS.keys():
        raise AsyncConfigurationError("TASK_COORDINATOR_TIMING must contain only supported timing settings.")
    timing = {**DATABASE_TIMING_DEFAULTS, "QUEUE_WAIT": queue_wait, **configured}
    for name, value in timing.items():
        minimum = 3 if name == "LEASE_DURATION" else 1
        if type(value) is not int or value < minimum:
            raise AsyncConfigurationError(f"{name} must be an integer of at least {minimum}.")
    minimum_window = timing["QUEUE_WAIT"] + timing["RETRY_WINDOW"]
    if "DELIVERY_WINDOW" not in configured:
        timing["DELIVERY_WINDOW"] = max(timing["DELIVERY_WINDOW"], minimum_window)
    if timing["DELIVERY_WINDOW"] < minimum_window:
        raise AsyncConfigurationError("DELIVERY_WINDOW must cover QUEUE_WAIT plus RETRY_WINDOW.")
    return timing


def is_orm_route(cluster):
    """Recognize q2's built-in ORM route in broker precedence order."""
    return bool(cluster.get("orm") and not (
        cluster.get("broker_class") or cluster.get("iron_mq") or isinstance(cluster.get("sqs"), dict)
    ))


def q2_cluster_for_queue(cluster, queue=None):
    """Resolve the effective worker settings for a named q2 queue."""
    queue = queue or environ.get("Q_CLUSTER_NAME")
    alternatives = cluster.get("ALT_CLUSTERS", {})
    override = alternatives.get(queue, {}) if isinstance(alternatives, Mapping) else {}
    return {**cluster, **override} if isinstance(override, Mapping) else cluster


def validate_orm_timing(cluster, *, timeout=None):
    """Keep q2 redelivery and attempt limits compatible with coordinator claims."""
    if not isinstance(cluster, Mapping):
        raise AsyncConfigurationError("Q_CLUSTER must be a mapping.")
    if not is_orm_route(cluster):
        return
    timeout = cluster.get("timeout", 60) if timeout is None else timeout
    retry = cluster.get("retry", 60)
    if type(timeout) is not int or type(retry) is not int or not 0 < timeout < retry:
        raise AsyncConfigurationError("q2 ORM retry must be strictly greater than its positive timeout.")
    if cluster.get("max_attempts", 0) != 0:
        raise AsyncConfigurationError("q2 ORM max_attempts must be zero for database coordination.")


@dataclass(frozen=True, kw_only=True)
class CoordinatorConfig:
    """Resolved configuration needed by the coordinator in one process."""

    enabled: bool = False
    cache_name: str = "default"
    key_namespace: str = "task_coordinator"
    key_prefixes: dict[str, str] | None = None
    conflict_ttl: int = 3600
    progress_ttl: int = 7200
    cleanup_grace_period: int = 86400
    max_task_duration: int | None = 3600
    terminal_result_ttl: int = 86400
    terminal_result_max_bytes: int = 16384
    database_alias: str | None = None

    def resolved_key_prefixes(self) -> dict[str, str]:
        """Return the effective cache-key prefixes, including legacy defaults."""
        defaults = {
            "active_prefix": f"{self.key_namespace}:async:active_tasks",
            "conflict_prefix": f"{self.key_namespace}:async:conflict:",
            "conflict_model_prefix": f"{self.key_namespace}:conflict:model:",
            "progress_prefix": f"{self.key_namespace}:async:progress:",
        }
        if self.key_prefixes is not None:
            defaults.update(self.key_prefixes)
        return defaults

    def to_snapshot(self) -> dict[str, Any]:
        """Return a versioned primitive mapping for worker reconstruction."""
        values = asdict(self)
        if self.database_alias is None:
            values.pop("database_alias")
        values["key_prefixes"] = self.resolved_key_prefixes()
        return {"version": 1, **values}

    @classmethod
    def from_snapshot(cls, mapping: Mapping[str, Any]) -> "CoordinatorConfig":
        """Recreate configuration from a version-1 snapshot."""
        if mapping.get("version") != 1:
            raise ValueError("Unsupported coordinator configuration snapshot version")
        fields = {
            "enabled",
            "cache_name",
            "key_namespace",
            "key_prefixes",
            "conflict_ttl",
            "progress_ttl",
            "cleanup_grace_period",
            "max_task_duration",
            "terminal_result_ttl",
            "terminal_result_max_bytes",
            "database_alias",
        }
        values = {key: mapping[key] for key in fields if key in mapping}
        # Version-1 records that omit the namespace predate the standalone default.
        values.setdefault("key_namespace", "powercrud")
        return cls(**values)


DEFAULT_COORDINATOR_CONFIG = CoordinatorConfig()
