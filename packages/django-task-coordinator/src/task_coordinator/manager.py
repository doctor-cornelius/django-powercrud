import json
import inspect
import logging
import pickle
import uuid
from collections.abc import Mapping
from dataclasses import replace
from typing import Any, Callable, Dict, Hashable, Optional, Set

from django.apps import apps
from django.conf import settings
from django.core.cache import InvalidCacheBackendError, caches
from django.core.exceptions import ImproperlyConfigured
from django.utils import timezone

from .config import CoordinatorConfig
from .cache_operations import ConditionalCache
from .exceptions import AsyncConfigurationError, AsyncDisabledError, SubmissionRejected, SubmissionUncertain
from .lifecycle import rollback_reason, stop_status, stop_target, unclaimed
from .q2 import Q2Adapter
from .reservations import ReservationError, Reservations
from .reconstruction import current_binding
from .types import Completion, ManagerSpec, TaskCall, TaskIdentity
from .state import (
    get_cleanup_identity,
    get_identity as read_task_identity,
    get_terminal_record,
    get_unresolved_record,
    is_finished,
    mark_finished,
    publish_terminal,
    reclaim_expired_terminal,
    register_task,
    put_identity as write_task_identity,
    submission_key,
    task_index_key,
    terminal_snapshot,
    worker_started_key,
)

