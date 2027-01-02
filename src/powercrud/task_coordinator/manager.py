import json
import inspect
import logging
import uuid
from collections.abc import Mapping
from typing import Any, Callable, Hashable, Optional

from django.apps import apps
from django.conf import settings
from django.core.cache import InvalidCacheBackendError, caches
from django.core.exceptions import ImproperlyConfigured
from django.utils import timezone

from .config import CoordinatorConfig
from .exceptions import AsyncConfigurationError, AsyncDisabledError, SubmissionRejected, SubmissionUncertain
from .lifecycle import rollback_reason
from .q2 import Q2Adapter
from .reconstruction import current_binding
from .types import Completion, ManagerSpec, TaskCall, TaskIdentity
from .state import (
    get_cleanup_identity,
    get_identity as read_task_identity,
    terminal_snapshot,
)

log = logging.getLogger(__name__)


def _same_json_value(original, decoded):
    """Compare JSON values without allowing type-changing Python equality."""
    if type(original) is not type(decoded):
        return False
    if isinstance(original, dict):
        return original.keys() == decoded.keys() and all(
            type(key) is str and _same_json_value(value, decoded[key])
            for key, value in original.items()
        )
    if isinstance(original, list):
        return len(original) == len(decoded) and all(
            _same_json_value(left, right) for left, right in zip(original, decoded)
        )
    return original == decoded


