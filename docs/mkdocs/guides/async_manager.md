# Async Manager

`AsyncManager` is a `TaskCoordinator` with PowerCRUD's settings, access rules and progress view. Use `AsyncManager` for jobs that touch records PowerCRUD also edits so that they share reservations. Use `TaskCoordinator` for unrelated jobs. Reservations in one namespace are invisible to jobs in another namespace.

Start with the [PowerCRUD async setup](./bulk_edit_async.md) or the [Task Coordinator guide](../task-coordinator/running-jobs.md).

## Launch and observe a custom job

```python
# catalogue/jobs.py
from powercrud.async_context import get_current_task
from powercrud.async_manager import AsyncManager

from .models import Book


def read_page_count(book_id, *, task_key, **metadata):
    get_current_task().manager.update_progress(task_key, "Reading page count")
    return Book.objects.get(pk=book_id).pages


def queue_page_count(book, user):
    return AsyncManager().launch_async_task(
        "catalogue.jobs.read_page_count",
        book.pk,
        user=user,
        conflict_ids={Book._meta.label: [book.pk]},
        display_title="Read page count",
        safe_replay=True,
    )
```

Use the returned task key to check `get_task_observation(task_key)`. See [Running jobs](../task-coordinator/running-jobs.md#2-read-the-jobs-status) for the status values and how to wait for published details. Only expose a result to users allowed to see that job.

## Expose progress in a PowerCRUD view

Include `powercrud.urls` in the project's URL configuration and use `reverse("powercrud:async_progress")` to resolve the route. The built-in view uses the launch user to authorize polling. Review the [access rules](../reference/async.md#access-to-task-progress) before granting access to other users or displaying extra results.

## Lifecycle hooks

Configure `ASYNC_MANAGER_DEFAULT` for the app, or `async_manager_class_path` for a view, when you need a custom manager. Use the [hook reference](../reference/hooks.md#async-hooks-and-extension-points) for lifecycle, access and progress detail hooks, and the [dashboard guide](./async_dashboard.md) for optional stored history.

Use the manager from `get_current_task()` inside a worker. See [Deprecations](../reference/deprecations.md#async-settings-and-manager-methods) for the legacy resolver and method replacements.
