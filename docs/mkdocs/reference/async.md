# Async Architecture & Reference

This page collects the deeper details behind PowerCRUD’s async infrastructure so you can understand how it works under the hood, reuse it outside PowerCRUD views, or extend it for future backends.

---

!!! info "Sync by default, async opt-in"

    PowerCRUD does **not** enable async automatically. Async behaviour is only active when:

    - You have installed and configured `django-q2` (`django_q` in `INSTALLED_APPS`, `Q_CLUSTER`, shared cache).
    - Async is enabled in `POWERCRUD_SETTINGS["ASYNC_ENABLED"]` by setting it to `True`.
    - Your views or launch sites opt in via `AsyncMixin`, `PowerCRUDAsyncMixin`, or direct use of `AsyncManager`.

## Overview

PowerCRUD’s async support consists of five cooperating pieces:

| Layer | Responsibility | You customise by… |
|-------|----------------|-------------------|
| `AsyncMixin` | Decides when to queue work, runs conflict checks, and forwards metadata (manager path/config) to the worker. | Enabling `bulk_async`, setting thresholds, overriding helper methods. |
| `AsyncManager` | Reserves & releases locks, stores progress, raises lifecycle events, exposes the HTMX polling view, performs cleanup. | Supplying a different manager class/config or overriding lifecycle hooks. |
| Worker functions (`powercrud.tasks`) | Execute the bulk update/delete in the background, calling `update_progress` and returning a result payload. Bulk update workers can resolve a configured persistence backend before applying writes. | Writing your own worker functions or adding custom behavior. |
| `BulkUpdatePersistenceBackend` | Owns the actual async bulk update write contract without depending on a live CRUD view instance. | Supplying `bulk_update_persistence_backend_path` and a backend class that subclasses `BulkUpdatePersistenceBackend`. |
| Dashboard / lifecycle consumers | Persist task status, show progress, notify users. | Using `ModelTrackingAsyncManager`, building your own manager, or wiring lifecycle events elsewhere. |

The guides (Async Manager → Bulk editing (async) → Async dashboard add-on) explain how to configure these layers in your project. This reference dives into the architecture, cache layout, lifecycle flow, and troubleshooting patterns.

## Scope boundaries

PowerCRUD's async layer provides:

- queue launch helpers
- conflict locks
- progress tracking
- lifecycle events
- cleanup of stale locks, progress entries, and dashboard records
- a worker-safe bulk update persistence backend contract

PowerCRUD's async layer does **not** provide, as built-in features:

- a PowerCRUD-level retry framework for failed tasks
- dead-letter queue storage or replay tooling
- outbound webhook delivery infrastructure
- webhook retry, backoff, signing, or authentication policy

If you need those capabilities:

- Use your queue/backend configuration or worker wrapper for retry behaviour.
- Use your own storage or messaging infrastructure for dead-letter handling.
- Use `AsyncManager.async_task_lifecycle(...)` as the place to trigger webhooks or other notifications, while keeping delivery semantics in your application code.

This distinction is intentional: PowerCRUD owns task coordination, progress, and cleanup; downstream projects own higher-level operational policy around retries and external integrations.

---

## Architecture

### Lifecycle

1. **Launch** – The view (via `AsyncMixin`) generates a UUID, optionally reserves locks (`add_conflict_ids`), seeds a progress key, and enqueues a worker via `django_q.tasks.async_task`. The manager class path/config is stored with the task.
2. **Worker execution** – The worker rehydrates the same manager (`AsyncManager.resolve_manager`), resolves any configured bulk update persistence backend, updates progress (`update_progress`), and returns a serialisable result.
3. **Completion hook** – `powercrud.async_hooks.task_completion_hook` resolves the manager again, removes locks/progress, emits lifecycle events (`complete`, `fail`, always followed by `cleanup`), and persists any dashboard data.
4. **Cleanup** – `AsyncManager.cleanup_completed_tasks()` and the `pcrud_cleanup_async` command reconcile active and indexed entries using terminal evidence and release only the task's own resources. A missing q2 result leaves execution uncertain. Cleanup remains available when new launches are disabled; interrupted cleanup is retried from its retained journal.

### Access to task progress

