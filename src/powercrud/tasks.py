"""
Async task functions for django-q2 (and future backends like Celery)
"""

from django.apps import apps

from powercrud.logging import get_logger
from powercrud.bulk_persistence import (
    BulkUpdateExecutionContext,
    resolve_bulk_update_persistence_backend,
)

from .mixins.bulk_mixin import BulkMixin
from .async_manager import AsyncManager
from powercrud._coordinator.config import CoordinatorConfig
from powercrud._coordinator.reconstruction import construction_scope
from powercrud._coordinator.q2 import Q2Adapter

log = get_logger(__name__)


def _load_task_records(model_class, selected_ids):
    """Require the worker to load the complete selection before persistence."""
    pk_field = model_class._meta.pk
    expected = {pk_field.to_python(value) for value in selected_ids}
    queryset = model_class.objects.filter(pk__in=expected).distinct()
    if {obj.pk for obj in queryset} != expected:
        raise ValueError("The job could not load all selected records. No changes were made.")
    return queryset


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

    try:
        if coordinator_snapshot is not None:
            with construction_scope(
                CoordinatorConfig.from_snapshot(coordinator_snapshot), Q2Adapter()
            ):
                manager = AsyncManager.resolve_manager(manager_class_path, config=manager_config)
        else:
            manager = AsyncManager.resolve_manager(manager_class_path, config=manager_config)
        if task_name:
            manager.update_progress(task_name, "starting delete")

        model_class = apps.get_model(model_path)
        queryset = _load_task_records(model_class, selected_ids)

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

        return success

    except Exception as e:
        log.error(f"Bulk delete task failed: {e}", exc_info=True)
        try:
            if task_name:
                manager.update_progress(task_name, f"failed delete: {e}")
        except Exception:
            pass
        return False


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

    try:
        if coordinator_snapshot is not None:
            with construction_scope(
                CoordinatorConfig.from_snapshot(coordinator_snapshot), Q2Adapter()
            ):
                manager = AsyncManager.resolve_manager(manager_class_path, config=manager_config)
        else:
            manager = AsyncManager.resolve_manager(manager_class_path, config=manager_config)
        if task_name:
            manager.update_progress(task_name, "starting update")

        model_class = apps.get_model(model_path)
        queryset = _load_task_records(model_class, selected_ids)

        def progress_cb(current, total):
            if task_name:
                manager.update_progress(task_name, f"updating: {current}/{total}")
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

        return success

    except Exception as e:
        log.error(f"Bulk update task failed: {e}", exc_info=True)
        try:
            if task_name:
                manager.update_progress(task_name, f"failed update: {e}")
        except Exception:
            pass
        return False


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
