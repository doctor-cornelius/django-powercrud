# When things go wrong

Start with the task key, coordinator namespace, and the queue used at launch. Find the matching job in application logs and q2 worker logs. A missing queue message, expired progress entry and missing result are different observations, and none proves that the job did no work.

## The launch was refused

**What it means.** `SubmissionRejected` means preparation was refused. Another job may already hold a requested record, or a configuration or preparation problem may have prevented launch.

**What to check**

- Read the logged exception reason and task key.
- Verify the database alias, model labels and primary keys.
- Check whether another job holds the records or an ordinary write is in progress.

**What to do.** Tell the user the job did not start. Wait for the other work to finish or fix the preparation problem before trying again. Use a new task key if your application supplies one.

With `SubmissionUncertain`, the application could not establish whether the job was delivered. Keep the original key and inspect the queue and worker logs before submitting anything else. A replacement can duplicate work.

## The job never seems to start

**What it means.** The job may be waiting for a worker, or the application may still be submitting it.

**What to check**

- Verify that `qcluster` is running with the launcher's Django settings and queue.
- Compare the elapsed time with `QUEUE_WAIT`, and check for worker import or startup errors.
- For an ORM queue, inspect ready and locked messages on the original database and queue. A locked message may be with a worker. On Redis, the worker may already have removed its message.

**What to do.** Restore the worker or fix the queue settings and run [ordinary recovery](#records-stay-reserved). Preserve the task key and original queue for investigation. If the producer or queue cannot confirm what happened, keep the job record and reservations until someone can account for them.

## The job stopped partway

**What it means.** A timeout or a killed worker tells you that the worker stopped answering. It does not tell you whether a database change committed or whether an external service accepted a request.

**What to check**

- Find the matching attempt in the worker logs and check the last observed status.
- Inspect the application data or external service for the effects you expected.
- Check whether repeating the entire job is safe, including any email, payment or other external effect.

**What to do.** Run ordinary recovery. An eligible job can retry automatically on the q2 ORM queue if the coordinator can establish a rollback or your job explicitly allows safe replay. A confirmed commit does not retry. A killed standalone job can retain its reservations and need an operator to determine the outcome. Inspect or repair the effects you can verify before starting new work.

## Records stay reserved

**What it means.** The job may still be active, or the coordinator may lack enough information to free its records.

**What to check**

- Check the task key, namespace and current attempt against the original queue and worker logs.
- Check whether the publisher can still submit the job or the worker can still write.
- Check whether the protected data changed. Expired display results and missing cache entries do not answer this.

**What to do.** Run the [recovery function from Quick start](./quick-start.md#schedule-recovery) for the affected namespace first. For example, a pass might return:

```python
{
    "active_tasks": 3,
    "cleaned": {"order-17": {"status": "cleaned", "reason": "completion"}},
    "uncertain": {"order-24": "Attempt end still requires matching evidence."},
    "failed": {"order-31": "database connection unavailable"},
    "skipped": {},
}
```

The count is work considered, not work released. Check `cleaned` for changes already made, `uncertain` for retained protection or pending work, `failed` for errors to fix, and `skipped` for jobs left alone. A job can appear as cleaned for a release and still have deferred cleanup.

Then list marked unresolved attempts:

```bash
python manage.py list_unresolved_executions --namespace task_coordinator
```

An expired attempt appears only after recovery marks it unresolved. An empty list does not prove that no records are reserved. Running jobs and some other pending states are outside this listing. An abbreviated example shows what to match against the logs:

```json
[
  {
    "alias": "default",
    "namespace": "task_coordinator",
    "task_key": "order-24",
    "execution": "1971c604b8d042b29b13174b41572d81",
    "attempt": "d7c439ae5bbb4898a455671fd438fda2",
    "resources": [
      {
        "key": "b66e…",
        "execution": "1971c604b8d042b29b13174b41572d81",
        "matches": true
      }
    ]
  }
]
```

Match the execution and attempt with the worker log. Resource keys are hashes, shown shortened here. A matching resource entry identifies protection still held by that job. Keep the record and reservation if you cannot verify what happened, and pass the details to the operator.

## Last resort: force cleanup

Run ordinary recovery first. Check the exact execution and attempt, verify whether its worker can still write, and inspect the affected data and any external effects. The ordinary force call closes the job to further attempts and can leave it uncertain if it cannot release safely.

```python
coordinator.force_cleanup_task(
    "order-24",
    reason="Worker exited; reviewed the order record and worker log",
)
```

If an operator explicitly authorizes release despite unknown effects, record the actor and reason. This form still checks the matching job and attempt and can refuse release.

```python
coordinator.force_cleanup_task(
    "order-24",
    reason="Confirmed worker exit; reconciliation approved under incident 42",
    release_despite_unknown_effects=True,
    actor="operations-user",
)
```

!!! warning "Release can let another job change the same records"

    Releasing reservations cannot undo earlier writes, retract an email or cancel an external request. Review and repair the effects before submitting replacement work. Never schedule this override.