The authenticated user who launched a task can poll its progress. A task key
alone grants no access. Applications can explicitly delegate access using
`AsyncManager.grant_async_task_access(request, identity, action)` on the manager
bound to their progress URL. Grants for `view_progress` and `request_stop` are
separate. Existing tasks without a retained launch user require a delegation.

The progress endpoint returns a safe summary by default. Applications may use
`AsyncManager.get_async_progress_details(request, identity, observation)` to
select a small JSON object for `outcome.extra` after access has been checked.
Only return fields the requester is allowed to see. Polling supports GET and
CSRF-protected POST. A deferred launch gives its owner temporary read-only
access to the submission status.

For model-based delegation, subclass `AsyncManager`, configure the launch
views with `async_manager_class_path` (or set `ASYNC_MANAGER_DEFAULT`), and mount
the subclass's `get_url()` or `as_view()` as the progress route used by those
views. The default progress route uses the base manager. The hook runs for
authenticated non-owners and grants access only when it returns exactly
`True`. Staff, superusers, and ownerless jobs such as scheduled jobs require
an explicit grant. Existing tasks without a retained requester follow the
same rule.

Built-in bulk tasks carry a trusted `subject` with the Django model label and
operation. For example, this policy grants authenticated superusers progress
access and lets other users watch or request a stop based on model permissions.
The progress endpoint checks the stop grant separately when it receives a
CSRF-protected POST with `action=request_stop`.

```python
from powercrud.async_manager import AsyncManager


class ModelPermissionAsyncManager(AsyncManager):
    def grant_async_task_access(self, request, identity, action):
        """Grant access to eligible users for a known bulk task."""
        if request.user.is_superuser and action == "view_progress":
            return True
        subject = identity.execution.locator.get("subject") or {}
        model = subject.get("model")
        operation = subject.get("operation")
        if not model or operation not in {"update", "delete"}:
            return False
        if action == "view_progress":
            permission = "view"
        elif action == "request_stop":
            permission = "delete" if operation == "delete" else "change"
        else:
            return False
        app_label, model_name = model.split(".", 1)
        return request.user.has_perm(f"{app_label}.{permission}_{model_name}")
```

Applications with tenant or object-level restrictions should check those
restrictions before granting access. Custom jobs and older executions may
have no subject.

### Cache design

The coordinator keeps a shared active registry and a record of the resources held by each reservation. It releases resources only while the matching reservation still owns them. One task can register overlapping sets of descendant resources. Progress remains available through the existing progress endpoint.

Set `CACHE_NAME` to a shared Redis or Django `DatabaseCache` alias for async coordination.

Give coordination its own cache. For `DatabaseCache`, set `MAX_ENTRIES` above
the measured peak number of live and retained coordination records. Include task
identities, attempts, resource reservations, handover markers, progress and
retained outcomes in the measurement. Leave room for bursts and check table
usage as concurrency and retention change. Both `MAX_ENTRIES` and
`CULL_FREQUENCY` must be positive. Django defaults to 300 and 3 respectively
when omitted. A positive cull frequency can still evict live records when the
table fills. For Redis, provision enough memory to avoid evicting coordination
records and monitor eviction and write failures.

#### Recovering an unclassifiable ORM broker receipt

When q2 logs that a coordinator delivery requires receipt recovery, record the
queue and database alias, receipt ID, task key, execution ID, and reason for
review. A missing identity, expired envelope, or elapsed broker lock may leave
an entry eligible for repeated redelivery.

1. Pause all q2 consumers of the affected queue. Drain or stop their workers,
    pushers and monitors. Check for prefetched deliveries and still-running
    workers before proceeding. Keep the receipt if in-flight use is uncertain.
2. In the affected cluster's Django environment, look up the single
    `django_q.models.OrmQ` row by queue key and primary key on the broker
    database alias. Inspect its signed package using q2's `SignedPackage.loads`
    and confirm its execution and task identifiers against the incident.
3. Record the operator, time, reason, and evidence that the receipt is safe to
    remove. While consumers remain quiesced, delete only the verified row,
    matching the queue key, primary key and inspected payload. Verify the row
    is gone before resuming the consumers. Check that it no longer redelivers.

