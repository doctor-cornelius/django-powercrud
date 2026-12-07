# Bulk Editing (Async)

When bulk updates take too long for a request/response cycle, move them to the background with django-q2. This chapter builds on [Bulk editing (synchronous)](./bulk_edit_sync.md) by adding async queueing, conflict locks, progress polling, and cleanup.

This is an opt-in production layer, not the next required step after synchronous bulk editing. Use it when a normal bulk request may take too long, needs visible progress, or must prevent overlapping work on the same records.

The tested and supported PowerCRUD bulk-selection size is up to 1,000 selected records. Raising `POWERCRUD_SETTINGS["BULK_MAX_SELECTED_RECORDS"]` above 1,000 is untested. A selected record can require protection for additional related rows, so the selection cap does not define a TaskCoordinator resource limit. A bulk edit stays in one job and one write transaction, holds its write locks until the transaction settles, and rolls back as a unit.

---

## Prerequisites

- [Bulk editing (synchronous)](./bulk_edit_sync.md) completed.
- [Async Manager](./async_manager.md) reviewed so you understand the infrastructure.
- The PowerCRUD `async` extra installed and a django-q2 worker process ready (`python manage.py qcluster`).
- Redis or Django `DatabaseCache` configured as the shared cache for async coordination.

If you need a refresher on cache setup, see the checklist in the [async architecture reference](../reference/async.md#cache-design).

---

## 1. Ensure django-q2 is running

```bash
pip install 'django-powercrud[async]'
python manage.py migrate django_q
python manage.py qcluster   # run this in a separate process
```

Add `django_q` to `INSTALLED_APPS` and keep `qcluster` running alongside your web server. You can sanity-check the setup at any time with `AsyncManager().validate_async_system()` (or call `validate_async_cache` / `validate_async_qcluster` individually).

---

## 2. Configure a shared cache

```python title="settings.py"
CACHES = {
    "default": {...},
    "powercrud_async": {
        "BACKEND": "django.core.cache.backends.db.DatabaseCache",
        "LOCATION": "powercrud_async_cache",
        "KEY_PREFIX": "powercrud",
        "TIMEOUT": None,
    },
}

POWERCRUD_SETTINGS = {
    "ASYNC_ENABLED": True,
    "CACHE_NAME": "powercrud_async",
    "PROGRESS_TTL": 7200,
    "CONFLICT_TTL": 3600,
    "CLEANUP_GRACE_PERIOD": 86400,
}
```

Create the cache table if you use the database backend:

```bash
python manage.py createcachetable powercrud_async_cache
```

See the [async architecture reference](../reference/async.md#cache-design) for deeper background on how PowerCRUD uses the cache.

??? note "Redis backend"

    Prefer a Redis (or other network) backend once you move beyond local demos. For example:

    ```python title="settings.py"
    CACHES = {
        "powercrud_async": {
            "BACKEND": "django_redis.cache.RedisCache",
            "LOCATION": f"redis://:{REDIS_PASSWORD}@redis.example.com:6379/3",
            "OPTIONS": {
                "CLIENT_CLASS": "django_redis.client.DefaultClient",
                "SERIALIZER": "django_redis.serializers.json.JSONSerializer",
            },
            "KEY_PREFIX": "powercrud",
            "TIMEOUT": None,
        },
    }
    ```

---

## 3. Optional: configure dashboard persistence

You can add dashboard tracking later—async queueing works without it. When you are ready, point `ASYNC_MANAGER_DEFAULT` at `ModelTrackingAsyncManager` and follow [Async dashboard add-on](async_dashboard.md) to create the dashboard model. For per-view overrides use `async_manager_class_path` / `async_manager_config`.

---

## 4. Update the view

```python
from powercrud.mixins import PowerCRUDAsyncMixin


class ProjectCRUDView(PowerCRUDAsyncMixin, CRUDView):
    # … existing configuration …

    bulk_async = True                    # turn async on
    bulk_min_async_records = 20          # threshold before queueing
    bulk_async_conflict_checking = True  # enable lock checks
```

- When a user selects >= `bulk_min_async_records`, the job is queued via django-q2.
- Conflict checking prevents overlapping operations on the same objects.
- Async is opt-in: inherit from `PowerCRUDAsyncMixin` (or add `AsyncMixin` yourself) and ensure `ASYNC_ENABLED=True` plus django-q2/Q_CLUSTER are configured.

---

## 5. Optional: route bulk updates through a worker-safe backend

If your project needs async bulk updates to use the same domain write logic as sync bulk updates, configure a bulk update persistence backend.

If you want the plain-English walkthrough for why this backend exists and how it relates to the sync hook, see [Async Bulk Persistence](advanced/persistence_hooks_async_bulk.md).

```python
from powercrud.bulk_persistence import BulkUpdatePersistenceBackend


class ProjectBulkUpdateBackend(BulkUpdatePersistenceBackend):
    """Route bulk updates through app-level orchestration."""

    def persist_bulk_update(
        self,
        *,
        queryset,
        bulk_fields,
        fields_to_update,
        field_data,
        context,
        progress_callback=None,
    ):
        return ProjectBulkUpdateService().apply(
            queryset=queryset,
            fields_to_update=fields_to_update,
            field_data=field_data,
            mode=context.mode,
            task_name=context.task_name,
            progress_callback=progress_callback,
        )
```

Then point the CRUD view at it:

```python
class ProjectCRUDView(PowerCRUDAsyncMixin, CRUDView):
    # … existing configuration …

    bulk_update_persistence_backend_path = "myapp.backends.ProjectBulkUpdateBackend"
    bulk_update_persistence_backend_config = {"revalidate_workflows": True}
```

Notes:

- The backend is an importable class, not a live view instance.
- The backend receives plain execution context (`mode`, `task_name`, `user_id`, `selected_ids`, `model_path`).
- When this backend is configured, the default sync bulk path also uses it, so sync and async bulk update can share one persistence contract.
- Bulk delete still remains separate in the current release.
- If you previously customized async bulk update by patching worker internals, this backend is the supported replacement hook.

See the [Hooks reference](../reference/hooks.md) for the backend contract and the [configuration reference](../reference/config_options.md) for the new settings.

---

## 6. Expose the progress endpoint in project-level `urls.py`

```python
# urls.py
from powercrud.async_manager import AsyncManager

urlpatterns = [
    AsyncManager.get_urlpatterns(),  # registers /powercrud/async/progress/ under powercrud namespace
    # …
]
```

The modal polls this endpoint automatically and stops once it receives HTTP 286.

!!! warning "Project Level Not App Level"

    Add this once in your **project-level** `urlpatterns` so Django registers the `powercrud` namespace. Do not also call `get_url()` separately; the include already exposes `/powercrud/async/progress/`.

---

## 7. Understand the lifecycle

1. **Launch** – The view reserves locks, creates a progress key, and enqueues `powercrud.tasks.bulk_update_task` or `bulk_delete_task`.
2. **Worker** – The task runs inside `qcluster`, updates progress (e.g., `updating: 3/20`), and for bulk update resolves the configured persistence backend before performing the write.
3. **Completion hook** – `powercrud.async_hooks.task_completion_hook` cleans up locks/progress and fires lifecycle events (which the dashboard manager consumes).
4. **Cleanup command** – Run `python manage.py pcrud_cleanup_async` to reconcile retained execution evidence. Missing results or a failed lookup leave work uncertain and protected; use `--force-task TASK_KEY --reason "..."` only after reviewing the possible effects of a worker that may still be running.

You can run the cleanup manually or add `powercrud.schedules.cleanup_async_artifacts` to the qcluster schedule.

---

## 8. Monitoring & troubleshooting

| Symptom | Likely fix |
|---------|------------|
| Modal keeps polling forever | Check qcluster logs; if the worker crashed, run `pcrud_cleanup_async`. |
| “Conflict detected” message | Another async job holds locks on the same records; the dashboard shows the culprit. |
| `ImproperlyConfigured` about cache | Ensure `CACHE_NAME` points to a shared backend (not LocMem/Dummy). |
| Manager class errors | Confirm the manager path is importable and subclasses `AsyncManager`. |
| `'powercrud' is not a registered namespace` | Include `AsyncManager.get_urlpatterns()` (or `powercrud.urls`) once in the project-level `urlpatterns`. |
| `bulk_update_task() got an unexpected keyword argument 'manager_class'` | The worker is running an older PowerCRUD version—upgrade the package in the worker environment and restart `qcluster`. |

Whenever you change async settings, update PowerCRUD, or adjust cache configuration, restart the `qcluster` worker so it reloads the latest code and settings.

---

## 9. Optional async task dashboard

If you configured `ModelTrackingAsyncManager`, you already have basic dashboard persistence—[Async dashboard add-on](async_dashboard.md) dives into customising it. If you rolled your own manager, make sure lifecycle events (`create`, `progress`, `complete`, `fail`, `cleanup`) are handled or at least logged.

Full command/reference details live in [configuration reference](../reference/config_options.md) and [management commands](../reference/mgmt_commands.md).

### Try the sample Books workflow

Use the configured sample app as **sample-manager** with a running worker. Select two or more disposable books, open **Bulk Edit**, and apply a new **Pages** value. Watch the queued acknowledgement and progress. The completion result stays open until you click **Close**. Confirm the refreshed rows and reopen the same result from **Async**.

To see a validation failure, select **Bulk Validation Sample Book** and another book and set **Bestseller** to true. If the validation book is absent, create one with that exact title and **Bestseller** cleared. The job reports the validation reason and zero changes. Check that neither book's value changed and that the failed outcome is saved in **Async**.

The sample queues selections of two or more books. Async-enabled views at their configured threshold report a queueing error if global enablement or required setup is missing. Below the threshold, the view runs synchronously. Setting `ASYNC_ENABLED = False` stops new launches while jobs already accepted can still be observed, finish, and release their reservations. Keep the worker and shared cache available while those jobs finish.

## Key options

| Setting | Default | Typical values | Purpose |
|---------|---------|----------------|---------|
| `bulk_async` | `False` | bool | Enable async queueing for bulk operations. |
| `bulk_min_async_records` | `20` | int | Threshold before a job is queued instead of run synchronously. |
| `bulk_async_conflict_checking` | `True` | bool | Guard against overlapping operations. |
| `bulk_update_persistence_backend_path` | `None` | import path string | Optional: route bulk update persistence through a worker-safe backend. |
| `bulk_update_persistence_backend_config` | `None` | dict | Optional config payload passed to the backend constructor. |
| `POWERCRUD_SETTINGS["ASYNC_ENABLED"]` | `False` | bool | Global master switch for async features. |

### Optional write protection

Built-in async bulk updates and deletes check the task lease before writing and again before commit. If a check detects lost ownership, the open transaction rolls back. There is an interval between the last cache check and the database commit.

For a database-enforced handover, add `task_coordinator.write_guard` to `INSTALLED_APPS` and apply its migrations on each database where protected bulk writes run. The guard and the write use the same transaction. A replacement worker takes over when it acquires the database guard. An open transaction can delay handover until it commits or rolls back. Once the new attempt takes over, an old attempt cannot commit a protected write.

The optional app covers the built-in bulk persistence path and its declared descendants. Custom code can use `powercrud.async_context.check_task_ownership()` as part of enforcing ownership where it writes. The optional migration applies only to projects that install the app.
| `CACHE_NAME` | `'default'` | cache alias | Cache used for locks and progress. |
| `CONFLICT_TTL`, `PROGRESS_TTL` | `3600`, `7200` | seconds | TTLs for lock/progress entries. |
| `CLEANUP_GRACE_PERIOD` | `86400` | seconds | How long to keep tasks in the active set. |
| `MAX_TASK_DURATION` | `3600` | seconds | Consider tasks “stuck” after this time. |
| `CLEANUP_SCHEDULE_INTERVAL` | `300` | seconds | Suggested interval when scheduling cleanup jobs. |
| `ASYNC_MANAGER_DEFAULT` / `async_manager_class_path` | manager path | string | Optional: point at `ModelTrackingAsyncManager` (or a subclass) when you add dashboard persistence. |

_Details for each option live in the [configuration reference](../reference/config_options.md)._ 

---

## Next steps

- **Handle nested workflows** – If child objects do extra work during `save()` while a parent task runs async, call `skip_nested_async()` and `register_descendant_conflicts()` (see [Async Manager](./async_manager.md)) so descendant IDs share the same lock instead of spawning new jobs. The sample project’s `Book.save()` illustrates the pattern.
- Need a refresher on the underlying helpers? Revisit [Async Manager](async_manager.md).
- Ready to surface lifecycle data? Continue with [Async dashboard add-on](async_dashboard.md).

### Request checks and worker input

The web request checks the selection, row permissions, workflow rules, and relation values before queueing. Access is decided at submission. A record that leaves the request user's scope while the job waits can still be processed. If the worker cannot load every selected record when the job starts, it fails before calling persistence.

## Job titles

PowerCRUD describes new bulk jobs with the operation, field labels and selected count, for example “Bulk edit genres and pages on 1,000 books.” Override `get_bulk_task_title(*, operation, selected_count, field_labels)` on the view to supply application wording. The same title is available in the queue acknowledgement and optional [task history](async_dashboard.md).