class TaskCoordinator:
    """Coordinate task keys, shared cache state, progress, and lifecycle events."""

    class STATUSES:
        """Choices for async task statuses"""

        PENDING = "pending"
        IN_PROGRESS = "in_progress"
        SUCCESS = "success"
        FAILED = "failed"
        UNKNOWN = "unknown"

    completion_style = "core"
    _requires_cleanup_lifecycle = False

    def __init__(self, *, coordination_config=None, executor=None):
        """Create a manager using explicit or factory-bound coordination data."""
        binding = current_binding()
        config = coordination_config if coordination_config is not None else binding.config if binding else None
        if config is None:
            raise ImproperlyConfigured(
                "TaskCoordinator requires an explicit CoordinatorConfig."
            )
        if not isinstance(config, CoordinatorConfig):
            raise AsyncConfigurationError(
                "Coordinator configuration must be a CoordinatorConfig instance."
            )
        self._coordination_config = config
        self._factory_manager_config = None
        self._q2_adapter = (
            executor
            if executor is not None
            else binding.executor
            if binding and binding.executor is not None
            else Q2Adapter()
        )
        self.cache_name = self.get_cache_name()
        self._require_nonempty_string(self.cache_name, "CACHE_NAME")
        self._require_nonempty_string(config.key_namespace, "Coordinator key namespace")
        if config.key_prefixes is not None and not isinstance(config.key_prefixes, Mapping):
            raise AsyncConfigurationError("Coordinator key_prefixes must be a mapping when defined.")
        if config.key_prefixes is not None:
            unknown_prefixes = set(config.key_prefixes) - {
                "conflict_model_prefix",
                "progress_prefix",
            }
            if unknown_prefixes:
                raise AsyncConfigurationError("Coordinator key_prefixes contains an unknown prefix name.")
        prefixes = config.resolved_key_prefixes()
        for prefix_name, prefix_value in prefixes.items():
            self._require_nonempty_string(prefix_value, f"Coordinator {prefix_name}")
        self.cache = self.get_cache()
        self._qcluster_settings_override = None
        self.conflict_ttl = config.conflict_ttl
        self.progress_ttl = config.progress_ttl
        if isinstance(config.terminal_result_ttl, bool) or not isinstance(config.terminal_result_ttl, int) or config.terminal_result_ttl <= 0:
            raise AsyncConfigurationError("TERMINAL_RESULT_TTL must be a positive integer.")
        if isinstance(config.terminal_result_max_bytes, bool) or not isinstance(config.terminal_result_max_bytes, int) or config.terminal_result_max_bytes < 1024:
            raise AsyncConfigurationError("TERMINAL_RESULT_MAX_BYTES must be an integer of at least 1024.")
        self.conflict_model_prefix = prefixes["conflict_model_prefix"]
        self.progress_prefix = prefixes["progress_prefix"]

    def get_coordination_config(self):
        """Export the effective coordinator settings after manager overrides."""
        return CoordinatorConfig(
            enabled=self._coordination_config.enabled,
            cache_name=self.cache_name,
            key_namespace=self._coordination_config.key_namespace,
            key_prefixes={
                "conflict_model_prefix": self.conflict_model_prefix,
                "progress_prefix": self.progress_prefix,
            },
            conflict_ttl=self.conflict_ttl,
            progress_ttl=self.progress_ttl,
            terminal_result_ttl=self._coordination_config.terminal_result_ttl,
            terminal_result_max_bytes=self._coordination_config.terminal_result_max_bytes,
            database_alias=self._coordination_config.database_alias,
        )

    def _async_launch_enabled(self):
        """Return the configured permission for this coordinator to launch work."""
        return self._coordination_config.enabled

    @classmethod
    def prepare_manager_config(cls, config):
        """Return application config unchanged for ordinary coordinator managers."""
        return config

    def export_manager_config(self):
        """Return the application config retained by the construction factory."""
        return self._factory_manager_config

    def get_manager_spec(self) -> ManagerSpec:
        """Validate and describe this initialized manager for worker reconstruction."""
        manager_config = self.export_manager_config()
        manager_path = f"{type(self).__module__}.{type(self).__qualname__}"
        completion_style = self.completion_style
        if not isinstance(completion_style, str) or completion_style not in {
            "core",
            "legacy",
        }:
            raise AsyncConfigurationError(
                "The selected manager completion_style must be 'core' or 'legacy'."
            )
        try:
            from .reconstruction import import_string

            if import_string(manager_path) is not type(self):
                raise AsyncConfigurationError(
                    "The selected manager class path does not resolve to the initialized manager class."
                )
            try:
                restored_config = json.loads(json.dumps(manager_config, allow_nan=False))
            except (TypeError, ValueError) as exc:
                raise AsyncConfigurationError("Manager configuration must be JSON-safe.") from exc
            if not _same_json_value(manager_config, restored_config):
                raise AsyncConfigurationError("Manager configuration must survive a JSON round trip unchanged.")
            signature = inspect.signature(type(self).__init__)
            config_parameter = signature.parameters.get("config")
            accepts_config = (
                config_parameter is not None
                and config_parameter.kind != inspect.Parameter.POSITIONAL_ONLY
            ) or any(
                parameter.kind == inspect.Parameter.VAR_KEYWORD
                for parameter in signature.parameters.values()
            )
            if manager_config is not None and not accepts_config:
                raise AsyncConfigurationError(
                    "The selected manager exports configuration but its constructor cannot accept config."
                )
            unresolved = [
                parameter.name
                for parameter in signature.parameters.values()
                if parameter.name != "self"
                and parameter.kind
                not in {
                    inspect.Parameter.VAR_POSITIONAL,
                    inspect.Parameter.VAR_KEYWORD,
                }
                and parameter.default is inspect.Parameter.empty
                and not (parameter.name == "config" and manager_config is not None and accepts_config)
            ]
            if unresolved:
                raise AsyncConfigurationError(
                    "The selected manager cannot be reconstructed without required constructor arguments: "
                    + ", ".join(unresolved)
                    + "."
                )
        except AsyncConfigurationError:
            raise
        except Exception as exc:
            raise AsyncConfigurationError(
                "The selected manager identity/configuration cannot cross the q2 serialization boundary."
            ) from exc
        return ManagerSpec(manager_path, manager_config, completion_style)

    def get_task_identity(self, task_key: str) -> TaskIdentity | None:
        """Read task identity from this manager's coordinator database."""
        if self._coordination_config.database_alias is None:
            return None
        return read_task_identity(self.get_coordination_config(), task_key)

    def reconstruct_task_manager(self, task_key: str, *, for_cleanup: bool = False):
        """Reconstruct the retained manager while keeping lookup location bound."""
        if self._coordination_config.database_alias is None:
            return None, None
        identity = (
            get_cleanup_identity(self.get_coordination_config(), task_key)
            if for_cleanup else self.get_task_identity(task_key)
        )
        if identity is None:
            return None, None
        config = CoordinatorConfig.from_snapshot(identity.coordination)
        if (config.cache_name, config.key_namespace) != (
            self.cache_name,
            self._coordination_config.key_namespace,
        ):
            raise AsyncConfigurationError("Retained identity does not match the selected coordination location.")
        from .reconstruction import construct_manager

        manager = construct_manager(
            identity.manager,
            coordination_config=config,
            executor=self._q2_adapter,
            legacy=False,
            prepare_config=lambda manager_cls, value: manager_cls.prepare_manager_config(value),
        )
        return identity, manager

    @property
    def qcluster_settings(self):
        """Expose q2 settings lazily for legacy manager consumers."""
        if self._qcluster_settings_override is not None:
            return self._qcluster_settings_override
        return self._q2_adapter.cluster_settings

    @qcluster_settings.setter
    def qcluster_settings(self, value):
        """Preserve legacy assignment while keeping the adapter authoritative."""
        self._qcluster_settings_override = value
        self._q2_adapter.cluster_settings = value

    def _current_timestamp(self):
        """Return a timezone-aware timestamp for lifecycle events."""
        return timezone.now()

    def _serialise_json(self, value: Any) -> Any:
        try:
            json.dumps(value)
            return value
        except Exception:
            if isinstance(value, dict):
                return {str(k): self._serialise_json(v) for k, v in value.items()}
            if isinstance(value, (list, tuple, set)):
                return [self._serialise_json(v) for v in value]
            return str(value)

    def _emit_lifecycle(self, event: str, task_name: str, *, required: bool = False, **payload) -> None:
        """Safely invoke async_task_lifecycle with a normalised payload."""
        data = {
            "status": payload.pop("status", None),
            "message": payload.pop("message", None),
            "progress_payload": payload.pop("progress_payload", None),
            "user": payload.pop("user", None),
            "affected_objects": payload.pop("affected_objects", None),
            "task_kwargs": self._serialise_json(payload.pop("task_kwargs", None)),
            "task_args": self._serialise_json(payload.pop("task_args", None)),
            "result": payload.pop("result", None),
            "timestamp": payload.pop("timestamp", None) or self._current_timestamp(),
            "extra": payload.pop("extra", None),
        }
        data.update(payload)
        try:
            self.async_task_lifecycle(event=event, task_name=task_name, **data)
        except Exception as exc:
            if required:
                raise
            log.warning(f"async_task_lifecycle error for {event} on {task_name}: {exc}")

    # =============================================================================
    # System Detection
    # =============================================================================

    def validate_async_qcluster(self, timeout_ms: Optional[int] = None) -> bool:
        """Run a q2 task/result probe without claiming separate worker delivery.

        Args:
            timeout_ms: Maximum time in milliseconds to wait for the probe task.

        Returns:
            bool: True if the q2 probe completes, otherwise False.

        Notes:
            Uses a unique group/name to avoid collisions and attempts cleanup of
            Task rows and cached entries afterwards. Synchronous q2 configuration
            may execute inline, so success does not prove a separate worker is live.
        """
        self._q2_adapter.cluster_settings = self.qcluster_settings
        return self._q2_adapter.probe(timeout_ms=timeout_ms)

    # cache helpers

    def get_cache_name(self) -> str:
        """Return the cache alias to use for async features.

        Returns:
            str: The configured coordinator cache alias.
        """
        return self._coordination_config.cache_name

    def get_cache(self):
        """Return the configured Django cache instance.

        Returns:
            BaseCache | None: Cache specified by get_cache_name(), or None if missing.
        """
        if not getattr(settings, "configured", False):
            return None
        cache_name = self.get_cache_name()
        try:
            return caches[cache_name]
        except (KeyError, InvalidCacheBackendError):
            return None


    @staticmethod
    def _require_nonempty_string(value, label):
        """Require a string cache/key setting without changing its spelling."""
        if not isinstance(value, str) or not value.strip():
            raise AsyncConfigurationError(f"{label} must be a non-empty string.")

    @staticmethod
    def _validate_lifetime(name, value, *, optional=False):
        """Retain documented zero/None values while rejecting invalid lifetimes."""
        if optional and value is None:
            return
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise AsyncConfigurationError(
                f"{name} must be a non-negative integer"
                + (" or None" if optional else "")
                + "."
            )

    def validate_async_configuration(self, *, call=None, options=None):
        """Validate explicit-use prerequisites without probing a worker or cache."""
        if not getattr(settings, "configured", False):
            raise AsyncConfigurationError(
                "Django settings are not configured; configure Django before using async tasks."
            )
        if not apps.ready:
            raise AsyncConfigurationError(
                "Django's app registry is not ready; call django.setup() before using async tasks."
            )

        enabled = self._async_launch_enabled()
        if not isinstance(enabled, bool):
            raise AsyncConfigurationError("Coordinator enabled must be a boolean value.")
        if not enabled:
            raise AsyncDisabledError(
                "Async task launches are disabled; set CoordinatorConfig(enabled=True)."
            )

        self._require_nonempty_string(self.cache_name, "CACHE_NAME")
        self._require_nonempty_string(
            self._coordination_config.key_namespace, "Coordinator key namespace"
        )
        for prefix_name in (
            "conflict_model_prefix",
            "progress_prefix",
        ):
            self._require_nonempty_string(
                getattr(self, prefix_name), f"Coordinator {prefix_name}"
            )
        self._validate_lifetime("PROGRESS_TTL", self.progress_ttl, optional=True)
        from django.db import connections

        from .checks import validate_database_settings
        from .config import database_timing

        alias = self._coordination_config.database_alias
        if not isinstance(alias, str) or not alias or alias != getattr(settings, "TASK_COORDINATOR_DATABASE_ALIAS", None) or alias not in connections:
            raise AsyncConfigurationError("Background coordination requires a configured TASK_COORDINATOR_DATABASE_ALIAS.")
        validate_database_settings(connections[alias])
        database_timing(self.conflict_ttl)
        if isinstance(self._coordination_config.terminal_result_max_bytes, bool) or not isinstance(self._coordination_config.terminal_result_max_bytes, int) or self._coordination_config.terminal_result_max_bytes < 1024:
            raise AsyncConfigurationError("TERMINAL_RESULT_MAX_BYTES must be an integer of at least 1024.")

        if call is not None:
            self._validate_launch_call(call)
        self._q2_adapter.validate_configuration(call=call, options=options)


    def _validate_launch_call(self, call):
        """Validate launch-owned identifiers before cache reservations occur."""
        self._require_nonempty_string(call.task_key, "Async task key")
        conflict_ids = call.conflict_ids
        if conflict_ids is None:
            return
        if not isinstance(conflict_ids, Mapping):
            raise AsyncConfigurationError("Conflict resources must be a mapping of model labels to primary keys.")
        for model_label, identifiers in conflict_ids.items():
            self._require_nonempty_string(model_label, "Conflict resource model label")
            try:
                iterator = iter(identifiers)
            except TypeError as exc:
                raise AsyncConfigurationError(
                    f"Conflict resource IDs for '{model_label}' must be iterable."
                ) from exc
            for identifier in iterator:
                if identifier is None:
                    raise AsyncConfigurationError(
                        f"Conflict resource IDs for '{model_label}' cannot contain None."
                    )
                try:
                    hash(identifier)
                except TypeError as exc:
                    raise AsyncConfigurationError(
                        f"Conflict resource IDs for '{model_label}' must be hashable."
                    ) from exc


    def validate_async_cache(self):
        """Check basic cache connectivity for async features.

        Returns:
            bool: True when set/get/delete operations succeed; False otherwise.
        """
        try:
            cache = self.get_cache()
            # Test cache connectivity
            cache.set("powercrud_test", "test", 1)
            cache.get("powercrud_test")
            cache.delete("powercrud_test")
            return True
        except Exception as e:
            log.warning(f"Async cache validation failed: {e}")
            return False

    def validate_async_system(self) -> bool:
        """Check database readiness and probe the queue without requiring progress."""
        from .database_execution import validate_database_alias

        try:
            self.validate_async_configuration()
            validate_database_alias(self.get_coordination_config().database_alias)
        except Exception:
            log.exception("Background coordination is unavailable")
            return False
        return self.validate_async_qcluster()

    # =============================================================================
    # Task Management Functions
    # =============================================================================

    def generate_task_name(self) -> str:
        """Generate a unique task identifier.

        Returns:
            str: Random UUID4 string.
        """
        return str(uuid.uuid4())

    def launch(
        self,
        func: Callable,
        *args,
        worker_kwargs=None,
        task_key=None,
        conflict_ids=None,
        user=None,
        affected_objects=None,
        display_title=None,
        execution_options=None,
        safe_replay=False,
    ) -> str:
        """Launch a job through the reusable coordinator API."""
        if worker_kwargs is not None and not isinstance(worker_kwargs, Mapping):
            raise AsyncConfigurationError("worker_kwargs must be a mapping when supplied.")
        if execution_options is not None and not isinstance(execution_options, Mapping):
            raise AsyncConfigurationError("execution_options must be a mapping when supplied.")
        task_name = task_key if task_key is not None else self.generate_task_name()
        manager_spec = self.get_manager_spec()
        manager_config = manager_spec.config
        manager_path = manager_spec.class_path
        worker_args = tuple(args)
        kwargs = dict(worker_kwargs or {})
        metadata = {
            "task_key": task_name,
            "manager_class": manager_path,
            "manager_config": manager_config,
            "_coordinator_config": self.get_coordination_config().to_snapshot(),
        }
        for key, value in metadata.items():
            if key in kwargs and kwargs[key] != value:
                raise AsyncConfigurationError(f"worker_kwargs contains conflicting reserved value: {key}")
            kwargs.setdefault(key, value)
        spec = manager_spec
        options = dict(execution_options or {})
        options.setdefault("hook", "powercrud.task_coordinator.q2.task_completion_hook")
        return self._launch(
            TaskCall(
                func=func,
                args=worker_args,
                kwargs=kwargs,
                task_key=task_name,
                conflict_ids=conflict_ids,
                user=user,
                affected_objects=affected_objects,
                display_title=display_title,
                safe_replay=safe_replay,
                manager=spec,
                coordination=metadata["_coordinator_config"],
                execution_options=options,
            ),
            options=options,
        )

    def _launch(self, call: TaskCall, *, options=None, pending_id=None) -> str:
        """Reserve, initialize, submit, register, and announce one task."""
        options = dict(options or call.execution_options)
        if type(call.safe_replay) is not bool:
            raise AsyncConfigurationError("safe_replay must be a boolean.")
        self.validate_async_configuration(call=call, options=options)
        return self._launch_database(call, options, pending_id=pending_id)

    def _launch_database(self, call, options, *, pending_id=None):
        """Reserve a standalone call and bind the exact identity before q2 enqueue."""
        from .config import database_timing
        from .database_execution import prepare_execution, validate_database_alias
        from .database_resources import resource_key
        from .types import TaskIdentity

        config = self.get_coordination_config()
        timing = database_timing(config.conflict_ttl)
        alias = config.database_alias
        validate_database_alias(alias)
        if call.subject is not None:
            self.validate_guarded_callable(call.func, call.args, call.kwargs, alias)
        keys = {
            resource_key(self.conflict_model_prefix, model, pk)
            for model, ids in (call.conflict_ids or {}).items()
            for pk in ids
        }

        execution_id = None

        def prepare(identity):
            """Commit identity and the complete resource set in one transaction."""
            nonlocal execution_id
            execution_id = identity.execution.id
            execution = prepare_execution(
                alias, namespace=config.key_namespace, identity=identity, keys=keys,
                pending_id=pending_id, timing=timing,
            )
            self._emit_lifecycle(
                event="create",
                task_name=call.task_key,
                status=self.STATUSES.PENDING,
                message="Preparing background task",
                user=call.user,
                affected_objects=call.affected_objects,
                django_q2_task_id=identity.execution.id,
                **({"display_title": call.display_title} if call.display_title is not None else {}),
                task_kwargs=dict(call.kwargs),
                task_args=list(call.args),
            )
            return TaskIdentity.from_mapping(execution.identity)

        try:
            self._q2_adapter.submit(call, options=options, prepare_delivery=prepare)
        except (SubmissionRejected, SubmissionUncertain) as exc:
            from .database_execution import record_submission_issue, settle_submission

            issue = "rejected" if isinstance(exc, SubmissionRejected) else "uncertain"
            try:
                admitted = record_submission_issue(
                    alias, config.key_namespace, call.task_key, issue,
                    execution_id=execution_id, pending_id=pending_id,
                )
                settle_submission(alias, config.key_namespace, call.task_key, execution_id,
                                  "uncertain" if admitted else issue)
                if admitted:
                    return call.task_key
            except Exception:
                log.exception("Could not retain submission outcome for %s", call.task_key)
            raise
        return call.task_key

    def validate_guarded_callable(self, func, args, kwargs, alias):
        """Reject callables without an enforced database write path in this namespace."""
        raise AsyncConfigurationError("This background bulk operation requires a supported managed writer.")

    def get_task_status(self, task_name: str) -> Optional[str]:
        """Return authoritative status for the retained coordinator execution."""
        observation = self.get_task_observation(task_name, cache_only=False, wait_ms=300)
        return observation["status"]

    def get_task_status_nowait(self, task_name: str) -> Optional[str]:
        """Return the current coordinator status without waiting for completion."""
        return self.get_task_observation(task_name, cache_only=False)["status"]

    def is_task_complete(self, task_name: str) -> bool:
        """Report whether the coordinator recorded success or failure."""
        task_status = self.get_task_status_nowait(task_name)
        if task_status in [
            self.STATUSES.SUCCESS,
            self.STATUSES.FAILED,
        ]:
            return True
        return False  # covers ['not found', 'in_progress', 'pending']

    def get_task_status_cache_only(self, task_name: str) -> str:
        """Return coordinator status without looking up the q2 result."""
        return self.get_task_observation(task_name, cache_only=True)["status"]

    def is_task_complete_cache_only(self, task_name: str) -> bool:
        """Return the durable terminal decision without looking up the q2 result."""
        return self.get_task_observation(task_name, cache_only=True)["terminal"]

    def request_task_stop(self, identity, execution, attempt):
        """Request a stop for a retained, supported execution and exact target."""
        task_key = identity.task_key
        retained, manager = self.reconstruct_task_manager(task_key)
        if execution != identity.execution.id or retained != identity or not self._supports_stop(identity):
            return "stale"
        alias = manager.get_coordination_config().database_alias
        from .database_execution import request_stop

        disposition = request_stop(alias, execution, attempt)
        return "accepted" if disposition in {"accepted", "cancelled"} else "stale"

    @staticmethod
    def _supports_stop(identity):
        """Use trusted launch metadata to recognise covered PowerCRUD writes."""
        locator = identity.execution.locator
        return (
            locator.get("lease_managed") is True
            and locator.get("supports_rollback_evidence") is True
            and (locator.get("subject") or {}).get("operation") in {"update", "delete"}
        )

    def get_task_observation(self, task_key: str, *, cache_only: bool = True, wait_ms: int = 0, expected_identity=...):
        """Return the canonical terminal-first observation for one task."""
        base = {
            "status": self.STATUSES.UNKNOWN,
            "terminal": False,
            "reason": "identity_missing_or_expired",
            "progress": None,
            "message": None,
            "execution_outcome": None,
            "business_outcome": None,
            "details": None,
            "finished_at": None,
            "expires_at": None,
        }
        try:
            identity = self.get_task_identity(task_key)
            if expected_identity is not ... and identity != expected_identity:
                return base
        except Exception as exc:
            log.warning("Could not read task %s identity: %s", task_key, exc)
            base["reason"] = "identity_invalid_or_unavailable"
            return base
        if self._coordination_config.database_alias is None:
            return base
        if identity is not None:
            return self._observe_database_task(identity, base)
        from .models import PendingAccess
        from .retirement import marker

        retired = marker(self._coordination_config.database_alias, self._coordination_config.key_namespace, task_key)
        if retired is not None and expected_identity is ...:
            return {**base, **retired["evidence"], "terminal": True, "reason": "retired"}

        pending = PendingAccess.objects.using(self._coordination_config.database_alias).filter(
            namespace=self._coordination_config.key_namespace, task_key=task_key,
        ).first()
        if pending is not None:
            if pending.submission_issue == "rejected":
                return {**base, "status": self.STATUSES.FAILED, "terminal": True, "reason": "submission_rejected"}
            if pending.submission_issue == "uncertain":
                return {**base, "reason": "submission_uncertain"}
            return {**base, "status": self.STATUSES.PENDING, "reason": None}
        return base

    def _observe_database_task(self, identity, base):
        """Translate durable write and Stop evidence into the existing observation contract."""
        from .database_execution import read_execution_evidence

        alias = self._coordination_config.database_alias
        execution_id = identity.execution.id
        execution, attempt, expired = read_execution_evidence(alias, execution_id)
        if execution is None:
            return base
        record = execution.evidence.get("outcome")
        if record and execution.evidence.get("publication_pending") is False:
            from django.utils.dateparse import parse_datetime

            expires_at = parse_datetime(record["expires_at"])
            if expires_at > execution.database_now:
                base.update({
                    key: record[key] for key in ("business_outcome", "details", "execution_outcome")
                })
                base.update(finished_at=parse_datetime(record["finished_at"]), expires_at=expires_at)
        effects = execution.evidence.get("covered_effects")
        if attempt is not None:
            effects = effects or attempt.evidence.get("effects")
        if effects == "committed":
            return {**base, "status": self.STATUSES.SUCCESS, "terminal": True, "reason": "confirmed_commit",
                    "lifecycle_status": "completed"}
        if execution.state == "closed" and execution.evidence.get("closure_reason") == "cancelled":
            return {**base, "status": self.STATUSES.FAILED, "terminal": True, "reason": "cancelled",
                    "lifecycle_status": "cancelled"}
        if execution.state == "closed" and execution.evidence.get("closure_reason") == "expired":
            return {**base, "status": self.STATUSES.FAILED, "terminal": True, "reason": "expired"}
        if execution.state == "closed" and execution.evidence.get("closure_reason") == "submission_rejected":
            return {**base, "status": self.STATUSES.FAILED, "terminal": True, "reason": "submission_rejected"}
        if effects == "rolled_back" and (
            execution.evidence.get("released")
            or (execution.evidence.get("closure_reason") == "unresolved" and record)
        ):
            stopped = bool(attempt and attempt.evidence.get("stop_rollback"))
            reason = rollback_reason(identity.execution.locator)
            if reason == "covered_rollback":
                return {**base, "status": self.STATUSES.FAILED, "terminal": True,
                        "reason": reason, "lifecycle_status": "stopped" if stopped else "failed",
                        "outcome_unknown": True}
            return {**base, "status": self.STATUSES.FAILED, "terminal": True,
                    "reason": "stopped" if stopped else reason,
                    "lifecycle_status": "stopped" if stopped else "failed"}
        if execution.state == "closed" and execution.evidence.get("closure_reason") == "unresolved":
            return {**base, "reason": "attempt_effects_unconfirmed", "outcome_unknown": True}
        if expired and identity.execution.locator.get("supports_rollback_evidence") is True and execution.state != "closed":
            return {**base, "lifecycle_status": "recovery_pending", "outcome_unknown": True}
        if attempt is not None and attempt.stopped_at is not None:
            return {**base, "lifecycle_status": "stop_requested", "outcome_unknown": expired}
        if execution.state in {"queued", "running", "ended", "ownership_lost", "retry_eligible"}:
            if self._supports_stop(identity):
                base["stop_target"] = {"execution": execution_id, "attempt": execution.current_attempt}
            if execution.state == "queued":
                reason = "submission_uncertain" if execution.evidence.get("submission_issue") == "uncertain" else None
                return {**base, "status": self.STATUSES.PENDING, "reason": reason}
            if execution.state == "running" and not expired:
                progress = self.get_progress(identity.task_key, execution_id=execution_id)
                return {**base, "status": self.STATUSES.IN_PROGRESS, "reason": None, "progress": progress}
        return {**base, "reason": "attempt_effects_unconfirmed"}

    # =============================================================================
    # Conflict Management Functions
    # =============================================================================
    def cleanup_active_tasks(self) -> None:
        """Delegate cleanup to retained identity and execution evidence."""
        self.cleanup_completed_tasks()

    def cleanup_completed_tasks(self) -> dict[str, Any]:
        """Reconcile retained tasks and isolate failures by candidate."""
        summary: dict[str, Any] = {
            "active_tasks": 0,
            "cleaned": {},
            "skipped": {},
            "uncertain": {},
            "failed": {},
        }
        config = self.get_coordination_config()
        if config.database_alias is None:
            return summary
        return self._reconcile_database_tasks(config, summary)

    def _reconcile_database_tasks(self, config, summary):
        """Discover and settle database-owned attempts without cache discovery."""
        from django.db import DatabaseError
        from django.db.models import Q

        from .config import database_timing
        from .database_execution import (
            admit_outcome, expire_queued_execution, recover_expired_attempt, recovery_settled_at, release_fenced_execution,
            track_unresolved_attempt,
        )
        from .database_resources import ResourceContention
        from .models import Attempt, AttemptGate, Execution
        from .types import BusinessOutcome

        alias = config.database_alias
        callback_pending = Q(evidence__callback_claimed__isnull=True) & (
            Q(evidence__callback_skipped__isnull=True) | Q(evidence__callback_skipped=False)
        )
        obligations_pending = Q(evidence__outcome__isnull=False) & (
            Q(evidence__publication_pending=True)
            | Q(evidence__external_cleanup_pending__in=[True, "running"])
            | callback_pending
        )
        candidates = list(
            Execution.objects.using(alias).filter(namespace=config.key_namespace)
            .filter(Q(evidence__released__isnull=True) | Q(evidence__released=False) | obligations_pending)
            .values_list("task_key", "pk", "current_attempt", "evidence__released")
        )
        summary["active_tasks"] = len(candidates)

        def track(task_key, execution_id, attempt_id, *, start):
            """Record the first unresolved pass or close overdue admission."""
            from django.db import transaction

            identity = read_task_identity(config, task_key)
            if identity is None or identity.execution.id != execution_id:
                return
            timing = identity.execution.locator.get("database_timing")
            limit = (timing or database_timing(config.conflict_ttl))["UNRESOLVED_LIMIT"]
            if track_unresolved_attempt(alias, execution_id, attempt_id, limit=limit, start=start):
                transaction.on_commit(
                    lambda: log.warning(
                        "Closed unresolved task admission alias=%s namespace=%s task=%s execution=%s attempt=%s",
                        alias, config.key_namespace, task_key, execution_id, attempt_id,
                    ),
                    using=alias,
                )

        for task_key, execution_id, attempt_id, released in candidates:
            try:
                if released:
                    identity = read_task_identity(config, task_key)
                    if identity is None or identity.execution.id != execution_id:
                        summary["uncertain"][task_key] = "Released execution identity is missing or mismatched."
                        continue
                    completion = self._q2_adapter.resume_database_completion(identity, attempt_id)
                    if completion == "settled":
                        summary["cleaned"][task_key] = {"status": "cleaned", "reason": "completion"}
                    elif completion in {"deferred", "pending"}:
                        summary["uncertain"][task_key] = "Completion obligations remain pending."
                    else:
                        summary["skipped"][task_key] = "No matching completion obligation advanced."
                    continue
                if attempt_id is None:
                    if expire_queued_execution(alias, execution_id):
                        summary["cleaned"][task_key] = {
                            "status": "cleaned", "reason": "expired", "execution_unknown": False,
                        }
                    continue
                track(task_key, execution_id, attempt_id, start=False)
                effects = recover_expired_attempt(alias, execution_id, attempt_id)
                settled_rollback_at = None
                if effects == "rolled_back":
                    candidate = Execution.objects.using(alias).filter(pk=execution_id, current_attempt=attempt_id).first()
                    if candidate:
                        exact_attempt = Attempt.objects.using(alias).get(pk=attempt_id, execution_id=execution_id)
                        gate = AttemptGate.objects.using(alias).get(pk=attempt_id)
                        if exact_attempt.ended_at is None:
                            settled_rollback_at = recovery_settled_at(candidate, exact_attempt, gate)
                late_rollback = effects == "rolled_back" and Execution.objects.using(alias).filter(
                    pk=execution_id, current_attempt=attempt_id, state="closed",
                    evidence__closure_reason="unresolved",
                ).exists()
                if effects == "committed" or late_rollback or settled_rollback_at:
                    identity = read_task_identity(config, task_key)
                    finished_at = Attempt.objects.using(alias).values_list(
                        "ended_at", flat=True,
                    ).get(pk=attempt_id) or settled_rollback_at
                    if effects == "committed" and finished_at is None:
                        finished_at = Attempt.objects.using(alias).values_list(
                            "attemptgate__committed_at", flat=True,
                        ).get(pk=attempt_id)
                    if identity is not None and identity.execution.id == execution_id and finished_at is not None:
                        committed = effects == "committed"
                        completion = Completion(
                            task_key=task_key, execution=identity.execution, attempt=attempt_id,
                            success=committed, finality=True,
                            finality_reason="confirmed_commit" if committed else rollback_reason(identity.execution.locator),
                            finished_at=finished_at,
                            result=BusinessOutcome(
                                status="failed",
                                message="The job stopped unexpectedly before finishing. No records were changed.",
                            ) if settled_rollback_at else None,
                        )
                        record = terminal_snapshot(
                            CoordinatorConfig.from_snapshot(identity.coordination), identity, completion,
                            for_cleanup=True,
                        )
                        for key in ("finished_at", "expires_at"):
                            record[key] = record[key].isoformat()
                        admit_outcome(alias, execution_id, attempt_id, record)
                if effects and release_fenced_execution(alias, execution_id, attempt_id):
                    summary["cleaned"][task_key] = {
                        "status": "cleaned", "reason": effects, "execution_unknown": False,
                    }
                    identity = read_task_identity(config, task_key)
                    if identity is not None and identity.execution.id == execution_id:
                        completion = self._q2_adapter.resume_database_completion(identity, attempt_id)
                        if completion in {"deferred", "pending"}:
                            summary["uncertain"][task_key] = "Resources released. Completion obligations remain pending."
                elif effects:
                    track(task_key, execution_id, attempt_id, start=True)
                    summary["uncertain"][task_key] = "Attempt end still requires matching evidence."
                else:
                    track(task_key, execution_id, attempt_id, start=True)
                    summary["skipped"][task_key] = "Attempt has no recoverable effects evidence yet."
            except (DatabaseError, ResourceContention) as exc:
                summary["uncertain"][task_key] = str(exc)
                if attempt_id is not None:
                    try:
                        track(task_key, execution_id, attempt_id, start=True)
                    except (DatabaseError, ResourceContention):
                        log.warning("Could not record unresolved recovery for execution %s", execution_id, exc_info=True)
            except Exception as exc:
                summary["failed"][task_key] = str(exc)
        from .retirement import retire_execution

        try:
            eligible = list(Execution.objects.using(alias).filter(
                namespace=config.key_namespace, state="closed",
                identity__execution__locator__retirement_route__kind__in=["orm", "redis"],
            ).values_list("task_key", "pk"))
        except DatabaseError as exc:
            summary["failed"]["__retirement_discovery__"] = str(exc)
            log.exception("Retirement discovery failed alias=%s namespace=%s", alias, config.key_namespace)
            return summary
        for task_key, execution_id in eligible:
            try:
                disposition = retire_execution(config, execution_id, self._q2_adapter)
                if disposition == "retired":
                    summary["cleaned"][task_key] = {"status": "cleaned", "reason": "retired"}
                elif disposition:
                    summary["uncertain"][task_key] = disposition
                    log.info("Retirement deferred alias=%s namespace=%s task=%s execution=%s: %s",
                             alias, config.key_namespace, task_key, execution_id, disposition)
            except (DatabaseError, ResourceContention) as exc:
                summary["uncertain"][task_key] = str(exc)
            except Exception as exc:
                summary["failed"][task_key] = str(exc)
                log.exception("Retirement failed alias=%s namespace=%s task=%s execution=%s",
                              alias, config.key_namespace, task_key, execution_id)
        return summary

    def _retain_final_completion(self, identity, completion, *, for_cleanup=False):
        """Publish only the completion admitted by the matching reservation."""
        if not completion.finality:
            return None
        if completion.execution and completion.execution.id != identity.execution.id:
            raise ValueError("Completion execution does not match retained identity")
        config = self.get_coordination_config()
        from .database_execution import read_execution_evidence
        from django.utils.dateparse import parse_datetime

        execution, _, _ = read_execution_evidence(config.database_alias, identity.execution.id)
        record = execution.evidence.get("outcome") if execution is not None else None
        if record:
            return {**record, **{key: parse_datetime(record[key]) for key in ("finished_at", "expires_at")}}
        return None

    def force_cleanup_task(
        self, task_key: str, *, reason: str, release_despite_unknown_effects: bool = False, actor: str | None = None,
    ) -> dict[str, Any]:
        """Close admission and optionally authorize release despite unresolved effects."""
        self._require_nonempty_string(task_key, "Async task key")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("A nonblank reason is required for force cleanup.")
        if release_despite_unknown_effects:
            self._require_nonempty_string(actor, "Operator actor")
        identity, manager = self.reconstruct_task_manager(task_key, for_cleanup=True)
        if identity is None:
            return {"status": "uncertain", "reason": "task identity missing or expired"}
        alias = manager.get_coordination_config().database_alias
        from django.db import DatabaseError

        from .database_execution import close_execution_admission, read_execution_evidence, release_fenced_execution
        from .database_resources import ResourceContention

        execution_id = identity.execution.id
        try:
            execution, _, _ = read_execution_evidence(alias, execution_id)
            if execution is None:
                return {"status": "uncertain", "reason": "Matching execution evidence is missing."}
            if release_despite_unknown_effects and execution.current_attempt is not None:
                released = release_fenced_execution(
                    alias, execution_id, execution.current_attempt, actor=actor.strip(), reason=reason.strip(),
                )
            else:
                released = close_execution_admission(alias, execution_id, reason.strip())
        except (DatabaseError, ResourceContention) as exc:
            return {"status": "uncertain", "reason": str(exc)}
        return {"status": "cleaned" if released else "uncertain", "reason": reason.strip()}

    def check_conflict(self, object_data: dict[str, list[Hashable]]) -> set[Hashable]:
        """Check if objects are currently locked by other tasks.

        Performs direct per-object lock key lookups (no task scanning).

        Args:
            object_data: Dict mapping model names to lists of object IDs.
                Example: {'myapp.Book': [1, 2, 3], 'myapp.Author': [10, 20]}

        Returns:
            set: Set of object IDs that are currently locked by other tasks.
        """
        alias = self.get_coordination_config().database_alias
        if alias is None:
            raise AsyncConfigurationError("Background coordination requires TASK_COORDINATOR_DATABASE_ALIAS.")
        from .database_resources import resource_key
        from .models import Resource

        keys = {
            resource_key(self.conflict_model_prefix, model, pk): pk
            for model, ids in object_data.items() for pk in ids
        }
        owned = Resource.objects.using(alias).filter(pk__in=keys, execution_id__isnull=False)
        return {keys[key] for key in owned.values_list("pk", flat=True)}

    # =============================================================================
    # Progress Tracking Functions
    # =============================================================================
    def create_progress_key(self, task_name: str) -> str:
        """Create/initialize the progress key for a task.

        Args:
            task_name: The task identifier task.name

        Returns:
            str: The cache key used to store progress for this task.
        """
        if not task_name:
            raise ValueError("task_name cannot be empty")
        progress_key = f"{self.progress_prefix}{task_name}"
        try:
            if self.get_task_observation(task_name)["terminal"]:
                return progress_key
            self._progress_cache_call("set", progress_key, self.STATUSES.PENDING, self.progress_ttl)
            log.debug(
                f"Created progress key for task_name {task_name} (backend {self.cache.__class__.__module__}.{self.cache.__class__.__name__})"
            )
        except Exception as e:
            log.warning(f"Failed to create progress key for {task_name}: {e}")
        return progress_key

    def remove_progress_key(self, task_name: str) -> None:
        """Remove the per-task progress key (idempotent)."""
        if not task_name:
            return  # Silently ignore empty task_name
        progress_key = f"{self.progress_prefix}{task_name}"
        try:
            self.cache.delete(progress_key)
            log.debug(f"Removed progress key for task_name {task_name}")
        except Exception as e:
            log.warning(f"Failed to remove progress key for {task_name}: {e}")

    def _progress_cache_call(self, method, *args):
        """Isolate optional DatabaseCache SQL inside a caller's transaction."""
        from django.core.cache.backends.db import DatabaseCache
        from django.db import connections, router, transaction

        operation = getattr(self.cache, method)
        if self._coordination_config.database_alias is not None and isinstance(self.cache, DatabaseCache):
            route = router.db_for_read if method == "get" else router.db_for_write
            alias = route(self.cache.cache_model_class)
            if connections[alias].in_atomic_block:
                with transaction.atomic(using=alias):
                    return operation(*args)
        return operation(*args)

    def update_progress(self, task_name: str, progress_data: str) -> None:
        """Update task progress information.

        Args:
            task_name: The task identifier.
            progress_data: A serialized payload (string) to store for UI polling.
        """
        if not task_name:
            raise ValueError("task_name cannot be empty")
        if not isinstance(progress_data, str):
            raise ValueError("Progress data must be a string")
        progress_key = f"{self.progress_prefix}{task_name}"
        try:
            from .context import get_current_task

            context = get_current_task()
            lease = context.lease if context and context.task_name == task_name else None
            if lease is not None:
                lease.check()
            identity = self.get_task_identity(task_name)
            observation = self.get_task_observation(task_name, cache_only=True, expected_identity=identity)
            if observation["terminal"]:
                return
            if identity is not None and (
                lease is None or lease.reservations.execution_id == identity.execution.id
            ):
                payload = (identity.execution.id, progress_data)
            else:
                payload = progress_data
            self._progress_cache_call("set", progress_key, payload, self.progress_ttl)
            if lease is not None:
                try:
                    lease.check()
                except Exception:
                    self._progress_cache_call("delete", progress_key)
                    return
            log.debug(f"Updated progress for {task_name}: {progress_data}")
            self._emit_lifecycle(
                event="progress",
                task_name=task_name,
                status=self.STATUSES.IN_PROGRESS,
                message=progress_data,
                progress_payload=progress_data,
            )
        except Exception as e:
            log.warning(f"Failed to update progress for {task_name}: {e}")

    def get_progress(self, task_name: str, *, execution_id=None) -> Optional[str]:
        """Retrieve current progress payload for a task (if any).

        Args:
            task_name: The task identifier.

        Returns:
            Optional[str]: The serialized progress payload, or None if missing.
        """
        if not task_name:
            raise ValueError("task_name cannot be empty")
        progress_key = f"{self.progress_prefix}{task_name}"
        try:
            result = self._progress_cache_call("get", progress_key, None)
            if isinstance(result, tuple):
                stored_execution, payload = result
                return payload if execution_id in (None, stored_execution) else None
            if execution_id is None or result == self.STATUSES.PENDING:
                return result
            return None
        except Exception as e:
            log.warning(f"Failed to get progress for {task_name}: {e}")
            return None

    def async_task_lifecycle(self, event, task_name, **kwargs):
        """Lifecycle hook for task-related events.

        Args:
            event: One of {'create', 'progress', 'complete', 'cleanup', 'error'}.
            task_name: The task identifier.
            **kwargs: Event-specific payload (e.g., user, affected_objects, progress_data).

        Note:
            Designed to be overridden by downstream projects for dashboard integration.
        """
        return

    def cleanup_dashboard_data(self, task_name: str) -> int:
        """Clean up any dashboard artifacts tracked for a task.

        Args:
            task_name: The task identifier to clean dashboard artifacts for.
        """
        return 0

    def handle_task_completion(self, task, task_name: str) -> None:
        """Translate a compatibility task object into a core completion value."""
        completion = self._q2_adapter.to_completion(task, task_key=task_name)
        identity = self.get_task_identity(task_name)
        if identity is not None:
            completion = self._q2_adapter.finalize_completion(
                completion, identity=identity, raw_task=task
            )
        self.complete(completion)

    def complete(self, completion: Completion) -> None:
        """Retain terminal evidence before best-effort cleanup and reporting."""
        task_name = completion.task_key
        log.debug(f"handle_task_completion started for task_name: {task_name}")
        try:
            identity = self.get_task_identity(task_name)
            if identity is None or not completion.finality:
                log.warning("Ignoring completion without retained finality evidence for task %s", task_name)
                return
            if completion.execution and completion.execution.id != identity.execution.id:
                log.warning("Ignoring completion for stale execution on task %s", task_name)
                return
            accepted = self._retain_final_completion(identity, completion)
            if accepted is None:
                log.warning("Ignoring unadmitted or expired completion evidence for task %s", task_name)
                return
            status = accepted["status"]
            result_payload = accepted["details"]
            detail_message = result_payload.get("message") if isinstance(result_payload, Mapping) else None
            result_text = result_payload.get("value") if isinstance(result_payload, Mapping) else None
            message = detail_message or (result_text if isinstance(result_text, str) else None) or accepted["reason"] or status
            if status == self.STATUSES.SUCCESS:
                self._emit_lifecycle(
                    event="complete",
                    task_name=task_name,
                    status=status,
                    message=message,
                    result=result_payload,
                    timestamp=accepted["finished_at"],
                )
            else:
                self._emit_lifecycle(
                    event="fail",
                    task_name=task_name,
                    status=status,
                    message=message,
                    result=result_payload,
                    timestamp=accepted["finished_at"],
                )
        except Exception as e:
            log.error(f"Error in handle_task_completion for {task_name}: {e}")

    @classmethod
    def resolve_manager(
        cls, manager_class_path: str | None, config: dict | None = None
    ):
        """Resolve explicit manager metadata strictly; default only when absent."""
        if not manager_class_path:
            return cls()
        try:
            from .reconstruction import construct_manager

            return construct_manager(
                ManagerSpec(class_path=manager_class_path, config=config),
                coordination_config=cls._default_coordination_config(),
                executor=cls._default_executor(),
                legacy=False,
                prepare_config=lambda manager_cls, value: manager_cls.prepare_manager_config(value)
                if hasattr(manager_cls, "prepare_manager_config")
                else value,
            )
        except Exception as exc:
            if isinstance(exc, AsyncConfigurationError):
                raise
            raise AsyncConfigurationError(
                f"Could not reconstruct explicitly selected manager '{manager_class_path}'."
            ) from exc

    @classmethod
    def _default_coordination_config(cls):
        """Return explicit defaults for framework-neutral legacy resolution."""
        return CoordinatorConfig()

    @classmethod
    def _default_executor(cls):
        """Return a lightweight default q2 adapter."""
        return Q2Adapter()