Use the existing lifecycle recovery procedures to review unknown application
effects and outstanding write protection. Broker receipt removal only changes
the broker queue.

Drain queued and running jobs before deploying the C5 coordination format to every launcher and worker. Keep their clocks synchronized. Running jobs renew their leases independently of the q2 broker receipt timeout. A repeated delivery can run the callable only when retries were explicitly enabled, the previous attempt has stopped and failed, and the reservation remains valid.

---

## Key settings

| Setting | Default | Purpose |
|---------|---------|---------|
| `ASYNC_ENABLED` | `False` | Global master switch for async features. |
| `CACHE_NAME` | `'default'` | Cache alias used for locks/progress. |
| `CONFLICT_TTL` | `3600` | Positive start window and running lease duration, in seconds. |
| `PROGRESS_TTL` | `7200` | TTL (seconds) for progress entries. |
| `TERMINAL_RESULT_TTL` | `86400` | Logical retention period (seconds) for terminal outcomes, measured from completion. |
| `TERMINAL_RESULT_MAX_BYTES` | `16384` | Maximum serialized size of retained display details (minimum 1024 bytes). |
| `CLEANUP_GRACE_PERIOD` | `86400` | Grace period before scheduled cleanup reclaims tasks. |
| `MAX_TASK_DURATION` | `3600` | Consider tasks “stuck” after this duration (can trigger cleanup). |
| `CLEANUP_SCHEDULE_INTERVAL` | `300` | Suggested interval (seconds) when scheduling cleanup via django-q2. |
| `ASYNC_MANAGER_DEFAULT` | `AsyncManager` | Manager class/config used by views and workers when no per-view override is supplied. |

These live inside `POWERCRUD_SETTINGS`. Override them in your project’s `settings.py`.

Per-view async bulk persistence can also be customized with:

- `bulk_update_persistence_backend_path`
- `bulk_update_persistence_backend_config`

These are view attributes rather than global `POWERCRUD_SETTINGS` entries because they control bulk update behavior for a specific CRUD surface.

---

## Health checks

Use the lightweight validation helpers before launching tasks (or in a readiness probe):

```python
from powercrud.async_manager import AsyncManager

manager = AsyncManager()

manager.validate_async_cache()     # returns bool
manager.validate_async_qcluster()  # returns bool
manager.validate_async_system()    # cache + qcluster
```

- `validate_async_cache()` ensures the configured cache alias exists and supports multi-process access.
- `validate_async_qcluster()` enqueues a quick job and waits briefly to confirm the worker is running.
- `validate_async_system()` runs both checks; you can gate async launch on its result.

---

## Progress & HTMX endpoint

The polling endpoint uses `AsyncManager.as_view()` (exposed via `AsyncManager.get_url()` or the namespaced `get_urlpatterns()`). Responses include `status`, `terminal`, `reason`, and bounded `outcome` details. Missing or uncertain evidence reports `unknown`; it is not interpreted as success. The built-in modal and dashboard views poll once per second and stop after 30 seconds of continuous uncertainty, offering a manual refresh. A terminal observation or exhausted viewing budget returns HTTP 286.

### Requesting a stop

The bulk modal offers **Request stop** for supported built-in updates and
deletes when the current user has permission. The request targets the
execution and attempt from the latest poll. A queued request targets the
execution before first claim. If first claim or a retry wins, the modal
refreshes the target and the user can make a new request.

An accepted request prevents further attempts. The modal reports **Cancelled**
when the request wins before first claim. For running work it keeps polling
while **Stop requested** is visible, including when effects remain uncertain.
It reports **Stopped** after the request causes a confirmed rollback and the
matching reservations have been safely released. If commit wins, the result
is **Completed**. An unrelated rollback error remains **Failed**. The
cooperative rollback applies to writes covered by the managed transaction on
the write database.

```json
{
  "task_name": "...",
  "status": "success",
  "terminal": true,
  "reason": null,
  "progress": "Completed successfully!",
  "outcome": {"business_status": null, "message": null}
}
```

Worker return values retain ordinary Python semantics: `False`, `None`, and dictionaries are successful function returns. A worker that needs to report a business failure or partial result must return `BusinessOutcome` explicitly:

