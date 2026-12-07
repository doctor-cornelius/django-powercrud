"""
Async task functions for django-q2 (and future backends like Celery)
"""

from time import monotonic

from django.apps import apps

from powercrud.logging import get_logger
from powercrud.bulk_persistence import (
    BulkUpdateExecutionContext,
    resolve_bulk_update_persistence_backend,
)

from .mixins.bulk_mixin import BulkMixin
from .async_manager import AsyncManager
from task_coordinator.config import CoordinatorConfig
from task_coordinator.exceptions import AsyncConfigurationError
from task_coordinator.reconstruction import construction_scope
from task_coordinator.q2 import Q2Adapter
from powercrud.async_outcomes import BusinessOutcome
from powercrud.async_write_protection import validate_write_protection
from task_coordinator.context import (
    bind_task_context,
    get_current_task,
    reset_task_context,
)

log = get_logger(__name__)


def _require_guarded_attempt(model, kwargs):
    """Reject a guarded payload when the worker cannot enforce its write permit."""
    required = kwargs.pop("_require_write_protection", False)
    task = get_current_task()
    if task and task.coordination_config and task.coordination_config.database_alias is not None:
        return
    if validate_write_protection(model, required=required):
        if task is None or task.lease is None:
            raise AsyncConfigurationError("Write protection requires a coordinator-managed worker attempt.")


def bulk_delete_task(model_path, selected_ids, user_id, **kwargs):
    """
    Async bulk delete worker (django-q2 compatible).

    - No dependency on BulkTask ORM.
    - Reports progress via AsyncManager using task_key injected by AsyncManager.
    - Uses BulkMixin business logic for deletion.
    """
    manager_class_path = kwargs.pop("manager_class", None)
    manager_config = kwargs.pop("manager_config", None)
    coordinator_snapshot = kwargs.pop("_coordinator_config", None)
    bulk_update_persistence_backend_path = kwargs.pop(
        "bulk_update_persistence_backend_path", None
    )
    bulk_update_persistence_backend_config = kwargs.pop(
        "bulk_update_persistence_backend_config", None
    )
    # Retrieve task identifier injected by AsyncManager
    task_name = kwargs.pop("task_key", None) or kwargs.get("task_name")

    # DEBUG: Show what we actually received
    log.debug("[WORKER] bulk_delete_task STARTED")
    log.debug(f"[WORKER] extracted task_name={task_name}")
    log.debug(f"[WORKER] model_path={model_path}")
    log.debug(f"[WORKER] selected_ids={selected_ids}")
    log.debug(f"[WORKER] kwargs keys={list(kwargs.keys())}")

    context_token = None
    manager = None
    try:
        if coordinator_snapshot is not None:
            with construction_scope(
                CoordinatorConfig.from_snapshot(coordinator_snapshot), Q2Adapter()
            ):
                current = get_current_task()
                manager = current.manager if current else None
                if manager is None:
                    manager = AsyncManager.resolve_manager(manager_class_path, config=manager_config)
        else:
            current = get_current_task()
            manager = current.manager if current else None
            if manager is None:
                manager = AsyncManager.resolve_manager(manager_class_path, config=manager_config)
        if task_name and get_current_task() is None:
            get_config = getattr(manager, "get_coordination_config", None)
            coordination_config = get_config() if callable(get_config) else None
            context_token = bind_task_context(
                task_name, manager_class_path, manager=manager,
                coordination_config=coordination_config,
            )
        if task_name:
            manager.update_progress(task_name, "starting delete")

        model_class = apps.get_model(model_path)
        _require_guarded_attempt(model_class, kwargs)
        queryset = model_class.objects.filter(pk__in=selected_ids)

        # Use the shared business logic with progress callback
        mixin = BulkMixin()

        def progress_cb(current, total):
            if task_name:
                manager.update_progress(task_name, f"deleting: {current}/{total}")

        result = mixin._perform_bulk_delete(queryset, progress_callback=progress_cb)

        success = bool(result.get("success"))
        processed = int(result.get("success_records", 0))

        if task_name:
            if success:
                manager.update_progress(
                    task_name, f"completed delete: {processed} processed"
                )
            else:
                manager.update_progress(
                    task_name, f"failed delete: {result.get('errors')}"
                )

        errors = result.get("errors") or []
        if success:
            outcome_status = "success"
        elif processed:
            outcome_status = "partial"
        else:
            outcome_status = "failed"
        return BusinessOutcome(
            status=outcome_status,
            processed_count=processed,
            total_count=len(selected_ids),
            message=("Delete completed" if success else "Delete failed"),
            errors=errors,
            value={"operation": "delete"},
        )

    except Exception as e:
        log.error(f"Bulk delete task failed: {e}", exc_info=True)
        current_task = get_current_task()
        if current_task and current_task.database_write is not None:
            raise
        try:
            if task_name:
                manager.update_progress(task_name, f"failed delete: {e}")
        except Exception:
            pass
        return BusinessOutcome(
            status="failed",
            processed_count=None,
            total_count=len(selected_ids),
            message=f"Delete failed: {e}",
            errors=[{"type": type(e).__name__, "message": str(e)}],
            value={"operation": "delete"},
        )
    finally:
        if context_token is not None:
            reset_task_context(context_token)