log = logging.getLogger(__name__)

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
                "active_prefix",
                "conflict_prefix",
                "conflict_model_prefix",
                "progress_prefix",
            }
            if unknown_prefixes:
                raise AsyncConfigurationError("Coordinator key_prefixes contains an unknown prefix name.")
        prefixes = config.resolved_key_prefixes()
        for prefix_name, prefix_value in prefixes.items():
            self._require_nonempty_string(prefix_value, f"Coordinator {prefix_name}")
        self.cache = self.get_cache()
        if config.database_alias is None:
            self.validate_cache_backend()
        self._qcluster_settings_override = None
        self.conflict_ttl = config.conflict_ttl
        self.progress_ttl = config.progress_ttl
        self.cleanup_grace_period = config.cleanup_grace_period
        self.max_task_duration = config.max_task_duration
        if isinstance(config.terminal_result_ttl, bool) or not isinstance(config.terminal_result_ttl, int) or config.terminal_result_ttl <= 0:
            raise AsyncConfigurationError("TERMINAL_RESULT_TTL must be a positive integer.")
        if isinstance(config.terminal_result_max_bytes, bool) or not isinstance(config.terminal_result_max_bytes, int) or config.terminal_result_max_bytes < 1024:
            raise AsyncConfigurationError("TERMINAL_RESULT_MAX_BYTES must be an integer of at least 1024.")
        self.active_prefix = prefixes["active_prefix"]
        self.conflict_prefix = prefixes["conflict_prefix"]
        self.conflict_model_prefix = prefixes["conflict_model_prefix"]
        self.progress_prefix = prefixes["progress_prefix"]

    def get_coordination_config(self):
        """Export the effective coordinator settings after manager overrides."""
        return CoordinatorConfig(
            enabled=self._coordination_config.enabled,
            cache_name=self.cache_name,
            key_namespace=self._coordination_config.key_namespace,
            key_prefixes={
                "active_prefix": self.active_prefix,
                "conflict_prefix": self.conflict_prefix,
                "conflict_model_prefix": self.conflict_model_prefix,
                "progress_prefix": self.progress_prefix,
            },
            conflict_ttl=self.conflict_ttl,
            progress_ttl=self.progress_ttl,
            cleanup_grace_period=self.cleanup_grace_period,
            max_task_duration=self.max_task_duration,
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
            pickle.dumps(manager_config)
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
        """Read task identity from this manager's configured cache location."""
        return read_task_identity(self.get_coordination_config(), task_key)

    def reconstruct_task_manager(self, task_key: str, *, for_cleanup: bool = False):
        """Reconstruct the retained manager while keeping lookup location bound."""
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

    def put_task_identity(self, identity: TaskIdentity) -> TaskIdentity:
        """Create an immutable identity record in this manager's cache location."""
        return write_task_identity(self.get_coordination_config(), identity)

    def mark_task_finished(self, identity: TaskIdentity, *, finished_at) -> bool:
        """Retain the first confirmed terminal timestamp for this execution."""
        return mark_finished(
            self.get_coordination_config(), identity, finished_at=finished_at
        )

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
        backend = settings.CACHES.get(cache_name, {}).get("BACKEND", "")
        self._reject_memcached_backend(backend)
        try:
            return caches[cache_name]
        except (KeyError, InvalidCacheBackendError):
            return None

    def _reject_memcached_backend(self, backend_path: str) -> None:
        """Reject Memcached for the coordination alias without loading its client."""
        if isinstance(backend_path, str) and backend_path.startswith(
            "django.core.cache.backends.memcached."
        ):
            raise AsyncConfigurationError(
                f"CACHE_NAME alias {self.cache_name!r} uses Memcached. "
                "Use Redis or Django's DatabaseCache for async coordination."
            )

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
            "active_prefix",
            "conflict_prefix",
            "conflict_model_prefix",
            "progress_prefix",
        ):
            self._require_nonempty_string(
                getattr(self, prefix_name), f"Coordinator {prefix_name}"
            )
        self._validate_lifetime("PROGRESS_TTL", self.progress_ttl, optional=True)
        if self._coordination_config.database_alias is None:
            self._validate_lifetime("CONFLICT_TTL", self.conflict_ttl, optional=True)
            if call is not None and not self.conflict_ttl:
                raise AsyncConfigurationError("CONFLICT_TTL must be positive for managed launches.")
            self._validate_lifetime("CLEANUP_GRACE_PERIOD", self.cleanup_grace_period, optional=True)
            self._validate_lifetime("MAX_TASK_DURATION", self.max_task_duration, optional=True)
        else:
            from .config import database_timing

            database_timing(self.conflict_ttl)
        if isinstance(self._coordination_config.terminal_result_max_bytes, bool) or not isinstance(self._coordination_config.terminal_result_max_bytes, int) or self._coordination_config.terminal_result_max_bytes < 1024:
            raise AsyncConfigurationError("TERMINAL_RESULT_MAX_BYTES must be an integer of at least 1024.")

        if call is not None:
            self._validate_launch_call(call)
        if self._coordination_config.database_alias is None:
            self._validate_cache_capacity()
        self._q2_adapter.validate_configuration(call=call, options=options)

    def _validate_cache_capacity(self):
        """Validate DatabaseCache limits before creating coordination records."""
        from django.core.cache.backends.db import DatabaseCache

        if not isinstance(self.cache, DatabaseCache):
            return
        cache_settings = settings.CACHES[self.cache_name]
        options = cache_settings.get("OPTIONS", {})
        for name, default in (("MAX_ENTRIES", 300), ("CULL_FREQUENCY", 3)):
            value = cache_settings.get(name.lower(), options.get(name, default))
            try:
                valid = type(value) in (int, str) and int(value) > 0
            except ValueError:
                valid = False
            if not valid:
                raise AsyncConfigurationError(
                    f"DatabaseCache alias {self.cache_name!r} requires a positive {name} for coordination."
                )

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

    def validate_cache_backend(self) -> None:
        """Ensure the configured cache backend supports multi-process access."""
        if not self.cache:
            if not getattr(settings, "configured", False):
                raise AsyncConfigurationError(
                    "Django settings are not configured; configure Django before creating a TaskCoordinator."
                )
            raise AsyncConfigurationError(
                f"CACHE_NAME refers to undefined cache alias '{self.cache_name}'. "
                "Add the alias to Django CACHES."
            )

        backend_path = (
            f"{self.cache.__class__.__module__}.{self.cache.__class__.__name__}"
        )
        for backend_class in type(self.cache).__mro__:
            self._reject_memcached_backend(f"{backend_class.__module__}.{backend_class.__name__}")
        lowered = backend_path.lower()
        if any(token in lowered for token in ("locmem", "dummycache", "dummy")):
            raise AsyncConfigurationError(
                "Coordinator progress tracking requires a shared cache backend. "
                f"Alias '{self.cache_name}' currently resolves to '{backend_path}', "
                "which is single-process only. Configure a shared backend such as "
                "django.core.cache.backends.db.DatabaseCache or Redis."
            )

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
        """Validate both queue cluster and cache subsystems.

        Returns:
            bool: True if both subsystems are healthy; otherwise False.
        """
        if self.validate_async_qcluster() and self.validate_async_cache():
            return True
        else:
            log.error("Async system probes did not complete successfully")
            return False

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
        options.setdefault("hook", "task_coordinator.q2.task_completion_hook")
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
        task_name = call.task_key
        conflict_ids = call.conflict_ids
        options = dict(options or call.execution_options)
        if type(call.safe_replay) is not bool:
            raise AsyncConfigurationError("safe_replay must be a boolean.")
        if self._coordination_config.database_alias is not None:
            return self._launch_database(call, options, pending_id=pending_id)
        from .write_protection import guarded_handover_alias

        guarded_alias = guarded_handover_alias(self.get_coordination_config())
        if guarded_alias is not None:
            self.validate_guarded_callable(call.func, call.args, call.kwargs, guarded_alias)
        self.validate_async_configuration(call=call, options=options)
        if (
            self.is_active_task(task_name)
            or self.get_progress(task_name) is not None
            or self.cache.get(f"{self.conflict_prefix}{task_name}") is not None
        ):
            raise SubmissionRejected(task_name, "The task key already has launch state.")
        worker_kwargs = dict(call.kwargs)
        worker_kwargs.setdefault("task_key", task_name)
        prepared_identity = None

        def register_before_delivery(identity):
            """Publish initial launch state before q2 can deliver the task."""
            nonlocal prepared_identity
            reservations = Reservations(self)
            reservations.prepare(
                task_name, identity.execution.id,
                envelope_deadline=identity.execution.locator.get("claim_deadline"),
                guarded_alias=guarded_alias,
            )
            try:
                if conflict_ids and not self.add_conflict_ids(task_name, conflict_ids):
                    raise SubmissionRejected(
                        task_name, "Cannot launch task - conflicts detected with existing operations"
                    )
                if not self.add_active_task(task_name, conflict_ids=None):
                    raise SubmissionRejected(task_name, "Could not register the active task.")
            except Exception:
                reservations.close(task_name, execution=identity.execution.id)
                raise
            prepared_identity = identity
            lifecycle_kwargs = dict(worker_kwargs)
            lifecycle_kwargs.pop("save", None)
            self._emit_lifecycle(
                event="create",
                task_name=task_name,
                status=self.STATUSES.PENDING,
                message="Preparing background task",
                user=call.user,
                affected_objects=call.affected_objects,
                django_q2_task_id=identity.execution.id,
                **({"display_title": call.display_title} if call.display_title is not None else {}),
                task_kwargs=lifecycle_kwargs,
                task_args=list(call.args),
            )

        try:
            execution_ref = self._q2_adapter.submit(
                TaskCall(
                    func=call.func,
                    args=call.args,
                    kwargs=worker_kwargs,
                    task_key=task_name,
                    conflict_ids=conflict_ids,
                    user=call.user,
                    affected_objects=call.affected_objects,
                    manager=call.manager,
                    coordination=call.coordination,
                    execution_options=call.execution_options,
                    guarded_alias=guarded_alias,
                    safe_replay=call.safe_replay,
                    supports_rollback_evidence=call.supports_rollback_evidence,
                    subject=call.subject,
                ),
                options=options,
                before_delivery=register_before_delivery,
            )
            if prepared_identity is None or execution_ref.id != prepared_identity.execution.id:
                raise SubmissionUncertain(task_name, "Background task submission could not be confirmed.")
        except SubmissionUncertain:
            log.warning("Could not confirm submission for task %s", task_name, exc_info=True)
            if prepared_identity is not None:
                self._record_submission_issue(task_name, "uncertain", prepared_identity.execution.id)
            raise
        except SubmissionRejected:
            if prepared_identity is not None:
                try:
                    execution = prepared_identity.execution.id
                    reason = "background task was rejected before delivery"
                    job, changed = Reservations(self).begin_close(
                        task_name, execution=execution, mode="rejected", reason=reason,
                    )
                    if job:
                        self._record_submission_issue(task_name, "rejected", execution)
                        self._resume_cleanup(
                            prepared_identity, job, record=None, reason=reason,
                            mode="rejected", resumed=not changed,
                        )
                except Exception:
                    log.exception("Could not finish cleanup after definite rejection of %s", task_name)
            raise
        log.debug("Successfully launched task_name %s (q2 id: %s)", task_name, execution_ref.id)
        return task_name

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
        self.validate_async_configuration(call=call, options=options)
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
        raise AsyncConfigurationError("Guarded handover requires a supported managed bulk writer.")

    def _record_submission_issue(self, task_key, issue, execution_id=None):
        """Keep a bounded polling observation independent of execution outcomes."""
        try:
            config = self.get_coordination_config()
            if config.database_alias is not None:
                return
            self.cache.add(submission_key(config, task_key, execution_id), issue, self.progress_ttl)
        except Exception:
            log.warning("Could not retain submission status for task %s", task_key, exc_info=True)

    def get_task_status(self, task_name: str) -> Optional[str]:
        """Fetch task execution status from django-q2 with blocking wait.

        Args:
            task_name: The django-q2 task.name.

        Returns:
            Optional[str]: 'success', 'failed', 'executing', or None if unknown.

        Warning:
            This method blocks for up to 300 seconds. For UI/request paths,
            prefer get_task_status_nowait() instead.
        """
        observation = self.get_task_observation(task_name, cache_only=False, wait_ms=300)
        return observation["status"]

    def get_task_status_nowait(self, task_name: str) -> Optional[str]:
        """Fetch task execution status from django-q2 without blocking.
        NB unless q2 is configured with cached=True, this will hit the db back end

        Args:
            task_id: The django-q2 task identifier.

        Returns:
            Optional[str]: self.STATUSES.[SUCCESS, FAILED, IN_PROGRESS, UNKNOWN]

        Note:
            This method returns immediately and is suitable for UI/request paths.
        """
        return self.get_task_observation(task_name, cache_only=False)["status"]

    def is_task_complete(self, task_name: str) -> bool:
        """Return whether the task has finished (success or failure).
        NB unless q2 is configured with cached=True, this will hit the db back end

        Args:
            task_name: The django-q2 task identifier task.name.

        Returns:
            bool: True if success is not null in Task model, else False.
        """
        task_status = self.get_task_status_nowait(task_name)
        if task_status in [
            self.STATUSES.SUCCESS,
            self.STATUSES.FAILED,
        ]:
            return True
        return False  # covers ['not found', 'in_progress', 'pending']

    def get_task_status_cache_only(self, task_name: str) -> str:
        """Relies on contents of the cache progress key to determine status.
        Advantage is never hits db, even if django-q2 cached=False.

        Args:
            task_name (str): The django-q2 task identifier.

        Returns:
            str: status indicator
        """
        return self.get_task_observation(task_name, cache_only=True)["status"]

    def is_task_complete_cache_only(self, task_name: str) -> bool:
        """Returns boolean indicator as to whether task is completed or not.
        Never hits db, even if django-q2 cached=False.

        Args:
            task_name (str): The django-q2 task.name.

        Returns:
            bool: _description_
        """
        return self.get_task_observation(task_name, cache_only=True)["terminal"]

    def request_task_stop(self, identity, execution, attempt):
        """Request a stop for a retained, supported execution and exact target."""
        task_key = identity.task_key
        retained, manager = self.reconstruct_task_manager(task_key)
        if execution != identity.execution.id or retained != identity or not self._supports_stop(identity):
            return "stale"
        alias = manager.get_coordination_config().database_alias
        if alias is not None:
            from .database_execution import request_stop

            disposition = request_stop(alias, execution, attempt)
            return "accepted" if disposition in {"accepted", "cancelled"} else "stale"
        reservations = Reservations(manager)
        disposition = reservations.request_stop(task_key, execution, attempt)
        if disposition == "accepted":
            reservations.release_closed(task_key, execution=execution)
        return disposition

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
        if self._coordination_config.database_alias is not None:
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
        try:
            if identity is None:
                issue = self.cache.get(submission_key(self.get_coordination_config(), task_key, None))
                if issue == "rejected":
                    base.update(reason="submission_rejected", message="The background task was not submitted.")
                elif issue == "uncertain":
                    base.update(reason="submission_uncertain", message="Submission could not be confirmed.")
                return base
            config = CoordinatorConfig.from_snapshot(identity.coordination)
            terminal_record = get_terminal_record(config, identity)
            reservations = Reservations(self)
            job = reservations.read(task_key)
            if job and job.get("execution") != identity.execution.id:
                job = None
            if terminal_record is None and job and (admitted := job.get("terminal_completion")):
                terminal_record = terminal_snapshot(config, identity, admitted)
            display, uncertain = stop_status(
                job, terminal_record, ownership_lost=bool(job and reservations.running_lease_expired(job)),
            ) if self._supports_stop(identity) else (None, False)
            if self._supports_stop(identity) and not terminal_record:
                target = stop_target(job)
                if target is not None:
                    base["stop_target"] = {"execution": identity.execution.id, **target}
            if display:
                base.update(lifecycle_status=display, outcome_unknown=uncertain)
                if display == "stop_requested":
                    return base
                if display in {"cancelled", "stopped"}:
                    base.update(status=self.STATUSES.FAILED, terminal=True, reason=display)
                    return base
                if display == "completed" and (not terminal_record or terminal_record["status"] != self.STATUSES.SUCCESS):
                    base.update(status=self.STATUSES.SUCCESS, terminal=True, reason="confirmed_commit")
                    return base
            if terminal_record is not None:
                base.update({
                    "status": terminal_record["status"],
                    "terminal": terminal_record["status"] in {self.STATUSES.SUCCESS, self.STATUSES.FAILED},
                    "reason": terminal_record.get("reason"),
                    "execution_outcome": terminal_record.get("execution_outcome"),
                    "business_outcome": terminal_record.get("business_outcome"),
                    "details": terminal_record.get("details"),
                    "finished_at": terminal_record.get("finished_at"),
                    "expires_at": terminal_record.get("expires_at"),
                })
                return base
            if is_finished(config, identity):
                base["reason"] = "retention_only_outcome_unavailable"
                return base
            if job and job.get("state") == "closed":
                effects = job.get("effects", {}).get(job.get("attempt"))
                if effects == "committed":
                    base.update(status=self.STATUSES.SUCCESS, terminal=True, reason="confirmed_commit")
                elif unclaimed(job):
                    base.update(reason=job.get("closed_reason"))
                    if job.get("cleanup_mode") in {"expiry", "rejected"}:
                        base.update(status=self.STATUSES.FAILED, terminal=True)
                else:
                    base.update(reason="confirmed_rollback" if effects == "rolled_back" else "attempt_effects_unconfirmed")
                return base
            unresolved = get_unresolved_record(config, identity)
            if unresolved is not None:
                base["reason"] = unresolved["reason"]
                base["finished_at"] = unresolved["observed_at"]
                return base
            if job and reservations.running_lease_expired(job):
                base["reason"] = "attempt_effects_unconfirmed"
                return base
            issue = self.cache.get(submission_key(config, task_key, identity.execution.id))
            if issue is None:
                issue = self.cache.get(submission_key(config, task_key, None))
            started = self.cache.get(worker_started_key(config, identity))
        except Exception as exc:
            log.warning("Could not read task %s retained outcome: %s", task_key, exc)
            base["reason"] = "coordination_state_unavailable_or_invalid"
            return base

        if expected_identity is ...:
            progress = self.get_progress(task_key)
        else:
            progress = self.get_progress(task_key, execution_id=identity.execution.id)
        if progress is not None and progress != self.STATUSES.PENDING:
            base.update(status=self.STATUSES.IN_PROGRESS, reason=None, progress=progress, message=progress)
            return base
        if cache_only and job and job.get("state") == "running":
            base.update(status=self.STATUSES.IN_PROGRESS, reason=None, message="Background task started.")
            return base
        if started and (progress == self.STATUSES.PENDING or issue):
            base.update(status=self.STATUSES.IN_PROGRESS, reason=None, message="Background task started.")
            return base
        if issue == "rejected":
            base.update(reason="submission_rejected", message="The background task was not submitted.")
            return base
        if issue == "uncertain":
            base.update(reason="submission_uncertain", message="Submission could not be confirmed.")
        elif progress == self.STATUSES.PENDING or (
            cache_only and job and job.get("state") == "queued" and unclaimed(job) and reservations._live(job)
        ):
            base.update(status=self.STATUSES.PENDING, reason=None, message="Preparing background task.")
            return base
        else:
            base["reason"] = "progress_missing"
        if not cache_only:
            lookup = self._q2_adapter.lookup(identity.execution, wait_ms=wait_ms)
            if lookup.kind == "unavailable":
                base["reason"] = "result_lookup_unavailable"
            elif lookup.kind == "found" and lookup.completion is not None:
                completion = self._q2_adapter.finalize_completion(lookup.completion, identity=identity)
                if completion.finality:
                    current = reservations.read(task_key)
                    if current and (
                        current.get("execution") != identity.execution.id
                        or current["state"] in {"closed", "expired"}
                        or current.get("attempt") != completion.attempt
                    ):
                        return self.get_task_observation(task_key, cache_only=True)
                    if not current and identity.execution.locator.get("lease_managed"):
                        return base
                    snapshot = terminal_snapshot(config, identity, completion)
                    if snapshot:
                        base.update({key: snapshot[key] for key in (
                            "status", "reason", "execution_outcome", "business_outcome",
                            "details", "finished_at", "expires_at",
                        )})
                        base["terminal"] = snapshot["status"] in {self.STATUSES.SUCCESS, self.STATUSES.FAILED}
                    return base
                if completion.success is None:
                    base.update(status=self.STATUSES.IN_PROGRESS, reason="execution_finality_uncertain")
                    return base
                base["reason"] = completion.finality_reason or "execution_finality_uncertain"
            else:
                base["reason"] = "result_missing"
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
    def add_active_task(
        self, task_name: str, conflict_ids: dict[str, set[Hashable]] = None
    ) -> bool:
        """Register a task as active, with optional atomic conflict reservation.

        This first attempts to acquire object locks via add_conflict_ids(). If
        locking fails, the task is not added and False is returned.

        Args:
            task_name: The task identifier created by django-q2.
            conflict_ids: Optional mapping of model names to sets of IDs to lock.

        Returns:
            bool: True if registered successfully; False if locking failed or errors occurred.
        """
        if not task_name:
            raise ValueError("task_name cannot be empty")
        try:
            # add the conflict ids for this task first (atomic reservation)
            if conflict_ids:
                if not self.add_conflict_ids(task_name, conflict_ids):
                    log.error(f"Failed to acquire conflict locks for task {task_name}")
                    return False

            # add the new active_task to the cache
            Reservations(self).register(task_name)

            # initialize progress tracking for this task
            self.create_progress_key(task_name)
            return True

        except Exception as e:
            log.error(
                f"Failed to add active task_name {task_name} to active tasks cache: {e}"
            )
            return False

    def get_active_tasks(self) -> Set[str]:
        """Return the set of active task IDs tracked in cache.

        Returns:
            Set[str]: Current active tasks (may be empty).
        """
        return Reservations(self).members() | set(self.cache.get(self.active_prefix, set()) or ())

    def is_active_task(self, task_name: str) -> bool:
        active_tasks = self.get_active_tasks()
        if task_name in active_tasks:
            return True
        return False

    def remove_active_task(self, task_name: str) -> bool:
        """Remove a task from active tracking and clean associated artifacts.

        This also:
            - Removes all object locks via remove_conflict_ids()
            - Deletes the progress key for the task

        Args:
            task_name: The task identifier task.name to remove.

        Returns:
            bool: Always True after attempting cleanup.
        """
        log.debug(f"remove_active_tasks for task_name: {task_name}")

        identity = self.get_task_identity(task_name)
        Reservations(self).close(task_name, execution=identity.execution.id if identity else None)

        # remove progress tracking
        progress_key = f"{self.progress_prefix}{task_name}"
        self.cache.delete(progress_key)

        return True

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
        if config.database_alias is not None:
            return self._reconcile_database_tasks(config, summary)
        try:
            indexed = ConditionalCache(self.cache).get(task_index_key(config)) or ()
            indexed = {key for key in indexed if isinstance(key, str)}
        except Exception as exc:
            indexed = set()
            summary["failed"]["__task_index__"] = str(exc)
        try:
            candidates = self.get_active_tasks() | indexed
        except Exception as exc:
            summary["failed"]["__active_registry__"] = str(exc)
            candidates = indexed
        summary["active_tasks"] = len(candidates)

        for task_key in candidates:
            try:
                self._reconcile_task(task_key, indexed, summary)
            except Exception as exc:
                summary["failed"][task_key] = str(exc)

        try:
            summary["reclamation"] = reclaim_expired_terminal(config, failures=summary["failed"])
        except Exception as exc:
            summary["failed"]["__reclamation__"] = str(exc)
        return summary

    def _reconcile_database_tasks(self, config, summary):
        """Discover and settle database-owned attempts without cache discovery."""
        from django.db import DatabaseError
        from django.db.models import Q

        from .config import database_timing
        from .database_execution import (
            admit_outcome, expire_queued_execution, recover_expired_attempt, release_fenced_execution,
            track_unresolved_attempt,
        )
        from .database_resources import ResourceContention
        from .models import Attempt, Execution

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
                late_rollback = effects == "rolled_back" and Execution.objects.using(alias).filter(
                    pk=execution_id, current_attempt=attempt_id, state="closed",
                    evidence__closure_reason="unresolved",
                ).exists()
                if effects == "committed" or late_rollback:
                    identity = read_task_identity(config, task_key)
                    finished_at = Attempt.objects.using(alias).values_list(
                        "ended_at", flat=True,
                    ).get(pk=attempt_id)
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

    def _reconcile_task(self, task_key, indexed, summary):
        """Decide whether one task has sufficient evidence to resume or close."""
        try:
            identity, manager = self.reconstruct_task_manager(task_key, for_cleanup=True)
        except (ValueError, AsyncConfigurationError) as exc:
            summary["skipped"][task_key] = f"task identity invalid: {exc}"
            return
        if identity is None:
            summary["skipped"][task_key] = "task identity missing or retired"
            return

        config = manager.get_coordination_config()
        if task_key not in indexed:
            register_task(config, task_key)

        reservations = Reservations(manager)
        job = reservations.read(task_key)
        execution = identity.execution.id
        if job and job["execution"] not in (None, execution):
            detail = "matching reservation ownership could not be established"
            summary["skipped"][task_key] = summary["uncertain"][task_key] = detail
            return
        if job and job["state"] == "closed" and job.get("cleanup_pending") is False:
            reservations.clear_resolved_handover(task_key, job)
            return

        record = get_terminal_record(config, identity, for_cleanup=True)
        invalidated = None
        if job and (job["state"] == "closed" or job.get("terminal_completion") is not None):
            record = manager._recover_terminal_record(identity, job, record)

        if job and job["state"] == "closed":
            mode = job.get("cleanup_mode", "force")
            reason = job.get("closed_reason") or "resuming interrupted cleanup"
        elif record and record["status"] in {self.STATUSES.SUCCESS, self.STATUSES.FAILED}:
            mode = "terminal"
            reason = record.get("reason") or f"completed with {record['status']} outcome"
        elif (not job or unclaimed(job)) and self.cache.get(submission_key(config, task_key, execution)) == "rejected":
            mode = "rejected"
            reason = "background task was rejected before delivery"
        elif job and (invalidated := reservations.invalidate_expired_queued(
            task_key, execution, owner=job["owner"]
        )):
            mode = "expiry"
            reason = invalidated["closed_reason"]
        else:
            lookup = manager._q2_adapter.lookup(identity.execution, wait_ms=0)
            detail = lookup.reason
            if lookup.kind == "found" and lookup.completion is not None:
                completion = manager._q2_adapter.finalize_completion(lookup.completion, identity=identity)
                if completion.finality:
                    record = manager._retain_final_completion(identity, completion, for_cleanup=True)
                elif completion.success is False:
                    from .state import record_unresolved

                    detail = completion.finality_reason or "failed_attempt_finality_uncertain"
                    record_unresolved(
                        config, identity, reason=detail,
                        observed_at=completion.finished_at or manager._current_timestamp(),
                    )
            if not record or record["status"] not in {self.STATUSES.SUCCESS, self.STATUSES.FAILED}:
                closed = reservations.close_unresolved(task_key, execution, job["owner"]) if job else None
                if closed:
                    result = manager._resume_cleanup(
                        identity, closed, record=None, reason=closed["closed_reason"],
                        mode="reconciliation", resumed=False,
                    )
                    if result["status"] == "uncertain":
                        summary["uncertain"][task_key] = result["reason"]
                    else:
                        summary["cleaned"][task_key] = result
                    return
                detail = detail or (
                    "q2 execution result missing" if lookup.kind == "missing" else "execution finality is uncertain"
                )
                summary["skipped"][task_key] = summary["uncertain"][task_key] = detail
                return
            mode = "terminal"
            reason = record.get("reason") or f"completed with {record['status']} outcome"

        if job:
            closed, changed = reservations.begin_close(
                task_key, execution=execution, owner=job["owner"], mode=mode, reason=reason,
            )
            if closed is None:
                raise RuntimeError("Reservation changed during reconciliation.")
            if closed.get("cleanup_pending") is False:
                return
            resumed = not changed and invalidated is None
        else:
            closed, resumed = None, False
        result = manager._resume_cleanup(
            identity, closed, record=record, reason=reason, mode=mode, resumed=resumed,
        )
        if result["status"] == "uncertain":
            summary["uncertain"][task_key] = result["reason"]
        else:
            summary["cleaned"][task_key] = result

    def _retain_final_completion(self, identity, completion, *, for_cleanup=False):
        """Publish only the completion admitted by the matching reservation."""
        if not completion.finality:
            return None
        if completion.execution and completion.execution.id != identity.execution.id:
            raise ValueError("Completion execution does not match retained identity")
        config = self.get_coordination_config()
        if config.database_alias is not None:
            from .database_execution import read_execution_evidence
            from django.utils.dateparse import parse_datetime

            execution, _, _ = read_execution_evidence(config.database_alias, identity.execution.id)
            record = execution.evidence.get("outcome") if execution is not None else None
            if record:
                return {**record, **{key: parse_datetime(record[key]) for key in ("finished_at", "expires_at")}}
            return None
        reservations = Reservations(self)
        job = reservations.read(identity.task_key)
        managed = identity.execution.locator.get("lease_managed") or (job and job["execution"] is not None)
        if managed:
            if completion.finished_at is None:
                completion = replace(completion, finished_at=self._current_timestamp())
            completion = reservations.accept_terminal(identity.task_key, identity.execution.id, completion)
            if completion is None:
                return None
        elif job and job["state"] in {"closed", "expired"}:
            return None
        return publish_terminal(self.get_coordination_config(), identity, completion, for_cleanup=for_cleanup)

    def _recover_terminal_record(self, identity, job, record):
        """Recover an admitted result without extending its public retention."""
        completion = job.get("terminal_completion")
        if record is None and completion is not None:
            return publish_terminal(self.get_coordination_config(), identity, completion, for_cleanup=True)
        return record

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
        if alias is not None:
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

        reservations = Reservations(manager)
        job = reservations.read(task_key)
        execution = identity.execution.id
        if job is None or job.get("execution") != execution:
            return {"status": "uncertain", "reason": "matching reservation ownership could not be established"}
        config = manager.get_coordination_config()
        register_task(config, task_key)
        override = {
            "actor": actor.strip(), "reason": reason.strip(), "at": self._current_timestamp().isoformat(),
        } if release_despite_unknown_effects else None
        closed, changed = reservations.begin_close(
            task_key, execution=execution, owner=job["owner"], mode="force", reason=reason.strip(),
            override=override,
        )
        if closed is None:
            return {"status": "uncertain", "reason": "reservation changed during force cleanup"}
        record = get_terminal_record(config, identity, for_cleanup=True)
        return manager._resume_cleanup(
            identity, closed, record=record, reason=reason.strip(), mode="force", resumed=not changed,
        )

    def _resume_cleanup(self, identity, job, *, record, reason, mode, resumed):
        """Recover the canonical result and finish the matching cleanup journal."""
        if job:
            reason = job.get("closed_reason") or reason
            mode = job.get("cleanup_mode") or mode
            record = self._recover_terminal_record(identity, job, record)
        terminal = record is not None and record["status"] in {self.STATUSES.SUCCESS, self.STATUSES.FAILED}
        result = {
            "status": "resumed" if resumed else "cleaned",
            "reason": reason,
            "execution_unknown": not terminal and mode not in {"rejected", "expiry"},
        }
        if job and job.get("cleanup_pending") is False:
            if (override := job.get("release_override")):
                log.warning("Releasing handover for task %s under operator override: %s", identity.task_key, override)
                result["release_override"] = override
            Reservations(self).clear_resolved_handover(identity.task_key, job)
            return {**result, "status": "already_cleaned"}
        if job and not Reservations(self).can_release(job):
            return {
                **result, "status": "uncertain", "execution_unknown": True,
                "reason": "Admission is closed and the reservation is held pending safe release evidence or an audited override.",
            }
        if job and (override := job.get("release_override")):
            log.warning("Releasing task %s under operator override: %s", identity.task_key, override)
            result["release_override"] = override
        return {
            **result,
            **self._cleanup_task_artifacts(identity, job, reason=reason, record=record if terminal else None),
        }

    def _cleanup_task_artifacts(self, identity, job, *, reason, record):
        """Remove artifacts before marking the exact cleanup journal complete."""
        task_name = identity.task_key
        execution = identity.execution.id
        reservations = Reservations(self)
        tracking_key = f"{self.conflict_prefix}{task_name}"
        legacy_resources = self.cache.get(tracking_key, set()) or set()
        progress_key = f"{self.progress_prefix}{task_name}"
        released = reservations.release_closed(
            task_name, execution=execution, owner=job["owner"]
        ) if job else {"released": 0, "pending": 0}
        legacy_deleted = sum(bool(self.cache.delete(legacy_key)) for legacy_key in legacy_resources)
        progress_removed = int(bool(self.cache.delete(progress_key)))
        legacy_active = self.cache.get(self.active_prefix, set()) or set()
        if task_name in legacy_active:
            self.cache.set(self.active_prefix, set(legacy_active) - {task_name}, timeout=None)
        dashboard_removed = self.cleanup_dashboard_data(task_name) or 0

        self._emit_lifecycle(
            event="cleanup",
            task_name=task_name,
            required=self._requires_cleanup_lifecycle,
            status=record["status"] if record else self.STATUSES.UNKNOWN,
            message=reason,
            result=record.get("details") if record else None,
            timestamp=record.get("finished_at") if record else None,
            canonical_terminal=True,
        )

        if job:
            reservations._membership(task_name, job["owner"], False)
            if not reservations.finish_cleanup(task_name, execution=execution, owner=job["owner"]):
                raise RuntimeError(f"Cleanup journal could not be completed for task {task_name!r}.")

        return {
            "conflict_lock_keys": released["released"] + released["pending"] + legacy_deleted,
            "progress_entries": progress_removed,
            "dashboard_records": dashboard_removed,
        }

    def add_conflict_ids(
        self, task_name: str, conflict_ids: dict[str, set[Hashable]]
    ) -> bool:
        """Add exclusive resources and undo only this batch on conflict."""
        from .context import get_current_task

        context = get_current_task()
        lease = context.lease if context and context.task_name == task_name else None
        if lease is not None:
            lease.check()
        try:
            return Reservations(self).add(task_name, conflict_ids, attempt=lease.attempt if lease else None)
        except ReservationError:
            return False

    def check_conflict(self, object_data: dict[str, list[Hashable]]) -> set[Hashable]:
        """Check if objects are currently locked by other tasks.

        Performs direct per-object lock key lookups (no task scanning).

        Args:
            object_data: Dict mapping model names to lists of object IDs.
                Example: {'myapp.Book': [1, 2, 3], 'myapp.Author': [10, 20]}

        Returns:
            set: Set of object IDs that are currently locked by other tasks.
        """
        conflicts = set()
        alias = self.get_coordination_config().database_alias
        if alias is not None:
            from .database_resources import resource_key
            from .models import Resource

            keys = {
                resource_key(self.conflict_model_prefix, model, pk): pk
                for model, ids in object_data.items() for pk in ids
            }
            owned = Resource.objects.using(alias).filter(pk__in=keys, execution_id__isnull=False)
            return {keys[key] for key in owned.values_list("pk", flat=True)}

        reservations = Reservations(self)
        for model_name, obj_ids in object_data.items():
            for obj_id in obj_ids:
                if reservations.conflicts(model_name, obj_id):
                    conflicts.add(obj_id)

        if conflicts:
            log.warning(f"Conflict detected with IDs {conflicts}")
        # else:
        #     log.debug("No conflicts detected")

        return conflicts

    def remove_conflict_ids(
        self, task_name: str, conflict_ids: Optional[dict[Hashable]] = None
    ):
        """Release the task's own locks while preserving registry membership."""
        log.debug(
            f"remove_conflict_ids for task_name: {task_name}, conflict_ids: {conflict_ids}"
        )
        identity = self.get_task_identity(task_name)
        Reservations(self).close(
            task_name, execution=identity.execution.id if identity else None, remove_member=False,
        )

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
            from .state import retired_key

            if self.cache.get(retired_key(self.get_coordination_config(), task_name)) is not None:
                return progress_key
            self.cache.set(progress_key, self.STATUSES.PENDING, self.progress_ttl)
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
            from .state import retired_key
            from .context import get_current_task

            config = self.get_coordination_config()
            if config.database_alias is None and self.cache.get(retired_key(config, task_name)) is not None:
                return
            reservations = Reservations(self) if config.database_alias is None else None
            context = get_current_task()
            lease = context.lease if context and context.task_name == task_name else None
            if lease is not None:
                lease.check()
            reservation = reservations.read(task_name) if reservations is not None else None
            if reservation and reservation.get("state") in {"closed", "terminal"}:
                return
            identity = self.get_task_identity(task_name)
            observation = self.get_task_observation(task_name, cache_only=True, expected_identity=identity)
            if observation["terminal"]:
                return
            if identity is not None and (
                lease is None or (
                    lease.reservations.execution_id == identity.execution.id if reservations is None
                    else reservation and reservation.get("execution") == identity.execution.id
                )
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
            reservation = reservations.read(task_name) if reservations is not None else None
            retired = config.database_alias is None and self.cache.get(retired_key(config, task_name)) is not None
            if retired or (reservation and reservation.get("state") in {"closed", "terminal"}):
                self.cache.delete(progress_key)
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
            from .state import retired_key

            config = self.get_coordination_config()
            if config.database_alias is None and self.cache.get(retired_key(config, task_name)) is not None:
                return None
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

    def clear_expired_progress_keys(self) -> None:
        """Clear expired progress keys based on active tasks."""
        active_tasks = self.get_active_tasks()
        for task_name in active_tasks:
            progress_key = f"{self.progress_prefix}{task_name}"
            try:
                # Check if key exists but value is None (expired or cleared)
                if self.cache.get(progress_key) is None and self.cache.has_key(
                    progress_key
                ):
                    self.cache.delete(progress_key)
                    log.debug(f"Cleared expired progress key for {task_name}")
            except Exception as e:
                log.warning(f"Failed to clear expired progress for {task_name}: {e}")

    # =============================================================================
    # Lifecycle Events
    # =============================================================================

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
            if self.get_coordination_config().database_alias is not None:
                return
            try:
                self.remove_active_task(task_name)
            except Exception:
                log.exception("Could not clean active task state for %s", task_name)
            self._emit_lifecycle(event="cleanup", task_name=task_name, status=status)
            log.debug(
                "Handled completion for task_name %s (status: %s)", task_name, status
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