```python
from powercrud.async_outcomes import BusinessOutcome

return BusinessOutcome(
    status="partial",
    processed_count=8,
    total_count=10,
    message="Two records could not be updated.",
    errors=[{"record_id": 42, "message": "Permission denied"}],
)
```

Execution failure and optional reporting/callback failure are recorded separately. PowerCRUD does not retry business operations automatically. The retained terminal snapshot is logically available for `TERMINAL_RESULT_TTL` from completion and is independent of progress expiry and dashboard history.

If you need to integrate the progress API elsewhere, import the view and mount it under your own URL. The modal markup in PowerCRUD’s templates is an example you can copy.

!!! important
    Add `AsyncManager.get_urlpatterns()` once in your **project-level** `urlpatterns` so Django registers the `powercrud` namespace. Only fall back to `get_url()` if you also wire the namespace yourself.

---

## Cleanup utilities

- **Manual command**: `python manage.py pcrud_cleanup_async` (pass `--json` for structured output).
- **Programmatic**: `AsyncManager().cleanup_completed_tasks()` returns a summary dict you can log or inspect.
- **Scheduled cleanup**: register `powercrud.schedules.cleanup_async_artifacts` as a recurring django-q2 schedule using `CLEANUP_SCHEDULE_INTERVAL` as a guideline.

Normal cleanup reconciles retained execution evidence. Missing results or failed lookups can leave execution uncertain and resources protected. For explicit force cleanup and its reporting, see the [management command reference](./mgmt_commands.md#pcrud_cleanup_async-cleanup-async-artifacts).

---

## Reusing async helpers outside PowerCRUD

The [runnable Async Manager example](../guides/async_manager.md#1-run-a-custom-job-in-the-sample-project) shows how to launch a custom worker from ordinary Django code, pass its required argument, reserve records through the launch call, and observe the result by job key.

---

## Dashboard & lifecycle integration

- `ModelTrackingAsyncManager` persists lifecycle events to your dashboard model automatically. Override `format_user`, `format_affected`, `format_payload`, or `async_task_lifecycle` for custom behaviour.
- If your dashboard schema differs, supply `record_model_path` and (optionally) `field_map` so payload keys map cleanly to columns.
- Lifecycle events you can handle: `create`, `progress`, `complete`, `fail`, `cleanup`.
- For a working reference, inspect the sample app (`sample/async_manager.py`, `sample/models.py`, `sample/views.py`, `sample/tests.py`).

See also the [Hooks reference](./hooks.md) for the summary contract of `async_task_lifecycle(...)` and other public override points.

---

## Troubleshooting

| Symptom | Checks / Fixes |
|---------|----------------|
| Status unavailable | Check qcluster and the shared cache. Polling pauses after 30 seconds of unavailable status. Refresh to start another observation window. |
| “Conflict detected” | Another task holds locks on those objects; inspect the dashboard or cleanup if stale. |
| Cache errors | Ensure `CACHE_NAME` points to a shared backend (not LocMem/Dummy). |
| Manager import errors | Verify `async_manager_class_path` or `ASYNC_MANAGER_DEFAULT` is importable and subclasses `AsyncManager`. |
| Long-running tasks accumulate | Schedule cleanup or adjust `MAX_TASK_DURATION` and `CLEANUP_GRACE_PERIOD`. |

When in doubt, rerun the health checks (`validate_async_system`) to make sure both cache and qcluster are healthy.

---

## Further reading

- [Bulk editing (async)](../guides/bulk_edit_async.md) – end-to-end setup in a PowerCRUD view.
- [Async Manager](../guides/async_manager.md) – using the helpers in custom code.
- [Async dashboard add-on](../guides/async_dashboard.md) – persisting lifecycle data.
- [Management commands](../reference/mgmt_commands.md) – cleanup and template utilities.
- [Configuration options](../reference/config_options.md) – full list of async-related settings and defaults.

## Display title

Pass `display_title="Rebuild catalogue"` to the coordinator's `launch()` or PowerCRUD's `launch_async_task()` to supply a title for a custom job. The title is optional create-event metadata. The worker continues to receive its callable arguments separately. The [tracking manager](../guides/async_dashboard.md) can save the title to the application model.
