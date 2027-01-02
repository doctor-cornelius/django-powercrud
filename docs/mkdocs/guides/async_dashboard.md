# Async dashboard add-on

Use a dashboard when users need to return to a job after closing its progress panel. PowerCRUD's dashboard manager writes job history to an application-owned model.

## Choose the history model

```python
from django.db import models


class AsyncTaskRecord(models.Model):
    class STATUS(models.TextChoices):
        PENDING = "pending", "Pending"
        IN_PROGRESS = "in_progress", "In progress"
        SUCCESS = "success", "Success"
        FAILED = "failed", "Failed"
        STOPPED = "stopped", "Stopped"
        UNKNOWN = "unknown", "Unknown"

    task_name = models.CharField(max_length=64, unique=True)
    display_title = models.TextField(blank=True)
    status = models.CharField(
        max_length=32, choices=STATUS.choices, default=STATUS.PENDING
    )
    message = models.TextField(blank=True)
    progress_payload = models.TextField(blank=True)
    user_label = models.CharField(max_length=255, blank=True)
    affected_objects = models.TextField(blank=True)
    task_kwargs = models.JSONField(blank=True, null=True)
    task_args = models.JSONField(blank=True, null=True)
    result_payload = models.TextField(blank=True)
    cleaned_up = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    completed_at = models.DateTimeField(blank=True, null=True)
    failed_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["status"]),
            models.Index(fields=["-created_at"]),
        ]
```

Apply a migration for the history model. Then select it in your manager and configure the manager for your views:

```python
from powercrud.async_dashboard import ModelTrackingAsyncManager


class AppAsyncManager(ModelTrackingAsyncManager):
    record_model_path = "myapp.AsyncTaskRecord"

    def format_user(self, user):
        return user.get_username() if user else ""

    def format_affected(self, affected_objects):
        return str(affected_objects or "")
```

```python
POWERCRUD_SETTINGS["ASYNC_MANAGER_DEFAULT"] = {
    "manager_class": "myapp.async_manager.AppAsyncManager",
}
```

Use `async_manager_class_path` for a per-view override. Map different field names in `field_map` and map omitted fields to `None`.

## Job titles

Add an optional text field named `display_title` to the record model. Built-in bulk jobs supply a title. For your own launch, pass `display_title="Refresh catalogue totals"`. Map `display_title` in `field_map` if the column has a different name.

## Show history and progress

The sample **Async** list opens the result from the job title and uses the progress endpoint for active jobs. Filter the list to records the requester may see. A job title or a visible history row does not grant permission to poll or request Stop. Configure those grants using the [async access hooks](../reference/async.md#access-to-task-progress).

A history row is useful even after live progress expires. The coordinator's job observation remains the source for the current result. Show a saved result when available and keep technical payloads out of the normal list.

```python
from neapolitan.views import CRUDView
from powercrud.mixins import PowerCRUDMixin

from .models import AsyncTaskRecord


class AsyncTaskRecordView(PowerCRUDMixin, CRUDView):
    model = AsyncTaskRecord
    base_template_path = "myapp/base.html"
    fields = ["display_title", "status", "user_label", "updated_at"]
```

## Observe lifecycle events

The lifecycle hook receives `create`, `progress`, `complete`, `fail`, and `cleanup` events as applicable. Call the parent hook to preserve the dashboard record.

```python
import logging

logger = logging.getLogger(__name__)


class ReportingAsyncManager(AppAsyncManager):
    def async_task_lifecycle(self, event, task_name, **payload):
        super().async_task_lifecycle(event, task_name, **payload)
        if event == "fail":
            logger.warning("Background job %s failed", task_name)
```

## Clean up related dashboard data

Override `cleanup_dashboard_data(task_name)` when your manager stores extra per-job data. Keep the hook fast and safe to run again if interrupted. Call the parent implementation when extending the bundled tracking manager so it can record cleanup. Use [Task Coordinator recovery](../task-coordinator/when-things-go-wrong.md) for jobs whose results or reservations still need checking.