def bulk_update_task(
    model_path,
    selected_ids,
    user_id,
    bulk_fields,
    fields_to_update,
    field_data,
    **kwargs,
):
    """
    Async bulk update worker (django-q2 compatible).

    - No dependency on BulkTask ORM.
    - Reports progress via AsyncManager using task_key injected by AsyncManager.
    - Uses BulkMixin business logic for updates.
    """
    manager_class_path = kwargs.pop("manager_class", None)
    manager_config = kwargs.pop("manager_config", None)
    coordinator_snapshot = kwargs.pop("_coordinator_config", None)
    bulk_update_persistence_backend_path = kwargs.pop(
        "bulk_update_persistence_backend_path", None
    )
    bulk_update_persistence_backend_config = kwargs.pop(
        "bulk_update_persistence_backend_config", None
    )
    # Retrieve task identifier injected by AsyncManager
    task_name = kwargs.pop("task_key", None) or kwargs.get("task_name")

    # DEBUG: Show what we actually received
    log.debug("[WORKER] bulk_update_task STARTED")
    log.debug(f"[WORKER] extracted task_name={task_name}")
    log.debug(f"[WORKER] model_path={model_path}")
    log.debug(f"[WORKER] selected_ids={selected_ids}")
    log.debug(f"[WORKER] kwargs keys={list(kwargs.keys())}")

    context_token = None
    manager = None
    try:
        if coordinator_snapshot is not None:
            with construction_scope(
                CoordinatorConfig.from_snapshot(coordinator_snapshot), Q2Adapter()
            ):
                current = get_current_task()
                manager = current.manager if current else None
                if manager is None:
                    manager = AsyncManager.resolve_manager(manager_class_path, config=manager_config)
        else:
            current = get_current_task()
            manager = current.manager if current else None
            if manager is None:
                manager = AsyncManager.resolve_manager(manager_class_path, config=manager_config)
        if task_name and get_current_task() is None:
            get_config = getattr(manager, "get_coordination_config", None)
            coordination_config = get_config() if callable(get_config) else None
            context_token = bind_task_context(
                task_name, manager_class_path, manager=manager,
                coordination_config=coordination_config,
            )
        if task_name:
            manager.update_progress(task_name, "starting update")

        model_class = apps.get_model(model_path)
        _require_guarded_attempt(model_class, kwargs)
        queryset = model_class.objects.filter(pk__in=selected_ids)

        last_row_progress = None

        def progress_cb(current, total):
            """Publish the first row and pace intermediate reports within this job."""
            nonlocal last_row_progress
            if not task_name:
                return
            now = monotonic()
            if last_row_progress is None or now - last_row_progress >= 1:
                manager.update_progress(task_name, f"updating: {current}/{total}")
                last_row_progress = now

        backend = resolve_bulk_update_persistence_backend(
            bulk_update_persistence_backend_path,
            config=bulk_update_persistence_backend_config,
        )
        context = BulkUpdateExecutionContext(
            mode="async",
            model_path=model_path,
            selected_ids=tuple(selected_ids),
            user_id=user_id,
            task_name=task_name,
            manager_class_path=manager_class_path,
        )
        result = backend.persist_bulk_update(
            queryset=queryset,
            bulk_fields=bulk_fields,
            fields_to_update=fields_to_update,
            field_data=field_data,
            context=context,
            progress_callback=progress_cb,
        )

        success = bool(result.get("success"))
        processed = int(result.get("success_records", 0))

        if task_name:
            if success:
                manager.update_progress(
                    task_name, f"completed update: {processed} processed"
                )
            else:
                manager.update_progress(
                    task_name, f"failed update: {result.get('errors')}"
                )

        errors = result.get("errors") or []
        if success:
            outcome_status = "success"
        elif processed:
            outcome_status = "partial"
        else:
            outcome_status = "failed"
        return BusinessOutcome(
            status=outcome_status,
            processed_count=processed,
            total_count=len(selected_ids),
            message=("Update completed" if success else "Update failed"),
            errors=errors,
            value={"operation": "update"},
        )

    except Exception as e:
        log.error(f"Bulk update task failed: {e}", exc_info=True)
        current_task = get_current_task()
        if current_task and current_task.database_write is not None:
            raise
        try:
            if task_name:
                manager.update_progress(task_name, f"failed update: {e}")
        except Exception:
            pass
        return BusinessOutcome(
            status="failed",
            processed_count=None,
            total_count=len(selected_ids),
            message=f"Update failed: {e}",
            errors=[{"type": type(e).__name__, "message": str(e)}],
            value={"operation": "update"},
        )
    finally:
        if context_token is not None:
            reset_task_context(context_token)


# # Future: Celery wrappers
# try:
#     from celery import shared_task

#     @shared_task
#     def bulk_celery_delete_task(task_id, model_path, selected_ids, user_id):
#         return bulk_delete_task(task_id, model_path, selected_ids, user_id)

#     @shared_task
#     def bulk_celery_update_task(task_id, model_path, selected_ids, user_id, bulk_fields, fields_to_update, field_data):
#         return bulk_update_task(task_id, model_path, selected_ids, user_id, bulk_fields, fields_to_update, field_data)

# except ImportError:
#     # Celery not available
#     pass
