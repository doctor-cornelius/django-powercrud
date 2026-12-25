# G5.4.1 — Guarded write trace and hard-timeout baseline

Product revision `5fa0ffee`. This report records the baseline before changing recovery or the dashboard.

The reviewer accepted G5.4.1 after checking the results against source in `6afdbe9..10d2077e`. The reviewer confirmed the attempt-end checks in closed-execution receipt disposal and retirement and did not rerun the temporary harness.

## Write boundary

`AsyncManager.launch_async_task` identifies the built-in bulk operation and supplies `supports_rollback_evidence` only when it recognizes the operation and no custom backend path is present. Launch and q2 admission validate the callable and alias. q2 retains the capability and subject in the signed locator. For a subject-bearing bulk operation, q2 attaches the guarded write context and the bulk operation enters it via `bulk_write_transaction`. The helper requires the configured writer alias and rejects a managed write without the database boundary. The subject-free guarded callable path wraps the callable in the gate itself and does not gain built-in rollback coverage by doing so.

| Path | Write and transaction trace |
| --- | --- |
| Scalar update | `OperationMixin._perform_bulk_update` selects the routed writer, enters `bulk_write_transaction`, checks the route and attempt, then saves on that alias. The initial-resource reuse optimization skips redundant relationship preparation while keeping the write inside the gate. |
| FK update | The same transaction protects the old and proposed relationship targets, looks up the new target on the writer alias, and saves on that alias. |
| M2M update | The same transaction checks the through-model route, protects existing links and proposed targets, then applies add, remove or set before the row save. |
| Mixed update | Batch preparation protects both relationship families inside the same attempt transaction. FK assignment, through-table changes and row saves share that transaction. |
| Delete, cascades and through rows | `_perform_bulk_delete` enters the same managed write boundary. `RelationshipGuard.delete` resolves and locks the declared graph, builds the collector on the writer alias, verifies collected rows, fast-delete querysets and field updates, then executes the collector before leaving the gate. |

`guarded_attempt` delegates to `guarded_write`. The outer durable transaction holds the attempt gate from the first ownership check through the final checkpoint and `committed_at` update. Application rows and that marker commit together. q2 attempt-end reporting runs afterward. Within these built-in ORM paths, the trace found no covered writes outside that transaction. External effects of application hooks and callables without the capability remain outside this conclusion.

On the baseline, `recover_expired_attempt` takes the same gate with NOWAIT, bars the attempt and derives effects from the marker. `release_fenced_execution` still requires `ended_at` for automatic rollback release, including after unresolved closure. A recorded Stop by itself supplies no attempt-end evidence. Retirement has a separate `ended_at` check for every claimed attempt, including a committed attempt. G5.4.2 and G5.4.3 need to account for it separately from receipt disposal.

## Supervisor reproduction

The probe launched the real q2 supervisor, ORM broker, worker and monitor with a unique queue and the PostgreSQL Read Committed test database. The harness reported Python 3.15.3 and Django 6.1.2. The PowerField Books route submitted Pages = 321 for two Books initially set to 113. No live dev job or queue was used.

The first attempt reached enqueue while the probe failed to reach its write barrier. Michael confirmed that a manual container restart caused the later test session to exit with code 137. After the containers were back up, the subprocess logs identified why the probe had missed its write barrier. Setting the q2 `name` to the private queue name also changed its signing salt. Keeping the test application's `name` and setting `cluster_name` separately resolved the bad signature. Only the subsequent runs count as timeout evidence.

### Reproduction setup

The temporary test extended `SampleBookBulkLifecycleTests` to reuse the authenticated form POST, test ORM broker and database setup. Run each case serially using a fresh test database:

```bash
./runproj exec 'export PYTEST_ADDOPTS="-s --no-cov -k supervisor_baseline"; G54_CASE=rollback ./runtests --pytest src/sample/tests/test_g54_probe.py'
```

