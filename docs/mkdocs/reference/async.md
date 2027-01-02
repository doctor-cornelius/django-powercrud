# Async Architecture & Reference

PowerCRUD submits background bulk jobs to django-q2 through the Task Coordinator. Start with [Bulk Editing (Async)](../guides/bulk_edit_async.md). The coordinator's [Running jobs](../task-coordinator/running-jobs.md), [Settings](../task-coordinator/settings.md), and [recovery guide](../task-coordinator/when-things-go-wrong.md) cover the shared behavior.

## From form submit to result

PowerCRUD checks the selected records and requested operation before it submits a job. If the view is inside a transaction, the job waits for that transaction to commit before it is submitted to the queue. The worker uses the write database for the update or delete and reports progress. The optional [dashboard](../guides/async_dashboard.md) stores history.

The progress cache provides live messages. Optional q2 result lookup can supplement those messages. The job record and protection for the selected records are kept in the database.

## Access to task progress

Include `powercrud.urls` and reverse `powercrud:async_progress`. The default route uses the base `AsyncManager`. A job's authenticated launch user can read its progress. Staff and superusers need an explicit grant to see someone else's job, and jobs without a launch user need a host access rule.

A custom `grant_async_task_access(request, identity, action)` must grant `view_progress` and `request_stop` separately. Return `True` for the exact action and task the user may access. If your manager overrides the rule, mount that manager's progress view at the route used by your bulk view. Check tenant and object access in the hook. A task key does not authorize the requester.

The default response uses a bounded summary rather than raw worker data. Use `get_async_progress_details(request, identity, observation)` to expose additional approved fields under `outcome.extra`. See [Hooks](./hooks.md#async-hooks-and-extension-points).

## Progress and Stop

The progress endpoint accepts GET and CSRF-protected POST. Polling returns JSON with status, progress and outcome information. The built-in panel handles the response and stops polling on HTTP 286. If it cannot determine a status within its viewing window, it offers a refresh. An unknown status does not imply that a job finished.

**Request stop** sends a CSRF-protected POST for the matching job and worker attempt. The same job can show Completed if the write finished before the request took effect. Use the built-in control rather than sending a GET or assuming a task key alone authorizes Stop.

## Cleanup

Install the [PowerCRUD recovery schedule](./mgmt_commands.md#pcrud_install_recovery_schedule) to check interrupted jobs. Run [manual cleanup](./mgmt_commands.md#pcrud_cleanup_async-cleanup-async-artifacts) when investigating a specific problem. For records that remain protected or a worker that did not finish, follow [When things go wrong](../task-coordinator/when-things-go-wrong.md).

### Grant access using model permissions

```python
from powercrud.async_manager import AsyncManager


class ModelPermissionAsyncManager(AsyncManager):
    def grant_async_task_access(self, request, identity, action):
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
        app_label, model_name = model.lower().split(".", 1)
        return request.user.has_perm(f"{app_label}.{permission}_{model_name}")


# Inside the URLconf mounted with the powercrud namespace:
urlpatterns = [
    ModelPermissionAsyncManager.get_url(name="async_progress"),
]
```

Configure this same class in `ASYNC_MANAGER_DEFAULT["manager_class"]` or on the launching view. Replace the default progress route in the URLconf you mount under the `powercrud` namespace, preserving any other routes you use. Keep `powercrud:async_progress` as the reverse name. The example is appropriate only when model permissions permit access to every relevant record. Add object or tenant checks where access is narrower.

### JSON response and Stop outcomes

A normal poll returns a response like this:

```json
{
  "task_name": "example-job",
  "status": "in_progress",
  "terminal": false,
  "reason": null,
  "progress": "updating: 3/10",
  "message": "Background task in progress.",
  "execution_outcome": null,
  "business_outcome": null,
  "outcome": {},
  "finished_at": null,
  "expires_at": null,
  "poll_interval": 1000,
  "polling_stopped": false
}
```

`outcome` contains approved result details when available. A response can also include `lifecycle_status` and `outcome_unknown`. A permitted Stop target includes the execution and attempt in `stop_target`. The Stop response carries `stop_disposition`; a user with Stop-only access receives a limited response without progress details.

| What users see | What happened |
| --- | --- |
| Cancelled | The request prevented the job from starting. |
| Stopped | The worker acted on the request and the protected changes rolled back. |
| Completed | The write committed before the request took effect. |
| Failed | The operation failed independently of Stop. |

### Health checks

Use `validate_async_system()` for the manager's combined readiness check. Use `validate_async_configuration()` for the configured launch requirements, `validate_async_qcluster()` to probe the worker, and `validate_async_cache()` to check live progress storage separately.

| Symptom | What to check |
| --- | --- |
| `powercrud` namespace is not registered | Include the PowerCRUD URLconf under that namespace and install the async apps so the progress route exists. |
| The form reports a conflict | Another job protects a selected or related record, or a cooperating write is in progress. Inspect the other job and wait for it to finish before submitting again. |
| Cannot import the async manager | Check the dotted class path and install the same application code in the web process and worker. |
| Progress stays unknown | Check the worker log, queue, job key, task access, and configured database. Use recovery for an interrupted job. A missing progress message does not establish its result. |
| The worker still uses old code or settings | Restart `qcluster` after deploying changes and check that both processes use the same settings. |
