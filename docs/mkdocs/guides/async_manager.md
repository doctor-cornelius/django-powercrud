# Async Manager

Use `AsyncManager` only when your project has background work beyond a single synchronous request. PowerCRUD ships this async infrastructure—conflict locks, progress cache, lifecycle hooks, and cleanup—and you can reuse it in ordinary Django code without a PowerCRUD view.

If you only need ordinary bulk edit and delete, stay with [Bulk editing (synchronous)](./bulk_edit_sync.md). If you want queued PowerCRUD bulk updates, read [Bulk editing (async)](./bulk_edit_async.md); return here when you need to understand or reuse the manager itself. For a deeper architectural walkthrough, see the [async architecture reference](../reference/async.md).

---

!!! info "Async is opt-in"

    Core PowerCRUD views are synchronous by default. To use the async stack you must:

    - Install `django-powercrud[async]` and configure django-q2 (`django_q` in `INSTALLED_APPS`, `Q_CLUSTER`, shared cache).
    - Enable async in `POWERCRUD_SETTINGS["ASYNC_ENABLED"]` by setting it to `True`.
    - For bulk views, opt in at the view level and configure the selection threshold. Direct manager calls require the same global enablement.

## Why reuse the manager?

- Consistent conflict management and cleanup across the whole project.
- Shared progress reporting via the same HTMX endpoint (or your own UI).
- Lifecycle hooks feed dashboards, notifications, audit logs, etc.
- One set of conventions whether work originates from PowerCRUD or anywhere else.

---

## 1. Run a custom job in the sample project

Use a disposable sample database with the [async settings and shared cache](bulk_edit_async.md), a running q2 worker, and an existing Books row. Save this worker as `src/sample/async_example.py` and make the file available to both Django and the q2 worker.

```python
from powercrud.async_manager import AsyncManager
from sample.models import Book


def inspect_book(book_id, *, task_key, manager_class, manager_config, **kwargs):
    """Read a book's pages and report the result through its job."""
    manager = AsyncManager.resolve_manager(manager_class, manager_config)
    book = Book.objects.get(pk=book_id)
    manager.update_progress(task_key, f"Read {book.title}")
    return {"book_id": book.pk, "pages": book.pages}


def launch_book_inspection(book, *, user=None):
    """Queue one inspection and reserve the book until the job ends."""
    return AsyncManager().launch_async_task(
        "sample.async_example.inspect_book",
        book.pk,
        conflict_ids={Book._meta.label: {book.pk}},
        user=user,
        affected_objects=[str(book)],
    )
```

From the sample Django shell, use a saved row and retain the returned job key.

```python
from powercrud.async_manager import AsyncManager
from sample.async_example import launch_book_inspection
from sample.models import Book

book = Book.objects.order_by("pk").first()
task_key = launch_book_inspection(book)
manager = AsyncManager()

# Repeat from the same shell until the status is terminal.
print(manager.get_task_observation(task_key, cache_only=False))
print(manager.check_conflict({Book._meta.label: {book.pk}}))
```

On success, the observation has `status="success"` and `details["value"]` contains the book ID and page count. After completion the conflict check returns an empty set and the same book can be queued again. The launch API takes the reservation itself. Launch from committed data or defer submission until the transaction commits.

Workers can return any serialisable payload. Ordinary `False`, `None`, and dictionaries are successful function returns. To report business failure or partial completion, return `BusinessOutcome` from `powercrud.async_outcomes`.

## 2. Call the helper from your own code

An admin action can iterate over its selection and call `launch_book_inspection(book, user=request.user)` once per book. A management command can iterate over its queryset and call `launch_book_inspection(book)`. A view can look up the authorised book, call the same helper with the requesting user, and then redirect to the page that observes the returned job key. Each call creates a separate job and reserves only the book it reads.

## 3. Progress API

Even when the work is not tied to a PowerCRUD view, you can reuse the HTMX polling endpoint:

```python
urlpatterns = [
    AsyncManager.get_urlpatterns(),
]
```

In your custom template, poll the endpoint with the `task_name` returned from `launch_async_task`.

---

## 4. Lifecycle hooks

If you need custom behaviour when tasks are created, progress, complete, or fail:

For the canonical hook summary, see the [Hooks reference](../reference/hooks.md#async-hooks-and-extension-points).

```python
class NotificationsAsyncManager(AsyncManager):
    def async_task_lifecycle(self, event, task_name, **payload):
        if event == "create":
            send_email(payload.get("user"), f"Task {task_name} queued")
        elif event == "fail":
            report_error(task_name, payload.get("result"))
```

Point `async_manager_class_path` (or the default setting) at your subclass so both launch sites and workers resolve the same logic.

### What this does and does not provide

PowerCRUD gives you the event hook where project-specific integrations can run.

- Good fit: update a dashboard row, write an audit log, send an email, or call an external webhook from `async_task_lifecycle(...)`.
- Not built in: webhook signing/auth, delivery retries, exponential backoff, dead-letter storage, or replay tooling.
- Not built in: a PowerCRUD-level retry policy for failed async tasks. Retry behaviour belongs to your queue backend, worker wrapper, or surrounding application code.

If you send outbound webhooks here, treat the handler as your integration point rather than as a built-in notification system. Your project still owns idempotency, retry policy, and any dead-letter handling for failed deliveries.

---

## 5. Cleanup and maintenance

All the same tooling applies:

- `python manage.py pcrud_cleanup_async` reconciles retained task evidence and clears safe stale locks/progress, even when new async launches are disabled. Use `--force-task TASK_KEY --reason "..."` only after reviewing the possible effects of an execution that may still be running.
- `AsyncManager.cleanup_completed_tasks()` returns a summary dict if you want to run it yourself.
- Scheduled cleanup via `powercrud.schedules.cleanup_async_artifacts`.

Remember to call `remove_conflict_ids` / `remove_active_task` only through the manager (typically the completion hook does it automatically).

### Key options

| Option / Method | Default | Purpose |
|-----------------|---------|---------|
| `AsyncManager.launch_async_task` | n/a | Queue arbitrary callables with conflict IDs, metadata, and manager config. |
| `AsyncManager.add_conflict_ids` / `remove_conflict_ids` | n/a | Reserve and release locks manually. |
| `AsyncManager.update_progress` | n/a | Push progress messages from custom workers. |
| `AsyncManager.resolve_manager` | falls back to `AsyncManager` | Rehydrate the correct manager class in workers/hooks. |
| `AsyncManager.cleanup_completed_tasks` | returns summary dict | Programmatic cleanup summary (used by `pcrud_cleanup_async`). |

Refer back to this guide or the API reference when wiring bespoke integrations.

---

## Next steps

Use the manager to power any asynchronous workflow you need. When you are ready to queue bulk operations inside PowerCRUD, continue with [Bulk editing (async)](bulk_edit_async.md). For dashboards and lifecycle persistence, see [Async dashboard add-on](async_dashboard.md). Grab deeper architectural detail in the [async architecture reference](../reference/async.md).