The command selects the temporary harness, removed after the audit. To recreate it, start `call_command("qcluster")` in a separate process group with the actual test database name, explicit Read Committed and the same protected relationships as the parent. Use the application's signing name and the test broker's unique queue for `cluster_name` and `Q_CLUSTER_NAME`. Set `sync=False`, one worker, timeout 15 seconds, ORM redelivery 30 seconds, lease six seconds and unresolved deadline 15 seconds. For a retirement control use a one-second terminal result TTL. Tear down the process group under a bounded wait before destroying the database.

Hold the child for 90 seconds after the first `Book.save()` returns, signaling the parent by writing the worker PID to a file. For `commit`, move the hold to entry to `_finish_database_attempt`. For `live`, stop renewal after the marker and reconcile after lease expiry while the worker holds the transaction. For `uncovered`, launch a guarded `Book.objects.filter(...).update(pages=321)` callable through a test manager that admits only that extra callable. Leave its rollback capability false and hold inside that callable. For `late-stop`, submit an exact-target Stop after the supervisor kill and lease expiry. Use the supervisor's timeout and worker-replacement logs as evidence of the kill. Reconcile after lease expiry and again after the unresolved deadline. Read application rows, execution, attempt, gate, resource count, receipt, dashboard and task observation from the parent.

### Baseline observations

| Case | Result |
| --- | --- |
| Pre-commit kill | q2 reported the 15-second timeout and replaced the worker. The first recovery ran about five seconds after worker replacement, fenced the attempt and recorded `rolled_back`. Both rows stayed at 113. `ended_at` and the commit marker were absent. Recovery returned “Attempt end still requires matching evidence.” After the unresolved deadline, the execution closed with one claim, two locks still held, no retry deadline, dashboard still in progress and a nonterminal Unknown observation. |
| Pre-commit kill with late Stop | The coordinator accepted the matching Stop after lease expiry. Both rows stayed at 113, rollback was fenced, and no worker-end record or retry deadline appeared. Closure still retained both locks and did not produce a stopped outcome. |
| Kill after commit | Both rows were already 321 while the worker was held before attempt-end reporting. Recovery recorded `confirmed_commit`, closed the execution, released both locks and updated the dashboard to Success. The receipt was gone and claim count stayed at one. After result visibility expired, retirement still returned “Attempt end, fence or effects are unproved.” |
| Live worker with expired lease | Recovery returned “The attempt gate could not be acquired.” The gate stayed unbarred, both locks stayed held, and neither Pages change was visible. After q2 killed the worker, recovery acquired the gate and recorded rollback, with both locks still held under the baseline end-record requirement. |
| Guarded callable without rollback coverage | The rows stayed at 113 after the kill, and the gate was fenced. Recovery and subsequent closure retained both locks and the attempt-end requirement. Retirement deferred. This was the expected conservative behavior. |

For the normal Books delivery, q2 removed the original ORM receipt on timeout. The separate `replay` control saved that signed payload before the timeout and enqueued it again through the real ORM broker after closure. q2 processed the copy, but claim count stayed at one, both rows stayed at 113 and no retry window opened. The replay receipt remained in the queue. An initial assertion expecting prompt disposal timed out after 12 seconds. A repeat captured the retained receipt after q2 processing and confirmed that no new attempt claimed the job. Retirement still deferred on “Attempt end, fence or effects are unproved.” The closed-delivery code also checks ordinary release and matching attempt-end evidence before treating a claimed delivery as safe to dispose.

The baseline establishes three checks for the recovery change: automatic release and normal completion after a proven covered rollback, disposal of a matching late receipt once that outcome is settled, and retirement after supported evidence and receipt disposal. Keep the live-writer and uncovered-callable controls as regression cases. The six completed isolated runs characterize the existing behavior, including the expected pre-fix failures. They are not acceptance evidence for the proposed fix.

## Backend verification

Reviewer evidence, separate from these runs, used two psycopg connections on PostgreSQL 16.15. NOWAIT refused acquisition after successful savepoint release while the outer transaction remained open, then succeeded after outer rollback or database session termination. Phase H still needs the pre-commit hard kill and the same two-connection test on SQL Server. Oracle and MySQL/MariaDB remain unverified.
