import json

from django.conf import settings
from django.db import router, transaction
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpResponse, HttpResponseForbidden, HttpResponseServerError
from typing import List, Tuple
from django.shortcuts import render
from django.urls import reverse

from ..async_manager import AsyncManager
from ..async_manager import AsyncConfigurationError
from ..async_manager import AsyncDisabledError
from powercrud._async_dependency import coordinator_available, require_coordinator
from powercrud.conf import DEFAULTS, get_powercrud_setting
from powercrud.logging import get_logger
from .config_mixin import get_template_candidates, get_template_name, resolve_config

if coordinator_available:
    from task_coordinator.q2 import Q2Adapter

log = get_logger(__name__)


def _has_held_bulk_resources(alias, keys):
    """Check selected resource keys within the coordinator's bind budget."""
    from task_coordinator.database_resources import resource_key_batches
    from task_coordinator.models import Resource

    held = Resource.objects.using(alias).filter(execution_id__isnull=False)
    return any(
        held.filter(pk__in=batch).exists()
        for batch in resource_key_batches(keys, fixed_binds=1)
    )


class AsyncMixin:
    """
    Provides asynchronous bulk processing capabilities.
    """

    # bulk async methods
    def get_bulk_async_enabled(self) -> bool:
        """
        Determine whether this view opts into async bulk processing.

        Returns:
            bool: True when this view opts into async bulk processing
        """

        cfg = resolve_config(self)
        return bool(cfg.bulk_async)

    def get_bulk_min_async_records(self) -> int:
        """
        Get the minimum number of records required to trigger async processing.

        Returns:
            int: Minimum record count for async processing
        """
        return resolve_config(self).bulk_min_async_records

    def get_bulk_async_backend(self) -> str:
        """
        Get the configured async backend.

        Returns:
            str: Backend name ('q2', 'celery', 'asgi')
        """
        return resolve_config(self).bulk_async_backend

    def get_bulk_async_notification(self) -> str:
        """
        Get the configured notification method for async operations.

        Returns:
            str: Notification method ('status_page', 'messages', 'email', 'callback', 'none')
        """
        return resolve_config(self).bulk_async_notification

    def should_process_async(self, record_count: int) -> bool:
        """
        Determine if a bulk operation should be processed asynchronously.

        Args:
            record_count: Number of records to be processed

        Returns:
            bool: True if operation should be async, False for sync processing
        """
        if not self.get_bulk_async_enabled():
            return False
        result = record_count >= self.get_bulk_min_async_records()
        return result

    def is_async_backend_available(self) -> bool:
        """
        Check if the configured async backend is available and properly configured.

        Returns:
            bool: True if backend is available, False otherwise
        """
        backend = self.get_bulk_async_backend()

        if backend == "q2":
            return coordinator_available and Q2Adapter.is_available()

        # Future backends (celery, etc.) would be checked here
        return False

    def validate_async_configuration(self) -> Tuple[bool, List[str]]:
        """
        Return a quiet diagnostic result for the selected view manager.
        """
        try:
            self._validate_async_manager(self.get_async_manager())
        except AsyncConfigurationError as exc:
            return False, [str(exc)]
        return True, []

    def _validate_async_manager(self, async_manager):
        """Run explicit-use checks and retain an actionable backend boundary."""
        require_coordinator()
        try:
            enabled = get_powercrud_setting("ASYNC_ENABLED", DEFAULTS["ASYNC_ENABLED"])
        except ImproperlyConfigured as exc:
            raise AsyncConfigurationError(str(exc)) from exc
        if not isinstance(enabled, bool):
            raise AsyncConfigurationError("ASYNC_ENABLED must be a boolean value.")
        if not enabled:
            raise AsyncDisabledError(
                "Async task launches are disabled; set POWERCRUD_SETTINGS['ASYNC_ENABLED'] = True."
            )
        if self.get_bulk_async_backend() != "q2":
            raise AsyncConfigurationError(
                f"Unsupported async backend '{self.get_bulk_async_backend()}'; configure the supported 'q2' backend."
            )
        validator = getattr(async_manager, "validate_async_configuration", None)
        if not callable(validator):
            raise AsyncConfigurationError(
                "The configured async manager must implement validate_async_configuration()."
            )
        validator()

    def get_conflict_checking_enabled(self):
        """Check if conflict checking is enabled using new AsyncManager system."""

        cfg = resolve_config(self)
        return self.get_guarded_handover_alias() is not None or bool(
            cfg.bulk_async_conflict_checking and self.get_bulk_async_enabled()
        )

    def get_guarded_handover_alias(self):
        """Find the live guard policy for the manager serving this view."""
        if not getattr(settings, "TASK_COORDINATOR_GUARDED_HANDOVER", {}):
            return None
        from task_coordinator.write_protection import guarded_handover_alias

        return guarded_handover_alias(self.get_async_manager().get_coordination_config())

    def _with_database_post_guard(self, action, *, creating=False):
        """Protect an ordinary write before its handler loads the object."""
        if not getattr(settings, "TASK_COORDINATOR_DATABASE_ALIAS", None):
            return action()
        manager = self.get_async_manager()
        alias = manager.get_coordination_config().database_alias
        if alias is None:
            return action()
        from task_coordinator.database_resources import ResourceContention, ordinary_write, resource_key
        from task_coordinator.config import database_timing

        pk = self.kwargs.get(getattr(self, "pk_url_kwarg", "pk")) or self.kwargs.get("id")
        if (pk is None and not creating) or router.db_for_write(self.model) != alias:
            return HttpResponse("The protected record's write route could not be established.", status=409)
        keys = set()
        if not creating:
            keys.add(resource_key(manager.conflict_model_prefix, self.model._meta.label_lower, self.model._meta.pk.to_python(pk)))
        try:
            with ordinary_write(alias, keys, timeout=database_timing(manager.conflict_ttl)["RESOURCE_INIT_WAIT"]):
                self._database_post_alias = alias
                try:
                    return action()
                finally:
                    self._database_post_alias = None
        except ResourceContention:
            if creating:
                return HttpResponse("A related record is locked by another operation.", status=409)
            self._database_post_conflict = True
            try:
                return action()
            finally:
                self._database_post_conflict = False

    def get_queryset(self):
        """Load protected mutation objects from the writer connection."""
        queryset = super().get_queryset()
        alias = getattr(self, "_database_post_alias", None)
        return queryset.using(alias) if alias is not None else queryset

    def _protect_database_form(self, form):
        """Guard validated relationships before the form persistence hook runs."""
        if getattr(self, "_database_post_alias", None) is None:
            return
        from django.db import models
        from task_coordinator.relationships import RelationshipGuard
        from .form_mixin import FormMixin
        from .inline_editing_mixin import InlineEditingMixin

        if (
            type(self).persist_single_object not in {FormMixin.persist_single_object, InlineEditingMixin.persist_single_object}
            and not getattr(self, "database_cooperating_form_persistence", False)
        ):
            raise AsyncConfigurationError("Custom form persistence requires a cooperating database write guard.")

        foreign_keys = {}
        many_to_many = {}
        for field in form.instance._meta.get_fields():
            if field.name not in form.cleaned_data:
                continue
            if isinstance(field, models.ForeignKey):
                foreign_keys[field.name] = form.cleaned_data[field.name]
            elif isinstance(field, models.ManyToManyField):
                many_to_many[field.name] = form.cleaned_data[field.name]
        RelationshipGuard(self.get_async_manager()).protect_changes(
            form.instance, foreign_keys=foreign_keys, many_to_many=many_to_many,
        )

    def get_async_manager_class(self):
        """Return the AsyncManager class to use for this view.

        Resolution order:
        1. Explicit `async_manager_class` attribute (class/callable)
        2. Import path via `async_manager_class_path`
        3. Global `POWERCRUD_SETTINGS["ASYNC_MANAGER_DEFAULT"]["manager_class"]`
        4. Base `AsyncManager`
        """
        cfg = resolve_config(self)
        manager_cls = getattr(self, "async_manager_class", None) or getattr(
            cfg, "async_manager_class", None
        )
        if manager_cls:
            return manager_cls

        path = getattr(self, "async_manager_class_path", None) or getattr(
            cfg, "async_manager_class_path", None
        )
        if path:
            return self._import_manager(path)

        from powercrud.conf import get_powercrud_setting

        default_cfg = get_powercrud_setting("ASYNC_MANAGER_DEFAULT", {}) or {}
        default_path = default_cfg.get("manager_class")
        if default_path:
            return self._import_manager(default_path)

        return AsyncManager

    def _import_manager(self, dotted_path: str):
        from importlib import import_module

        try:
            module_path, class_name = dotted_path.rsplit(".", 1)
            module = import_module(module_path)
            return getattr(module, class_name)
        except Exception as exc:
            raise AsyncConfigurationError(
                f"Could not import explicitly selected async manager '{dotted_path}'."
            ) from exc

    def get_async_manager_class_path(self) -> str:
        manager_class = self.get_async_manager_class()
        return f"{manager_class.__module__}.{manager_class.__qualname__}"

    def get_async_manager_config(self):
        cfg = resolve_config(self)
        if cfg.async_manager_config is not None:
            return cfg.async_manager_config
        from powercrud.conf import get_powercrud_setting

        default_cfg = get_powercrud_setting("ASYNC_MANAGER_DEFAULT", {}) or {}
        return default_cfg.get("config")

    def get_async_manager(self):
        manager_class = self.get_async_manager_class()
        config = self.get_async_manager_config()

        if config is None:
            return manager_class()

        try:
            coerced_config = self._coerce_manager_config(manager_class, config)
            if coerced_config is None:
                return manager_class()
            manager = manager_class(config=coerced_config)
            # The mixin is the factory that selected and supplied this config.
            # Preserve it for the base export hook; custom hooks still own their
            # own export behavior and are not inferred from arbitrary attributes.
            if (
                hasattr(manager, "_factory_manager_config")
                and type(manager).export_manager_config
                is AsyncManager.export_manager_config
            ):
                manager._factory_manager_config = coerced_config
            return manager
        except TypeError as exc:
            raise AsyncConfigurationError(
                f"Selected async manager {manager_class.__module__}.{manager_class.__qualname__} "
                "cannot accept its configured application manager settings."
            ) from exc

    def get_bulk_task_title(self, *, operation, selected_count, field_labels):
        """Describe the submitted operation using its field and model labels."""
        options = self.model._meta
        label = options.verbose_name if selected_count == 1 else options.verbose_name_plural
        target = f"{selected_count:,} {label}"
        if operation == "delete":
            return f"Delete {target}"
        if not field_labels:
            return f"Bulk edit {target}"
        labels = field_labels[0]
        if len(field_labels) > 1:
            labels = f"{', '.join(field_labels[:-1])} and {field_labels[-1]}"
        return f"Bulk edit {labels} on {target}"

    def _prepare_async_bulk_field_data(self, field_data):
        """Reduce display-oriented bulk metadata to q2-safe worker values."""
        prepared = []
        for item in field_data:
            field_name = item["field"]
            model_field = self.model._meta.get_field(field_name)
            source_info = item.get("info") or {}
            info = {
                "type": model_field.get_internal_type(),
                "is_relation": model_field.is_relation,
                "is_m2m": model_field.many_to_many,
                "null": bool(getattr(model_field, "null", False)),
                "blank": bool(getattr(model_field, "blank", False)),
                "choices": bool(getattr(model_field, "choices", None)),
                "verbose_name": str(
                    source_info.get("verbose_name", model_field.verbose_name)
                ),
            }
            prepared.append(
                {
                    "field": field_name,
                    "value": item.get("value"),
                    "info": info,
                    "m2m_action": item.get("m2m_action"),
                    "m2m_values": list(item.get("m2m_values") or []),
                }
            )
        return prepared

    def _coerce_manager_config(self, manager_class, config):
        if config is None:
            return None

        if isinstance(config, dict):
            try:
                from powercrud.async_dashboard import (
                    AsyncDashboardConfig,
                    ModelTrackingAsyncManager,
                )
            except ImportError:
                return config
            if issubclass(manager_class, ModelTrackingAsyncManager):
                return AsyncDashboardConfig(**config)

        return config

    def _check_for_conflicts(self, selected_ids=None):
        """Check for conflicts using new AsyncManager conflict detection system."""
        guarded = self.get_guarded_handover_alias() is not None
        if not guarded and not self.get_bulk_async_enabled():
            return False

        try:
            async_manager = self.get_async_manager()
            if not selected_ids:
                return False

            model_name = f"{self.model._meta.app_label}.{self.model._meta.model_name}"
            normalized_ids = [str(pk) for pk in selected_ids]
            conflict_data = {model_name: normalized_ids}
            conflicts = async_manager.check_conflict(conflict_data)
            return len(conflicts) > 0

        except Exception as e:
            log.error(f"Error checking conflicts: {e}")
            return guarded

    def _check_single_record_conflict(self, pk):
        """Check if a single record is involved in any bulk operation"""
        if pk is None:
            return False
        return self._check_for_conflicts(selected_ids=[pk])

    def _guarded_conflict_before_load(self):
        """Check handover before loading the record that a POST may persist."""
        if getattr(self, "_database_post_conflict", False):
            return True
        if getattr(self, "_database_post_alias", None):
            return False
        if self.get_guarded_handover_alias() is None:
            return False
        pk = self.kwargs.get(getattr(self, "pk_url_kwarg", "pk")) or self.kwargs.get("pk")
        if pk is None:
            pk = self.get_object().pk
        return self._check_single_record_conflict(pk)

    def _render_conflict_response(self, request, pk, operation):
        """Render conflict response for single operations"""
        conflict_message = (
            f"Cannot {operation} - bulk operation in progress on "
            f"{self.model._meta.verbose_name_plural}. Please try again later."
        )
        context = {
            "conflict_detected": True,
            "conflict_message": conflict_message,
            "object": getattr(self, "object", None),
        }
        component_name = (
            "delete_conflict" if operation == "delete" else "form_conflict"
        )
        context_name = f"{component_name}_template_paths"
        component_paths_getter = getattr(
            self, "get_focused_component_template_paths", None
        )
        if callable(component_paths_getter):
            context[context_name] = component_paths_getter(component_name)
        else:
            context[context_name] = get_template_candidates(
                resolve_config(self), f"partial/{component_name}.html"
            )

        if hasattr(request, "htmx") and request.htmx:
            if operation == "delete":
                template = get_template_name(
                    resolve_config(self), "object_confirm_delete.html#conflict_detected"
                )
            else:
                template = get_template_name(
                    resolve_config(self), "object_form.html#conflict_detected"
                )
            return render(request, template, context)

        # Fallback: simple HTTP response
        return HttpResponse(conflict_message, status=409)

    def _render_bulk_conflict_response(self, request, selected_ids, delete_selected):
        """Render conflict response for bulk operations"""
        component_context_getter = getattr(
            self, "get_bulk_form_component_context", None
        )
        component_context = (
            component_context_getter() if callable(component_context_getter) else {}
        )
        context = {
            "conflict_detected": True,
            "conflict_message": f"Another bulk operation is already running on {self.model._meta.verbose_name_plural}. Please try again later.",
            "selected_count": len(selected_ids),
            "model_name_plural": self.model._meta.verbose_name_plural,
            **component_context,
        }
        return render(
            request,
            get_template_name(
                resolve_config(self), "partial/bulk_edit_errors.html#bulk_edit_conflict"
            ),
            context,
        )

    def _generate_task_key(self, user, selected_ids, operation):
        """Generate task key for duplicate prevention"""
        # Use the storage key + operation as base
        storage_key = self.get_storage_key()  # e.g., "powercrud_bulk_book_"
        operation_type = "delete" if str(operation).lower() == "delete" else "update"

        # Add timestamp to make it unique per attempt
        import time

        timestamp = int(time.time())

        return f"{storage_key}_{operation_type}_{timestamp}"

    def confirm_delete(self, request, *args, **kwargs):
        """Override to check for conflicts before showing delete confirmation"""
        pk = kwargs.get(getattr(self, "pk_url_kwarg", "pk")) or kwargs.get("id")
        if pk is None:
            obj = self.get_object()
            self.object = obj
            pk = obj.pk
        if self.get_conflict_checking_enabled() and self._check_for_conflicts(
            selected_ids=[pk]
        ):
            self.object = getattr(self, "object", None) or self.get_object()
            context = self.get_context_data(
                conflict_detected=True,
                conflict_message=(
                    f"Cannot delete - bulk operation in progress on "
                    f"{self.model._meta.verbose_name_plural}. Please try again later."
                ),
            )
            return self.render_to_response(context)

        # No conflict, proceed normally
        return super().confirm_delete(request, *args, **kwargs)

    def process_deletion(self, request, *args, **kwargs):
        """Protect a deletion across the actual POST handler."""
        return self._with_database_post_guard(lambda: self._process_guarded_deletion(request, *args, **kwargs))

    def _process_guarded_deletion(self, request, *args, **kwargs):
        """Override to check for conflicts before actual deletion"""
        pk = kwargs.get(getattr(self, "pk_url_kwarg", "pk")) or kwargs.get("id")
        if getattr(self, "_database_post_conflict", False):
            self.object = self.get_object()
            if not self.has_power_delete_permission(request, self.object):
                return self.handle_power_permission_denied(request, "delete", obj=self.object)
            return self._render_conflict_response(request, pk, "delete")
        if getattr(self, "_database_post_alias", None):
            return super().process_deletion(request, *args, **kwargs)
        guarded = self.get_guarded_handover_alias() is not None
        if pk is None and guarded:
            pk = self.get_object().pk
        if (
            (guarded or self.get_conflict_checking_enabled())
            and pk
            and self._check_for_conflicts(selected_ids=[pk])
        ):
            if guarded or getattr(request, "htmx", False):
                return self._render_conflict_response(request, pk, "delete")
            return self.confirm_delete(request, *args, **kwargs)

        # No conflict, proceed with deletion
        return super().process_deletion(request, *args, **kwargs)

    def _handle_async_bulk_operation(
        self,
        request,
        selected_ids,
        delete_selected,
        bulk_fields,
        fields_to_update,
        field_data,
    ):
        """Handle async bulk operations using new AsyncManager system"""
        # log.debug("running _handle_async_bulk_operation with new AsyncManager")

        # ✅ Check authentication if required
        cfg = resolve_config(self)
        user = getattr(request, "user", None)
        if not user or user.is_anonymous:
            if not cfg.bulk_async_allow_anonymous:
                return HttpResponseForbidden(
                    "Authentication required for bulk operations"
                )
            user = None  # Handle anonymous user

        # Initialize AsyncManager
        try:
            async_manager = self.get_async_manager()
            self._validate_async_manager(async_manager)
        except AsyncConfigurationError as e:
            log.error("Async bulk operation is unavailable: %s", e)
            return self.async_queue_failure(request, e, selected_ids)
        except Exception as e:
            log.error(f"Failed to initialize AsyncManager: {e}")
            return HttpResponseServerError("Async system unavailable")

        from task_coordinator.exceptions import SubmissionRejected, SubmissionUncertain
        coordinator = getattr(async_manager, "get_coordination_config", lambda: None)()
        coordinator_alias = getattr(coordinator, "database_alias", None)

        # Check for conflicts only after explicit async setup has been validated.
        if coordinator_alias is None and self.get_guarded_handover_alias() is None and self.get_conflict_checking_enabled() and self._check_for_conflicts(
            selected_ids
        ):
            return self._render_bulk_conflict_response(
                request, selected_ids, delete_selected
            )

        # Prepare conflict_ids for new system
        model_name = f"{self.model._meta.app_label}.{self.model._meta.model_name}"
        parse_pk = self.model._meta.pk.to_python if coordinator_alias is not None else int
        conflict_ids = {model_name: {parse_pk(pk) for pk in selected_ids}}

        task_name = async_manager.generate_task_name()
        selected_ids = list(selected_ids)

        try:
            model_path = f"{self.model._meta.app_label}.{self.model.__name__}"
            user_id = user.id if user else None
            task_args = (model_path, selected_ids, user_id)
            task_kwargs = {
                "task_key": task_name,
                "conflict_ids": conflict_ids,
                "user": user,
                "affected_objects": f"{len(selected_ids)} {self.model._meta.verbose_name_plural}",
                "manager_class": f"{type(async_manager).__module__}.{type(async_manager).__qualname__}",
                "manager_config": async_manager.export_manager_config(),
            }
            if delete_selected:
                worker = "powercrud.tasks.bulk_delete_task"
            else:
                worker = "powercrud.tasks.bulk_update_task"
                task_args += (
                    list(bulk_fields),
                    list(fields_to_update),
                    self._prepare_async_bulk_field_data(field_data),
                )
                for option in (
                    "bulk_update_persistence_backend_path",
                    "bulk_update_persistence_backend_config",
                ):
                    getter = getattr(self, f"get_{option}", None)
                    task_kwargs[option] = getter() if getter else getattr(self, option, None)

            labels = ()
            if not delete_selected:
                labels = tuple(item["info"]["verbose_name"] for item in task_args[-1])
            self._bulk_task_display_title = self.get_bulk_task_title(
                operation="delete" if delete_selected else "update",
                selected_count=len(selected_ids),
                field_labels=labels,
            )
            task_kwargs["display_title"] = self._bulk_task_display_title
            pending_id = None

            def submit_bulk_operation():
                """Launch the prepared call on the original request thread."""
                async_manager.launch_async_task(worker, *task_args, **task_kwargs)

            def submit_after_commit():
                """Report a callback failure through progress once the response exists."""
                try:
                    submit_bulk_operation()
                except (SubmissionRejected, AsyncConfigurationError):
                    log.exception("Deferred launch rejected for task %s", task_name)
                    record_deferred_issue("rejected")
                except Exception:
                    log.exception("Deferred launch could not be confirmed for task %s", task_name)
                    record_deferred_issue("uncertain")

            def record_deferred_issue(issue):
                """Retain a callback failure if preparation has not consumed the grant."""
                if coordinator_alias is None:
                    async_manager._record_submission_issue(task_name, issue)
                    return
                from task_coordinator.database_execution import record_submission_issue

                try:
                    record_submission_issue(
                        coordinator_alias, coordinator.key_namespace, task_name, issue, pending_id=pending_id,
                    )
                except Exception:
                    log.exception("Could not retain deferred submission outcome for %s", task_name)

            from powercrud.async_write_protection import validate_write_protection

            if coordinator_alias is None:
                validate_write_protection(self.model)
            database_alias = router.db_for_read(self.model)
            if coordinator_alias is not None:
                from django.db import connections
                from task_coordinator.config import q2_cluster_for_queue, validate_orm_timing
                from task_coordinator.database_execution import validate_database_alias
                from task_coordinator.database_resources import resource_key

                write_alias = router.db_for_write(self.model)
                foreign_transaction = any(
                    conn.alias != write_alias and (
                        conn.in_atomic_block or (conn.connection is not None and not conn.get_autocommit())
                    )
                    for conn in connections.all(initialized_only=True)
                )
                if write_alias != coordinator_alias or foreign_transaction:
                    raise AsyncConfigurationError("Deferred submission must use the coordinator write database.")
                validate_database_alias(write_alias)
                validate_orm_timing(q2_cluster_for_queue(async_manager.qcluster_settings))
                database_alias = write_alias
                task_kwargs["ack_failure"] = True
                if self.get_conflict_checking_enabled():
                    keys = [resource_key(async_manager.conflict_model_prefix, model_name, pk) for pk in selected_ids]
                    if _has_held_bulk_resources(write_alias, keys):
                        return self._render_bulk_conflict_response(request, selected_ids, delete_selected)
            connection = transaction.get_connection(using=database_alias)
            if coordinator_alias is not None and not connection.in_atomic_block and not connection.get_autocommit():
                raise AsyncConfigurationError("Deferred submission requires a Django atomic block.")
            if connection.in_atomic_block:
                from powercrud.async_progress import requester, submission_access_key

                actor = requester(user)
                if coordinator_alias is not None:
                    from task_coordinator.database_execution import reserve_pending_access

                    pending_id = reserve_pending_access(database_alias, coordinator.key_namespace, task_name, actor).pk
                    task_kwargs["_pending_submission_id"] = pending_id
                elif actor is not None:
                    async_manager.cache.set(submission_access_key(async_manager, task_name), actor, timeout=60)
                response = self.async_queue_waiting_for_commit(request, task_name, selected_ids)
                transaction.on_commit(submit_after_commit, using=database_alias)
                return response
            submit_bulk_operation()
        except SubmissionUncertain:
            async_manager._record_submission_issue(task_name, "uncertain")
            return self._render_async_queue_progress(
                request,
                task_name,
                selected_ids,
                submission_message="Submission could not be confirmed. Check this task’s status before trying again.",
            )
        except Exception as exc:
            return self.async_queue_failure(request, error=exc, selected_ids=selected_ids)

        return self.async_queue_success(request, task_name, selected_ids)

    def async_queue_success(self, request, task_name: str, selected_ids: List[int]):
        """Clear selection and render progress for a confirmed submission."""
        self.clear_selection_from_session(request)
        response = self._render_async_queue_progress(request, task_name, selected_ids)
        response["HX-Trigger"] = json.dumps(
            {
                "bulkEditQueued": True,
                "taskName": task_name,
                "message": f"Processing {len(selected_ids)} records in background.",
            }
        )
        return response

    def async_queue_waiting_for_commit(self, request, task_name, selected_ids):
        """Render progress before deferred submission."""
        return self._render_async_queue_progress(
            request,
            task_name,
            selected_ids,
            submission_message="Waiting to submit after the database commits.",
        )

    def _render_async_queue_progress(self, request, task_name, selected_ids, *, submission_message=None):
        """Render the existing progress component with the current submission message."""
        template = get_template_name(
            resolve_config(self), "bulk_edit_form.html#async_queue_success"
        )
        modal_context_getter = getattr(self, "get_modal_context", None)
        modal_context = modal_context_getter() if callable(modal_context_getter) else {}
        component_context_getter = getattr(self, "get_bulk_form_component_context", None)
        component_context = (
            component_context_getter() if callable(component_context_getter) else {}
        )
        response = render(
            request,
            template,
            context={
                "task_name": task_name,
                "selected_count": len(selected_ids),
                "model_name_plural": self.model._meta.verbose_name_plural,
                "progress_url": reverse("powercrud:async_progress"),
                **component_context,
                **modal_context,
                "submission_message": submission_message,
                "display_title": getattr(self, "_bulk_task_display_title", None),
            },
        )
        response["HX-ReTarget"] = self.get_modal_target()
        return response

    def async_queue_failure(
        self, request, error: Exception, selected_ids: List[int]
    ):  # pragma: no cover
        """
        Handles failure during async task queueing using new AsyncManager system.

        Can be overridden to customize or extend failure handling.
        """
        # ✅ Log the error
        log.error(f"Async task queueing failed: {str(error)}", exc_info=True)

        # Return error response
        template_errors = get_template_name(
            resolve_config(self), "partial/bulk_edit_errors.html"
        )
        component_context_getter = getattr(
            self, "get_bulk_form_component_context", None
        )
        component_context = (
            component_context_getter() if callable(component_context_getter) else {}
        )

        response = render(
            request,
            f"{template_errors}#bulk_edit_error",
            context={
                "error": f"Failed to queue background task for {len(selected_ids)} {self.model._meta.verbose_name_plural}:\n\n{str(error)}",
                **component_context,
            },
        )
        response["HX-ReTarget"] = self.get_modal_target()
        return response
