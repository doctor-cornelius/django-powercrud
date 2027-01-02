# Phase G4 workload results

## Revisions and environment

- F6 cache-backed baseline `bbf98cef1c7d22193a60af6be5fec4cb409c177a`.
- Database-backed comparison `e014cc61a4b09298eb124b27768ecb32a10371f7`.
- Fetch the F6 baseline with `git fetch origin refs/heads/benchmarks/g4-f6-baseline`. The Database rows were measured in the detached `e014cc61` worktree. `3ac9b7fc` is its ancestor, so FK batching is present. This G4.1 reporting commit has identical product code to `e014cc61`. The benchmark harness and the results documentation are the only changes.
- Measured environment was PostgreSQL 16.15 (Debian 16.15-1.pgdg13+2), psycopg 3.3.6, Django 6.1.2, Python 3.15.2, and django-q2 1.11.1.
- PostgreSQL at Read Committed, q2 ORM delivery and Redis for the shared cache. Both revisions use the same bulk POST, fixture sizes and q2 worker and monitor entry points. The benchmark suppresses the sample's artificial model-save delays and verifies the final rows.
- Bulk samples use one warm-up and three measured deliveries. The benchmark instruments the worker's database connection. The q2 worker and monitor entry points run in the harness process for those samples. Separate-process tests are identified explicitly.

## G4.1 — Baseline and comparison

Create a detached worktree for each pinned revision under the project directory mounted in the Django container. Copy `src/tests/bench_g4_bulk.py` into each. Use the harness from `ff318ffa` for the F6 scalar/FK pair and from `96762f19` for the database scalar/FK and both other groups. The latter includes Redis-command instrumentation and asserts that the worker imports the measured checkout.

```bash
./runproj exec 'cd .test-artifacts/g4-baseline && POWERCRUD_G4=cache PYTEST_ADDOPTS="-s -k \"scalar or fk\"" ./runtests --pytest src/tests/bench_g4_bulk.py'
./runproj exec 'cd .test-artifacts/g4-candidate && POWERCRUD_G4=database PYTEST_ADDOPTS="-s -k \"scalar or fk\"" ./runtests --pytest src/tests/bench_g4_bulk.py'
./runproj exec 'cd .test-artifacts/g4-candidate && POWERCRUD_G4=database PYTEST_ADDOPTS="-s --no-cov -k \"m2m or mixed or delete\"" ./runtests --pytest src/tests/bench_g4_bulk.py'
./runproj exec 'cd .test-artifacts/g4-baseline && POWERCRUD_G4=cache PYTEST_ADDOPTS="-s --no-cov -k \"m2m or mixed or delete\"" ./runtests --pytest src/tests/bench_g4_bulk.py'
```

The measured no-coverage selections set `--no-cov` in each temporary `pytest.ini`. The equivalent commands above set it through `PYTEST_ADDOPTS`. To rerun one case, pass its node ID, for example `src/tests/bench_g4_bulk.py::test_g4_bulk_cost[scalar-990]`, in place of the file and omit `-k`. The runner emits `G4_BULK` JSON with all three samples.

The benchmark drives the sample Books bulk-edit POST. Scalar changes pages from 100 to 250. FK moves all books from an old author to a target author. M2M replaces genre links, with links present on half the initial books. Mixed applies the FK and M2M edits together. Delete removes the books and their existing through rows. Scalar, FK and M2M run at 10, 200 and 990 books. Mixed and delete run at 200 and 990. Each repetition creates fresh Books and verifies the resulting rows.

The candidate-only retirement, contention, and connection measurements use this command:

```bash
./runproj exec 'TASK_COORDINATOR_TEST_POSTGRES=1 POWERCRUD_G4=database PYTEST_ADDOPTS=-s ./runtests --pytest --suite coordinator packages/django-task-coordinator/tests/coordinator_tests/bench_g4_retirement.py'
```

### Bulk measurements

Elapsed columns are medians in seconds. The three worker samples show the measured spread. SQL counts are launch, dequeue, worker, and monitor in that order. Redis is the worker command count. The dash marks an unmeasured value or a delete case with no save.

| Operation | Rows | Revision | Launch | First save | Worker | Monitor | SQL by phase | Redis | Max bound parameters | Worker samples |
| --- | ---: | --- | ---: | ---: | ---: | ---: | --- | ---: | ---: | --- |
| scalar | 10 | F6 | 0.065 | 0.035 | 0.468 | 0.041 | 12/2/258/11 | — | 15 | 0.438, 0.468, 0.468 |
| scalar | 10 | Database | 0.069 | 0.134 | 0.957 | 0.060 | 39/2/1083/43 | 126 | 15 | 0.826, 0.957, 1.021 |
| scalar | 200 | F6 | 0.436 | 0.079 | 11.715 | 0.123 | 12/2/5008/11 | — | 200 | 13.060, 11.715, 9.584 |
| scalar | 200 | Database | 0.083 | 1.279 | 17.965 | 0.055 | 39/2/19418/43 | 2406 | 203 | 17.965, 18.615, 17.677 |
| scalar | 990 | F6 | 1.759 | 0.225 | 66.339 | 0.410 | 12/2/24758/11 | — | 990 | 64.320, 66.339, 68.793 |
| scalar | 990 | Database | 0.150 | 11.418 | 162.802 | 0.067 | 39/2/95653/43 | 11886 | 993 | 158.447, 162.802, 166.359 |
| fk | 10 | F6 | 0.068 | 0.036 | 0.448 | 0.039 | 12/2/268/11 | — | 15 | 0.467, 0.448, 0.404 |
| fk | 10 | Database | 0.064 | 0.100 | 0.856 | 0.050 | 39/2/1034/43 | 126 | 15 | 0.856, 0.810, 0.904 |
| fk | 200 | F6 | 0.405 | 0.076 | 9.740 | 0.120 | 12/2/5208/11 | — | 200 | 9.204, 9.740, 9.808 |
| fk | 200 | Database | 0.089 | 0.141 | 17.979 | 0.059 | 39/2/17849/43 | 2406 | 205 | 18.486, 17.538, 17.979 |
| fk | 990 | F6 | 1.768 | 0.239 | 69.214 | 0.414 | 12/2/25748/11 | — | 990 | 68.266, 69.214, 70.610 |
| fk | 990 | Database | 0.153 | 0.397 | 142.839 | 0.066 | 39/2/87780/43 | 11886 | 995 | 143.861, 142.839, 142.112 |
| m2m | 10 | F6 | 0.067 | 0.037 | 0.273 | 0.040 | 12/2/173/11 | 895 | 15 | 0.299, 0.273, 0.267 |
| m2m | 10 | Database | 0.064 | 0.087 | 0.500 | 0.045 | 39/2/715/43 | 66 | 15 | 0.540, 0.486, 0.500 |
| m2m | 200 | F6 | 0.408 | 0.071 | 5.780 | 0.108 | 12/2/3308/11 | 16095 | 200 | 5.780, 5.656, 5.782 |
| m2m | 200 | Database | 0.078 | 0.120 | 9.771 | 0.050 | 39/2/11640/43 | 1206 | 203 | 9.750, 9.771, 9.866 |
| m2m | 990 | F6 | 1.846 | 0.242 | 37.165 | 0.422 | 12/2/16343/11 | 79295 | 990 | 37.166, 37.165, 34.643 |
| m2m | 990 | Database | 0.147 | 0.259 | 89.839 | 0.071 | 39/2/57072/43 | 5946 | 993 | 85.794, 89.839, 91.166 |
| mixed | 200 | F6 | 0.416 | 0.080 | 5.855 | 0.116 | 12/2/3508/11 | 16095 | 200 | 5.784, 5.855, 5.877 |
| mixed | 200 | Database | 0.094 | 5.694 | 22.063 | 0.063 | 39/2/20018/43 | 1206 | 205 | 16.465, 22.063, 22.891 |
| mixed | 990 | F6 | 1.793 | 0.221 | 37.650 | 0.409 | 12/2/17333/11 | 79295 | 990 | 37.650, 36.446, 39.982 |
| mixed | 990 | Database | 0.155 | 50.520 | 139.451 | 0.068 | 39/2/98623/43 | 5946 | 995 | 154.587, 139.451, 137.884 |
| delete | 200 | F6 | 0.403 | — | 2.347 | 0.116 | 12/2/1408/11 | 7692 | 200 | 2.457, 2.347, 2.273 |
| delete | 200 | Database | 0.080 | — | 0.244 | 0.052 | 39/2/205/43 | 9 | 304 | 0.244, 0.264, 0.243 |
| delete | 990 | F6 | 1.854 | — | 14.504 | 0.423 | 12/2/6938/11 | 37712 | 990 | 14.044, 14.504, 14.760 |
| delete | 990 | Database | 0.151 | — | 0.534 | 0.060 | 39/2/213/43 | 9 | 1489 | 0.534, 0.586, 0.525 |

All 26 bulk cases finished and passed, including all F6 M2M, mixed, and delete pairs. The scalar and FK comparisons use the runner's standard coverage settings on both revisions. A matched no-coverage scalar or FK figure is **not recorded**. Coverage overhead may inflate those ratios of 2.5× and 2.1× at 990 rows. The no-coverage M2M and mixed runs still show regressions of 2.4× (37.2 to 89.8 seconds) and 3.7× (37.7 to 139.5 seconds). Coverage therefore cannot explain the regressions across the workload. Mixed has the worst ratio and was faster in absolute worker time than the scalar run at 990 rows. Compare elapsed times within each workload.

### Retirement, contention, and worker connections

All 15 cases passed in 36.49 seconds. Each retirement pass discovered ten closed candidates, with ten initial resources each. Future cases had zero due candidates. The other passes had ten due candidates. Blocked cases included two matching ORM receipts, one ready and one locked, in addition to the listed unrelated ORM rows. Mixed passes included two Redis executions whose queued messages stayed available for late delivery. Values are medians of three measured passes following one warm-up. Lock time is summed across candidate execution locks within a pass.

| Scenario | Unrelated ORM rows | Retired | SQL statements | ORM payloads inspected | Pass (ms) | Execution lock total (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| future | 0 | 0 | 22 | 0 | 28.40 | 8.30 |
| future | 100 | 0 | 22 | 0 | 23.18 | 7.34 |
| future | 1000 | 0 | 22 | 0 | 26.47 | 8.20 |
| due | 0 | 10 | 92 | 0 | 74.48 | 55.22 |
| due | 100 | 10 | 92 | 1000 | 104.85 | 81.85 |
| due | 1000 | 10 | 92 | 10000 | 196.21 | 174.85 |
| blocked | 0 | 8 | 88 | 19 | 77.31 | 58.19 |
| blocked | 100 | 8 | 88 | 819 | 93.61 | 70.31 |
| blocked | 1000 | 8 | 88 | 8019 | 183.58 | 161.42 |
| mixed | 0 | 10 | 90 | 0 | 77.75 | 57.39 |
| mixed | 100 | 10 | 90 | 800 | 87.63 | 67.70 |
| mixed | 1000 | 10 | 90 | 8000 | 176.70 | 154.93 |

With an ordinary transaction holding 200 resources, overlapping submission was refused in 25.20, 22.92 and 22.04 ms. Disjoint submission reserved all 200 target resources in 45.84, 42.22 and 44.95 ms. These are end-to-end submission times, with no independent row-lock wait duration recorded.

Two child workers each processed two jobs and exited via q2 recycle. The persistent-session case reused one worker session. After a controlled disconnect between jobs, the second job used a new session. Each child opened a separate heartbeat session per job, reached a sampled peak of two concurrent sessions and retained zero after exit. The monitor and recovery settled both jobs in each cycle. Connection counts for the bulk matrix, launcher, monitor, and recovery processes are **not recorded**.

## Assessment for external review

This document reports G4.1. G4.2 changes and verification are pending a separate decision.

1. **Repeated ownership checkpoint reads.** Address the worker cost. The 990-row scalar worker ran 95,653 SQL statements, 70,895 more than F6. The traces count statements by delivery phase. The checkpoint share of worker statements is **not recorded**. On the normal successful database-backed per-row path, `check_write_checkpoint` calls `check_task_ownership`, which calls `lease.check`. That invokes `DatabaseLeaseReservations.owns`, which calls `check_attempt`. The outer checkpoint then calls `check_attempt` again. The first read checks ownership and treats Stop separately. The second can raise it. Inspect a combined admission and Stop check that preserves local lease availability, Stop propagation, exact ownership and the final commit gate. Changes to frequency or snapshot boundaries, including a proposal to combine those reads into one snapshot, require Michael's design approval. A change can affect Stop and renewal visibility, stale-writer fencing, and rollback classification. [Write checkpoint](../../../../packages/django-task-coordinator/src/task_coordinator/write_protection.py#L20) · [Context](../../../../packages/django-task-coordinator/src/task_coordinator/context.py#L105) · [Lease](../../../../packages/django-task-coordinator/src/task_coordinator/lease.py#L65) · [Database ownership](../../../../packages/django-task-coordinator/src/task_coordinator/database_execution.py#L386)
2. **Scalar preparation repeats source protection.** Address after profiling. The database candidate reached first save at 11.418 seconds in the 990-row scalar case, versus 0.225 on F6. The share attributable to source re-locking is **not recorded**. Code inspection shows that scalar preparation locks each source after the batch lock. Consider reusing that lock for scalar-only edits while preserving the per-instance alias check, Stop and renewal checkpoints, and the guarded transaction. Missing source protection could permit unsafe handover. Moving the checks or their snapshots could change interruption and full rollback and requires Michael's design approval.
3. **Mixed FK/M2M preparation.** Address after the checkpoint work. Both revisions ran without coverage. At 990 rows first save rose from 0.221 to 50.520 seconds and worker time from 37.650 to 139.451 seconds. Worker SQL rose from 17,333 to 98,623 statements. The mixed path protects relationships per record. The FK-only batching pattern from `3ac9b7fc` is a starting point for FK discovery and locked rereads. It does not directly cover existing through links and proposed M2M targets. A combined implementation would protect the union in deterministic order and verify both relationship snapshots inside the same transaction. Changing preparation boundaries can delay Stop or renewal checks, miss rows required for handover, or change rollback timing. Seek Michael's approval for changed checkpoint frequency or snapshot boundaries. [Bulk preparation branches](../../../../src/powercrud/mixins/bulk_mixin/operation_mixin.py#L489)
4. **Launch, monitoring and cascade delete.** Accept the tested costs. The 990-row scalar launch median fell from 1.759 to 0.150 seconds and monitor time fell from 0.410 to 0.067 seconds. At 990 rows the cascade delete worker fell from 14.504 to 0.534 seconds and from 6,938 to 213 SQL statements. Preserve the existing commit, receipt and release boundaries.
5. **Remaining Redis traffic.** Accept it for G4 unless a later profile identifies display traffic as a distinct bottleneck. At 990 rows, M2M and mixed edits each fell from 79,295 worker Redis commands to 5,946. Redis command count and SQL statement count describe different work. Keep receipt verification and coordination checks independent of any future display optimization.
6. **Retirement scan and connection lifetime.** Accept the measured cost for this workload. Ten due ORM executions against 1,000 unrelated rows inspected 10,000 payloads in a 196.21 ms pass. Future executions took 22 statements per ten. If larger workloads make this material, consider screening future rows before acquiring locks, while keeping the authoritative deadline and signed receipt checks under lock. Screening must preserve late-delivery classification and cannot be used to infer receipt absence. Recycle and reconnect showed zero retained worker sessions, so no connection-lifetime change is proposed.

### Initial G4.1 recommendation

The revised order below supersedes this pre-attribution recommendation.

1. **Profile the duplicate checkpoint first.** Attribute SQL to the lease ownership check, the explicit Stop check, and resource verification at the same checkpoint. Separate row-loop calls from the final commit check. If the duplicate reads are a material cost, evaluate one check per existing checkpoint that preserves lease availability, exact ownership and Stop propagation. Keep the final commit gate. Compare Stop, renewal, expiry and replacement outcomes before and after. A different snapshot boundary needs Michael's design approval.
2. **Profile scalar source re-locking next.** Split time to first save into initial batch locking and per-instance preparation. If the latter is spending material time re-locking the same source rows, evaluate reusing the batch lock for scalar-only edits. Keep the per-instance write-alias check and existing Stop and lease checkpoints. The proof should include a mismatched instance alias, Stop during preparation, and full rollback on a later write failure.
3. **Keep mixed relationship batching separate.** Profile this path after the narrower changes so the remaining preparation cost is visible. If batching is warranted, protect the union of old and proposed FK targets and existing and proposed M2M targets, then verify both relationship snapshots under lock. Exercise overlapping writers in both orders, Stop during preparation, and full rollback. Any change to checkpoint frequency or snapshot boundaries needs Michael's design approval.

At the measured workload, keep launch, monitoring, cascade delete, and retirement out of the initial tuning scope. The G4.1 measurements do not establish savings from any of these proposals.

## Reviewer follow-up — 200-row call-site attribution

Product revision `913de3b9` with the test-only instrumentation in this follow-up commit. The harness verified PostgreSQL at Read Committed. One warm-up and one measured delivery per case passed in one invocation. The previous G4.1 environment entry records the server and driver versions. A fresh version probe for this short run is **not recorded**. SQL wrapper calls are counted on the worker connection. The stack classifier gives progress priority over its nested checks and reports savepoints separately by origin. Timings under stack instrumentation are diagnostic and exclude any claim of performance improvement.

```bash
./runproj exec 'POWERCRUD_G4=database POWERCRUD_G4_ATTRIBUTE=1 PYTEST_ADDOPTS=-s ./runtests --pytest "src/tests/bench_g4_bulk.py::test_g4_bulk_cost[scalar-200]" "src/tests/bench_g4_bulk.py::test_g4_bulk_cost[fk-200]"'
```

| Exclusive worker SQL tag | Scalar count | Scalar per row | FK count | FK per row |
| --- | ---: | ---: | ---: | ---: |
| Write checkpoint | 1,212 | 6.06 | 1,230 | 6.15 |
| Progress update | 12,832 | 64.16 | 12,832 | 64.16 |
| Scalar source re-lock | 1,400 | 7.00 | 0 | 0 |
| Save | 1,106 | 5.53 | 1,106 | 5.53 |
| Full clean and validation | 600 | 3.00 | 600 | 3.00 |
| Savepoints | 2,212 | 11.06 | 1,816 | 9.08 |
| Other | 56 | 0.28 | 265 | 1.33 |
| **Total** | **19,418** | **97.09** | **17,849** | **89.25** |

The 990-row F6 comparison adds about 71.6 statements per scalar row and 62.7 per FK row. At 200 rows the matched totals add 72.05 and 63.21 respectively. A matched F6 call-site trace is **not recorded**, so the net increase cannot be assigned exactly by category. The candidate trace accounts for the previously unexplained scale. There were 802 progress updates per case, or 4.01 per row including task-level reports. The sample Book save reports once per linked genre or five times when there are none, in addition to the bulk row callback. Each progress update called the lease check twice. Of the progress SQL, 4,812 statements were these checks (24.06 per row), 5,614 were other identity or observation reads (28.07), and 2,406 were dashboard reads and writes (12.03). Another 1,600 savepoint statements (8.00 per row) came from progress. The non-lease portion alone accounts for 48.10 statements per row in the candidate, and total progress-related SQL was 72.16 per row. The 200 FK target lookups were tagged Other.

Write checkpoints match the reviewer's estimate of about six statements per row. Removing one three-statement `check_attempt` from the per-row write checkpoint would save roughly 4–5% of the added SQL at 990 rows. Scalar re-locking contributed seven tagged statements and two savepoint statements per row, including three statements within `check_attempt`. Those three already belong to the re-lock tag. Progress checkpoint counts are likewise already inside the progress tag. Do not add nested counts again. The other savepoints were 200 within save and 12 within Other for scalar, and 200 within save and 16 within Other for FK.

### Revised priorities and approval gates

1. **Assess shared progress and checkpoint costs first.** Progress and its savepoints account for 14,432 statements in each measured worker (74.3% scalar and 80.9% FK). They dominate the candidate trace. Retain exact checks as the working default. A test-only profile of the display cache and the lifecycle hook can distinguish work that can be consolidated. Any change to progress checks, including a local-only lease check, needs Michael's approval. Removing the duplicate write check has a smaller, bounded SQL opportunity and can be agreed with the reviewer only if each site still has an exact Read Committed check and the final gate stays unchanged. Changed snapshot boundaries or checkpoint frequency need Michael's approval.
2. **Assess scalar batch-lock reuse second.** All scalar protection runs before the first save. The first-save increase is about 11.2 seconds of a 162.8-second worker at 990 rows (about 7%) and 1.2 seconds of an 18.0-second worker at 200 rows. First-save time includes the first save, and the wall-time share of re-locking alone is **not recorded**. The reviewer may agree to reuse only the source PKs in the set already locked by `bulk_write_transaction` before iterating the queryset. Keep per-instance alias checks and fall back to per-row locking outside that set. Preserve Stop, renewal, handover and rollback boundaries.
3. **Keep mixed FK/M2M batching third and in scope.** The measured cost and protection requirements are in the assessment above. No proposed change should split the job.
4. **Accept retirement at the tested depth.** Receipt-scan work grows with due candidates times queue depth. For ten due ORM candidates, aggregate execution-lock time rose from 55 ms at zero unrelated rows to 175 ms at 1,000. The current acceptance covers the tested queue depth only.

### Local-only progress lease assessment

The cache payload carries the execution ID, and the observer can reject a payload for a different execution. That protects polling from a stale payload for another execution. Local `available`, `lost`, and `cutoff` describe the last lease confirmation. They cannot detect loss of current admission or ownership between confirmations. The progress path also emits a lifecycle event that can write dashboard state, so the cache payload's ID alone cannot protect every effect. The current ownership wrapper already treats Stop as a write-checkpoint concern. Any change must preserve that Stop behavior, verify that stale or fenced workers cannot replace current display state or emit stale dashboard events, and preserve write-path checks and rollback boundaries. Recommend keeping durable validation until the cache and dashboard effects can be assessed separately. Michael must approve any behavior change.

## Parameter review by source inspection

The G4.1 trace retained each phase's maximum parameter count. The SQL texts for the 993-parameter scalar maximum and the 1,489-parameter delete maximum are **not recorded**. The corresponding 200-row maxima were 203 and 304. The counts fit `N + 3` for scalar and `N + floor(N/2) + 4` for delete with one through row on half the books. Those are fixture observations, not identification of the statements or general formulas. The corresponding FK maxima, 205 and 995, fit `N + 5`.

| Statement family | Batching in the reviewed path | Largest input under a hypothetical 2,100-bind budget |
| --- | --- | --- |
| PowerCRUD selected-row filters, resource existence and NOWAIT locks, retirement initial-resource check, release lock set | The code passes the complete `pk__in` set to an ORM query. The candidate path does not request statement chunks. | 2,100 IDs for an otherwise unbound statement, reduced by any other bound predicates. For release and retirement planning, count resource keys rather than the visible selection. |
| Reservation and descendant ownership updates, and exact initial-ownership count | Complete key set plus two values for execution and generation. The count predicate uses both values. | 2,098 keys for the two-value shapes, assuming one bind per key and value. |
| FK and M2M relationship preparation | `relationships.py` batches sources and/or deduplicated targets at 500. Per-batch calls retain the same transaction. Other queries can still receive the entire initial or discovered resource set. | Up to 500 IDs in these explicit slices. Their slice size does not bound other queries or relationship fan-out. |
| Protected delete graph and Django collector | Coordinator discovery and verification can issue full root or verified related-ID filters. Django's collector batches some relation discovery by backend operations. Its `delete_batch()` chunks ordinary PK deletes and `bulk_create()` uses the backend's batch-size hook. Those paths do not split all coordinator queries or every fast-delete queryset. | Depends on graph and query shape. For the fixture-shaped `N + floor(N/2) + 4` envelope the arithmetic cut-off is 1,397 selected rows. The scalar/FK fixture formulas give 2,097 and 2,095. None is a supported maximum. |

The budget is a review assumption, not a backend limit established by this run. The wrapper counts parameters passed by the ORM, before binding. Driver-generated statement splitting is **not recorded**. PostgreSQL runtime evidence does not establish how another backend compiles or binds these queries.

## Reviewer follow-up — one progress update per bulk row

The unmodified 200-row specimen emits 802 progress updates. The 100 Books with a genre emit one child message each and the 100 without a genre emit five each, so `Book.save()` accounts for 600. The bulk row callback accounts for 200, and the starting and completed messages account for two. This benchmark suppresses only the 600 child messages at the test harness boundary. The original save method and descendant registration still run. Both revisions assert 200 published row messages and both lifecycle messages. [Sample Book save](../../../../src/sample/models.py#L167) · [Bulk update callback](../../../../src/powercrud/tasks.py#L224)

Product revisions were F6 `bbf98cef1c7d22193a60af6be5fec4cb409c177a` and database-backed `7647b7a5` (same product code as `e014cc61`). Only the harness from this reporting commit was added to the F6 worktree. Both runs asserted PostgreSQL at Read Committed. A new server/driver version probe is **not recorded**. Each case had one warm-up and one measured delivery, with coverage and SQL stack attribution enabled. Both selections passed.

```bash
git worktree add --detach .test-artifacts/g4-row-progress-f6 bbf98cef
cp src/tests/bench_g4_bulk.py .test-artifacts/g4-row-progress-f6/src/tests/bench_g4_bulk.py
./runproj exec 'export POWERCRUD_G4_ATTRIBUTE=1 POWERCRUD_G4_ROW_PROGRESS_ONLY=1 PYTEST_ADDOPTS=-s; (cd .test-artifacts/g4-row-progress-f6 && POWERCRUD_G4=cache ./runtests --pytest "src/tests/bench_g4_bulk.py::test_g4_bulk_cost[scalar-200]" "src/tests/bench_g4_bulk.py::test_g4_bulk_cost[fk-200]") && POWERCRUD_G4=database ./runtests --pytest "src/tests/bench_g4_bulk.py::test_g4_bulk_cost[scalar-200]" "src/tests/bench_g4_bulk.py::test_g4_bulk_cost[fk-200]"'
```

| 200-row case | F6 worker seconds | Database worker seconds | Database / F6 | F6 SQL per row | Database SQL per row |
| --- | ---: | ---: | ---: | ---: | ---: |
| Scalar, unmodified sample | 11.715 | 17.965 | 1.53× | 25.04 | 97.09 |
| Scalar, row progress only | 5.881 | 13.294 | 2.26× | 10.04 | 43.09 |
| FK, unmodified sample | 9.740 | 17.979 | 1.85× | 26.04 | 89.25 |
| FK, row progress only | 6.071 | 10.894 | 1.79× | 11.04 | 35.25 |

Unmodified elapsed values are the matched G4.1 medians with phase counters. Variant elapsed values are single samples with additional stack attribution on both revisions. Compare elapsed ratios within a fixture and treat the results as provisional. The unmodified database call-site run, which also used stack attribution, observed 34.162 seconds scalar and 33.466 seconds FK. A matching elapsed F6 call-site run for that unmodified fixture is **not recorded**. The row-only comparison shows lower statement counts and a persistent regression, with no uniform improvement in the ratio.

| Row-only worker SQL per row | F6 scalar | F6 FK | Database scalar | Database FK |
| --- | ---: | ---: | ---: | ---: |
| Write checkpoint | 0 | 0 | 6.06 | 6.15 |
| Progress, excluding savepoints | 3.03 | 3.03 | 16.16 | 16.16 |
| Scalar source re-lock, excluding savepoints | 0 | 0 | 7.00 | 0 |
| Save | 2.00 | 2.00 | 5.53 | 5.53 |
| Full clean and validation | 3.00 | 3.00 | 3.00 | 3.00 |
| Savepoints | 2.00 | 2.00 | 5.06 | 3.08 |
| Other | 0.01 | 1.01 | 0.28 | 1.33 |
| **Total** | **10.04** | **11.04** | **43.09** | **35.25** |

Removing the child reports saved 10,800 worker statements per database case and 3,000 per F6 case. In the row-only fixture, the 202 remaining database progress calls accounted for 3,632 worker statements, including savepoints. The corresponding F6 progress calls accounted for 1,006 statements, showing that F6 also performed dashboard SQL in this sample. The measured marginal database cost of an in-transaction child report was 18 statements (six lease, seven identity and observation, three dashboard and two savepoints), versus five on F6. The variant peaked at 203 scalar and 205 FK bound parameters on the database path. The SQL behind the 990-row maxima of 993 and 1,489 is **not recorded** by this 200-row run.

### Proposed progress behavior for assessment

Keep the public `TaskCoordinator.update_progress()` API immediate. A standalone caller can still report on every record. Consider a rate limit in PowerCRUD's built-in bulk row callback only, retaining the latest intermediate value inline in the same attempt. Publish the first update, the latest value at a bounded cadence, and the final value synchronously through the existing checked path. Clear buffered values on failure, Stop, or expiry and let the existing terminal outcome path publish the authoritative status. Leave sample nested reporting and arbitrary coordinator callers as they are. A one-second bound is a candidate for discussion because the bundled modal polls every second and reads a snapshot. It does not receive a stream of every intermediate update. The built-in dashboard hook stores the latest value. A custom lifecycle hook may observe every event, so audit or explicitly scope any callback change before adoption. [Polling trigger](../../../../src/powercrud/templates/powercrud/async_progress_handler.html#L45) · [Progress response](../../../../src/powercrud/async_progress.py#L168) · [Dashboard progress](../../../../packages/django-task-coordinator/src/task_coordinator/tracking.py#L267)

The database observer calls `get_progress` with the retained execution ID. If the cached tuple carries a different execution ID, `get_progress` returns `None`. That check protects polling, but the lifecycle hook can also write dashboard state. Every emitted update, including a final flush, must keep the existing exact checks. Never publish a queued value from a process after its attempt has ended. Keep Stop, renewal, write checkpoints, the final commit gate, and handover unchanged. With fewer display calls, work must continue to depend on the independent lease heartbeat and write-path Stop checkpoints. Verify stale-worker suppression, dashboard state, Stop during writing, and rollback before adopting a cadence. Michael must approve the visible behavior and any change to progress checks. [Observer](../../../../packages/django-task-coordinator/src/task_coordinator/manager.py#L1109) · [Payload ID comparison](../../../../packages/django-task-coordinator/src/task_coordinator/manager.py#L1829)

Use the row-only case as the estimate baseline. For example, publishing 20 rather than 200 intermediate updates would avoid about 3,240 database worker statements at the measured 18 per in-transaction report, while retaining the two task-level updates. This is an estimate of SQL volume. Actual report count and elapsed savings under a timed policy are **not recorded**.

### Checkpoint-specific proposal for reviewer agreement

Preserve `DatabaseLeaseReservations.owns()`, including its `StopRequested`-to-true behavior. Put the single Stop-aware exact read on the write-checkpoint path and retain the local lease availability and cutoff checks. A confirmed Stop must propagate as Stop rather than being treated as transient renewal trouble. Keep the same checkpoint sites and the final commit gate. If this cannot be done without moving the effective check or changing snapshot boundaries, take that decision back to Michael. The pre-change path uses six SQL statements at a normal write checkpoint. The source-based expectation is three after removal. A test-only post-change count is **not recorded**.

## Coordinator size decision

All options keep one job and one guarded business transaction. Once acquired, locks remain until transaction end. More rows or relationship fan-out can increase lock hold time and rollback work. Renewal still needs a working independent connection. Stop waits for a checkpoint and rollback, and handover waits for durable writer settlement or fencing.

| Option | User-visible behavior and trade-off |
| --- | --- |
| Caller owns the limit | Keep the coordinator API unchanged. Document that callers must bound the initial and discovered workload. An oversized call can still hit backend or operational limits during an otherwise atomic job. |
| Coordinator resource ceiling | Add a configurable maximum and clearly refuse a known oversized submission. Cap the total execution-owned set across initial and dynamic resources. If a new descendant would exceed it, stop and roll back the guarded operation. This introduces a public refusal and needs defined accounting, defaults, and compatibility. It bounds resources but cannot guarantee a wall-clock Stop or handover time. |
| Internal statement chunks | Split large SQL statements inside the one existing transaction, retaining lock ordering, exact-owner checks, and all-or-nothing rollback. Callers see the same result and job identity. Statement chunking does not shorten the lifetime of the transaction or accumulated locks. Changes to snapshot boundaries or Stop-check placement need a separate decision. |
| Combine approaches | Internal chunking plus a caller policy addresses parameter budgets while leaving workload policy with the host. Adding a coordinator ceiling on top gives predictable refusal but adds the public behavior and dynamic accounting above. |

Recommend internal chunking with documented caller responsibility first. Keep the 1,000 selected-record ceiling in PowerCRUD, because one selected record can expand to several protected resources and those counts describe different limits. A coordinator-level maximum or new refusal needs Michael's approval. Keep any change in one job and one rollback boundary.

## Limits

- PostgreSQL supplies the runtime comparisons. SQLite, MySQL/MariaDB, Oracle, and SQL Server have no G4.1 numbers. The observed parameter counts describe the fixture sizes and do not establish any backend's maximum safe batch size.
- The bulk traces count launcher, worker, and monitor SQL on the test alias. They do not count heartbeat-thread SQL or independently time the final commit check. The initial F6 scalar and FK samples predate Redis instrumentation.
- The bulk replay is a controlled real ORM queue, worker, and monitor run without a separate cluster process. An idle or production-load cluster may have different dispatch, lock, and connection costs.
- The G3 evidence establishes Stop, renewal, retry, rollback, and both handover orderings. G4.1 has no isolated timings for those transitions under overlapping active bulk jobs or in-flight connection loss. The new contention benchmark measures submission against a held ordinary resource and the connection probe exercises disconnect between jobs. See the Phase G evidence for the earlier lost-commit-reply and fencing correctness runs.
- Database lock wait duration and general worker-pool connection counts are **not recorded**. The measured lock-hold totals and sampled connection counts apply only to the dedicated probes above. The bulk fixture uses shared relationship targets. Distinct-target scaling, production queue traffic, and batches beyond 990 rows are unmeasured.

## G4.2 — Uninstrumented row-only baseline

Both cases passed on F6 `bbf98cef` and on unchanged database-backed product revision `c4ebd5f9`. PostgreSQL was at Read Committed. The harness suppressed the 600 sample child messages and asserted 200 bulk row messages and two task-level messages. Each case had one warm-up and three measured deliveries. Coverage and call-site attribution were disabled. The SQL counter remains enabled.

| Case | F6 worker samples (s) | F6 median (s) | Database worker samples (s) | Database median (s) | Database / F6 | SQL/row F6 → Database |
| --- | --- | ---: | --- | ---: | ---: | --- |
| Scalar, 200 | 3.101, 2.980, 3.037 | 3.037 | 6.648, 6.929, 6.834 | 6.834 | 2.25× | 10.04 → 43.09 |
| FK, 200 | 3.054, 3.228, 3.087 | 3.087 | 5.602, 5.711, 5.558 | 5.602 | 1.81× | 11.04 → 35.25 |

The exact runner command from the Django container was:

```bash
unset POWERCRUD_G4_ATTRIBUTE
export POWERCRUD_G4_ROW_PROGRESS_ONLY=1 PYTEST_ADDOPTS="-s --no-cov"
(cd .test-artifacts/g42-f6 && POWERCRUD_G4=cache ./runtests --pytest "src/tests/bench_g4_bulk.py::test_g4_bulk_cost[scalar-200]" "src/tests/bench_g4_bulk.py::test_g4_bulk_cost[fk-200]")
POWERCRUD_G4=database ./runtests --pytest "src/tests/bench_g4_bulk.py::test_g4_bulk_cost[scalar-200]" "src/tests/bench_g4_bulk.py::test_g4_bulk_cost[fk-200]"
```

Use the preceding row-only attribution as the before-tags. These ratios are the evidence for Michael's target decision. They do not set a new target by themselves.

### (a) Built-in bulk edit row progress cadence

At each invocation the built-in edit callback publishes the first row immediately, then publishes an intermediate row only after one second on the monotonic clock. Starting and terminal reports use the existing synchronous path. The deterministic callback test checks that completion follows even within the same second as a row report.

| Case | Before median (s) | After worker samples (s) | After median (s) | After / F6 | Before → after worker SQL/row | Row updates after |
| --- | ---: | --- | ---: | ---: | --- | --- |
| Scalar, 200 | 6.834 | 3.794, 4.376, 4.184 | 4.184 | 1.38× | 43.09 → 25.36 median (25.36, 25.45, 25.36) | 3, 4, 3 |
| FK, 200 | 5.602 | 2.714, 2.740, 2.682 | 2.714 | 0.88× | 35.245 → 17.515 | 3, 3, 3 |

| Diagnostic worker SQL tag | Scalar before → after | FK before → after |
| --- | ---: | ---: |
| Write checkpoint | 1,212 → 1,212 | 1,230 → 1,230 |
| Progress update, excluding savepoints | 3,232 → 80 | 3,232 → 80 |
| Scalar source re-lock, excluding savepoints | 1,400 → 1,400 | 0 → 0 |
| Save | 1,106 → 1,106 | 1,106 → 1,106 |
| Full clean and validation | 600 → 600 | 600 → 600 |
| Savepoints | 1,012 → 618 | 616 → 222 |
| Other | 56 → 56 | 265 → 265 |

Each diagnostic delivery published three row reports plus the start and terminal reports. Verification at Read Committed used the same baseline benchmark command on the database checkout (2 passed), then repeated those selectors separately with `POWERCRUD_G4_ATTRIBUTE=1` added (2 passed). Lifecycle and rollback commands, each through `./runproj exec`:

```bash
TASK_COORDINATOR_TEST_POSTGRES=1 ./runtests --pytest --suite coordinator packages/django-task-coordinator/tests/coordinator_tests/test_database_execution.py packages/django-task-coordinator/tests/coordinator_tests/test_launch_delivery.py
./runtests --pytest src/tests/test_database_relationship_guards.py src/tests/test_c5_bulk_reservations.py src/tests/test_powercrud_tasks_and_utils.py
./runtests --pytest src/tests/test_async_polling.py
```

The first selection passed 53 tests and covered Stop, renewal, retry, handover ordering, stale-worker fencing and late delivery. The second passed 74 tests and covered ordinary writer exclusion, routed writes, Stop during preparation and writes, and rollback. The third passed 19 tests, including rejection of progress for a replaced execution. Lock-wait timings were not run.

The last intermediate `updating: N/N` report may be skipped within the same second. The terminal report still publishes through the checked path. The delete callback is unpaced. Protected deletion reports once for the batch.

### (b) One exact read at the later checkpoint

The reviewer approved retaining the later Stop observation and failing closed on database errors. A database error escapes after the local lease wait. Confirmed Stop raises the database Stop exception, while definitive ownership loss marks the lease lost and retains the reservation failure classification. The legacy path and final commit gate are unchanged.

The injected early-read probe retried after simulated renewal confirmation in 0.092 ms. The single late read raised the error within 0.936 ms including rollback and left no mutation. These are harness observations. The late-Stop probe committed Stop on another connection during the local wait and observed three statements in the single check. The before diagnostic trace showed about six per checkpoint. Intermediate SQL per row and elapsed medians were not run under the final-pass-only instruction.

The coordinator lifecycle and delivery selection from (a) passed 55 tests. The relationship-guard and bulk-reservation selection passed 58 tests. A worker log exposed a lock-timeout fixture that rejected q2 metadata before reaching SQL. The fixture now asserts a real database lock timeout. Its focused rerun passed using `./runproj exec 'TASK_COORDINATOR_TEST_POSTGRES=1 ./runtests --pytest --suite coordinator packages/django-task-coordinator/tests/coordinator_tests/test_database_execution.py::DatabaseExecutionTests::test_guarded_lock_timeout_keeps_connection_and_allows_retry'`.

### (c) Scalar source lock reuse

Scalar preparation reuses a source lock only for PKs in the exact set passed to the initial guarded write. The per-instance alias check and exact preparation checkpoint still run. A newly visible PK uses the existing per-row protection path. The four focused cases cover a new PK entering the queryset after selection, alias mismatch, Stop during preparation, and full rollback after a later save failure.

Through `./runproj exec`, `./runtests --pytest src/tests/test_database_relationship_guards.py src/tests/test_c5_bulk_reservations.py` passed all 62 tests at Read Committed. The same PostgreSQL coordinator lifecycle and delivery selection as (b) passed all 55 tests, covering Stop, renewal, retry, both handover orders, stale fencing, and rollback. Intermediate worker SQL per row and elapsed medians were not run. The exact preparation read remains, so the earlier nine-statement re-lock tag is an upper bound on savings, not a measured reduction.

### (d) Resource statement chunking

Resource-key existence reads, locks, inserts and ownership updates use deterministic statement chunks in the existing transaction. Reservation, descendant assignment and release budget two fixed ownership binds. Release validates the full locked set before any update. The final gate still performs its original single exact ownership count. The earlier 993 and 1,489 SQL statement texts were not recorded.

The initial four-bind test found that both null ownership values in a release update are bound. With that budget corrected, the test verified ordered multi-statement locks, bound updates, rollback on failure in a later chunk, and refusal to release when an owner in the final chunk mismatched. The same PostgreSQL coordinator and PowerCRUD lifecycle commands as (c) passed 56 and 62 tests respectively. Intermediate worker SQL per row and elapsed medians were not run.

### Mixed FK/M2M design for review

The measured G4.1 mixed case took 50.520 seconds to first save at 990 rows and 3.70× the F6 worker time. The current mixed branch uses per-record protection. A combined pass can reuse the discovery and target collection of the two existing batch helpers. It also needs an explicit decision about when to recheck evidence relative to target acquisition. [Existing batch helpers](../../../../packages/django-task-coordinator/src/task_coordinator/relationships.py#L96)

1. Keep the current source-resource acquisition and validate each source and through-table write route. Preflight supported declarations, model ownership, and through-field PK targets. Retain the per-record path for shapes the existing fast paths do not cover, deciding before acquiring new relationship targets.
2. For the same source PK set, collect FK values and the proposed FK targets, plus existing through-table targets and proposed M2M targets. Keep per-source FK snapshots. Deduplicate the union by target model and normalized PK, then use the existing `_protect_target_batches` order by model label and resource key. Hold the acquired locks inside the same write transaction.
3. Reread the FK source fields under their business-row locks and reject missing or changed FK values. Keep current M2M behavior without an added post-lock through-link reread. An added reread would reject additional concurrent cases and requires Michael's separate approval.
4. A combined pass can move the FK reread behind M2M target locking. The current per-record path rereads a source FK before locking its M2M targets. It can also reduce implicit descendant checkpoints if one union batch replaces per-record acquisitions. Bring both proposed ordering and checkpoint-frequency changes to Michael before a product patch. Keep the attempt gate, heartbeat, writer alias, and outer transaction. Stop and lost ownership must still prevent mutation or commit, and errors must roll back both field and through-row updates.

Proving cases are shared and disjoint targets, old and new FK targets, existing and proposed through targets, and duplicate keys reached from both paths. Also exercise both concurrent-writer orders, independent reparenting before the FK reread, conflicting targets in a later chunk, Stop in each preparation stage and after the first write, live renewal, stale-attempt fencing, and full rollback of scalar, FK and M2M changes after a later failure. No mixed batching code was added.

### Final 990-row measurement pass

Measured product commits are F6 `bbf98cef` and database-backed `d2da50d4`. Run in detached, container-visible worktrees with the harness from `d2da50d4` copied into F6. Each timed selection verifies committed application rows and uses one warm-up and three measured deliveries. Mixed and delete are included because the common checkpoint or resource-statement changes reach them. The original-sample variant was not run because it would repeat the full 990-row matrix. Call-site tracing and coverage were disabled. The phase SQL counter remained enabled.

```bash
./runproj exec 'unset POWERCRUD_G4_ATTRIBUTE; export POWERCRUD_G4_ROW_PROGRESS_ONLY=1 PYTEST_ADDOPTS="-s --no-cov -k 990"; (cd .test-artifacts/g42-final-f6 && POWERCRUD_G4=cache ./runtests --pytest src/tests/bench_g4_bulk.py) && (cd .test-artifacts/g42-final-db && POWERCRUD_G4=database ./runtests --pytest src/tests/bench_g4_bulk.py)'
```

The harness recorded PostgreSQL 16.15 (Debian 16.15-1.pgdg13+2), psycopg 3.3.6, django-q2 1.11.1 and Read Committed. Both checkouts used q2 ORM delivery and Redis cache. Each delivery created 990 fresh Books with the workload-specific fixture described under G4.1.

Elapsed columns are medians in seconds. SQL counts are launch, dequeue, worker and monitor in that order. Redis is the median worker command count. Max bound parameters is the largest observed statement across measured deliveries and phases. The three worker samples are in delivery order. Worker SQL per row divides the median worker count by 990. The dash for delete represents a workload without a save.

| Operation | Rows | Revision | Launch | First save | Worker | Monitor | SQL by phase | Redis | Max bound parameters | Worker samples | Worker SQL/row | Worker / F6 |
| --- | ---: | --- | ---: | ---: | ---: | ---: | --- | ---: | ---: | --- | ---: | ---: |
| scalar | 990 | F6 | 1.734 | 0.215 | 17.533 | 0.403 | 12 / 2 / 9908 / 11 | 41675 | 990 | 17.377, 17.533, 18.074 | 10.01 | 1.00× |
| fk | 990 | F6 | 1.754 | 0.206 | 18.263 | 0.415 | 12 / 2 / 10898 / 11 | 41675 | 990 | 18.199, 18.362, 18.263 | 11.01 | 1.00× |
| m2m | 990 | F6 | 1.713 | 0.214 | 20.578 | 0.430 | 12 / 2 / 11393 / 11 | 45635 | 990 | 20.359, 20.745, 20.578 | 11.51 | 1.00× |
| mixed | 990 | F6 | 1.729 | 0.205 | 20.994 | 0.392 | 12 / 2 / 12383 / 11 | 45635 | 990 | 21.398, 20.902, 20.994 | 12.51 | 1.00× |
| delete | 990 | F6 | 1.730 | — | 13.669 | 0.395 | 12 / 2 / 6938 / 11 | 37712 | 990 | 13.780, 13.669, 13.283 | 7.01 | 1.00× |
| scalar | 990 | Database | 0.161 | 7.413 | 23.634 | 0.061 | 48 / 2 / 15753 / 43 | 54 | 992 | 23.634, 23.452, 23.771 | 15.91 | 1.35× |
| fk | 990 | Database | 0.164 | 0.236 | 16.877 | 0.070 | 48 / 2 / 13823 / 43 | 57 | 992 | 16.864, 16.877, 17.010 | 13.96 | 0.92× |
| m2m | 990 | Database | 0.146 | 0.208 | 22.696 | 0.058 | 48 / 2 / 18869 / 43 | 75 | 992 | 22.480, 22.997, 22.696 | 19.06 | 1.10× |
| mixed | 990 | Database | 0.146 | 42.572 | 64.830 | 0.059 | 48 / 2 / 60411 / 43 | 72 | 992 | 65.528, 64.621, 64.830 | 61.02 | 3.09× |
| delete | 990 | Database | 0.152 | — | 0.546 | 0.061 | 48 / 2 / 217 / 43 | 9 | 1485 | 0.523, 0.546, 0.566 | 0.22 | 0.04× |

Both selections passed all five cases, with eight deselected each. The F6 selection took 411.68 seconds and the database selection took 524.19 seconds, including fixture setup and warm-ups. The worker medians for scalar (1.35×), FK (0.92×) and M2M (1.10×) are within the provisional 1.5× target and 2× ceiling. Mixed edits (3.09×) exceed their 2× ceiling and took 42.572 seconds to first save. Scalar took 7.413 seconds to first save despite meeting its total worker target. Delete had no provisional target.

The largest observed SQL statements still exceeded 500 bound parameters. The internal budget applies to selected resource operations. The later [bind diagnostic](#reviewer-acceptance-and-bind-diagnostics) attributed the maxima in the follow-up revision. Independent lock waits, connection counts and overlapping active jobs were not measured. These timings cover PostgreSQL at Read Committed only. Other backends are unmeasured.

### Unchunked ownership-count probe

Product revision `a79130f5`. PostgreSQL 16.15 at Read Committed, psycopg 3.3.6 and Django 6.1.2. Each size uses one committed execution, one claimed attempt and exactly the listed number of initial Resource rows. Each timing series has one untimed call and seven samples. The isolated call reuses the prepared Execution object. No broker delivery, application rows, coverage or SQL tracing.

```bash
./runproj exec 'TASK_COORDINATOR_TEST_POSTGRES=1 PYTEST_ADDOPTS="-s --no-cov" ./runtests --pytest --suite coordinator packages/django-task-coordinator/tests/coordinator_tests/bench_g42_ownership_count.py'
```

| Keys | Full check median and range (ms) | Isolated count median and range (ms) |
| ---: | --- | --- |
| 200 | 2.554 (2.435–2.832) | 1.172 (1.087–1.439) |
| 990 | 6.305 (5.710–48.616) | 4.182 (3.792–4.739) |
| 2,000 | 9.777 (9.217–10.103) | 8.517 (7.762–8.937) |

The saved probe passed in 1.29 seconds. The pilot passed in 1.41 seconds, with full/count medians of 3.538/1.661, 7.776/5.215 and 10.335/7.669 ms respectively. The count is a plausible contributor to scalar preparation time. Its share of the 7.413-second first save remains unmeasured. Statement attribution for the delete maximum and other statements above 500 binds is not recorded. A diagnostic delivery was skipped.

The ownership count is outside the existing chunk budget. It binds the initial keys plus execution and generation. Under a 2,100-bind limit it exceeds the limit at 2,099 initial keys. The selected-row cap and the initial-resource count are separate quantities. Phase H manual SQL Server evidence should include jobs at the default 1,000 selected rows and an explicitly raised cap of 2,500, recording actual initial resource counts, the largest statement and any parameter-limit failures.

### Chunked ownership-count probe

The existing resource statement budget now applies to the exact initial-resource count, with two fixed binds reserved for execution and generation. The final gate still counts initial resources. Descendants are checked when acquired.

The same saved probe passed in 1.39 seconds on PostgreSQL 16.15 at Read Committed with psycopg 3.3.6.

| Keys | Full check median and range (ms) | Isolated count median and range (ms) |
| ---: | --- | --- |
| 200 | 2.690 (2.405–3.021) | 1.247 (1.214–1.419) |
| 990 | 7.031 (6.353–8.388) | 4.929 (4.771–5.093) |
| 2,000 | 13.563 (12.262–13.863) | 13.375 (12.913–14.840) |

At 990 keys the full-check median rose from 6.305 to 7.031 ms in these samples, about 12%. At 2,000 keys it rose from 9.777 to 13.563 ms. Workload-wide statement maxima and attribution above 500 binds are not recorded for this probe.

The forced four-bind cases used exactly four parameters per count. Separate connections could not release ownership between count chunks at guarded entry or final admission, and an audited release during renewal timed out waiting for the execution row. A last-chunk mismatch failed the exact count. The clean serial lifecycle and delivery selection passed 58 tests in 76.51 seconds.

```bash
./runproj exec 'TASK_COORDINATOR_TEST_POSTGRES=1 ./runtests --pytest --suite coordinator packages/django-task-coordinator/tests/coordinator_tests/test_database_execution.py packages/django-task-coordinator/tests/coordinator_tests/test_launch_delivery.py'
```

The 990-row scalar comparison against `d2da50d4` recorded a worker median of 22.871 s and 18.46 SQL statements per row after chunking, versus 23.634 s and 15.91 before. The observed workload maximum changed from 992 to 991 binds. The later [bind diagnostic](#reviewer-acceptance-and-bind-diagnostics) attributed the 991-bind maximum to the launch preflight.

### Scalar preparation batch checkpoints

The reuse branch checks the exact attempt at the start of each group of 500 eligible scalar rows. Every reused row retains its instance route check. Rows outside the original PK set keep their existing protection path. Stop can be observed at the next preparation checkpoint or the first write checkpoint.

| 990-row scalar revision | First save (s) | Worker median (s) | Worker samples (s) | Worker SQL/row |
| --- | ---: | ---: | --- | ---: |
| Chunking only, `1c1d6cf1` | 7.317 | 22.871 | 23.558, 22.871, 22.368 | 18.46 |
| Scalar Option A | 0.192 | 16.571 | 16.175, 16.571, 16.810 | 14.49 |

Both runs used one warm-up and three row-progress-only deliveries on PostgreSQL 16.15 at Read Committed, psycopg 3.3.6 and django-q2 1.11.1. Coverage and tracing were disabled and the SQL counter remained on.

```bash
./runproj exec 'unset POWERCRUD_G4_ATTRIBUTE; POWERCRUD_G4=database POWERCRUD_G4_ROW_PROGRESS_ONLY=1 PYTEST_ADDOPTS="-s --no-cov" ./runtests --pytest "src/tests/bench_g4_bulk.py::test_g4_bulk_cost[scalar-990]"'
```

The Option A invocation additionally selected `src/tests/bench_g4_bulk.py::test_g4_bulk_cost[mixed-200]` as the baseline for mixed batching.

The PostgreSQL coordinator lifecycle and delivery command above passed 58 tests in 78.54 seconds. `./runproj exec './runtests --pytest src/tests/test_database_relationship_guards.py src/tests/test_c5_bulk_reservations.py'` passed 64 tests, including Stop at the next preparation batch or first write, late selection, alias mismatch and rollback. The two benchmark cases took 103.21 seconds.

### Mixed relationship batching

Protected mixed edits collect old and proposed FK targets and existing and proposed M2M targets, then lock the deduplicated union in the existing target order. FK snapshots are reread under source locks after target acquisition. Through links retain the existing M2M behavior without a post-lock reread. Unsupported shapes use per-record protection. All work remains in the existing transaction.

| 200-row mixed revision | First save (s) | Worker median (s) | Worker samples (s) | Worker SQL/row |
| --- | ---: | ---: | --- | ---: |
| Option A, `e3414a80` | 5.174 | 7.952 | 8.527, 7.952, 7.878 | 61.33 |
| Mixed batching | 0.127 | 3.294 | 3.294, 3.299, 2.942 | 20.61 |

The comparison uses the same environment and delivery settings as the scalar run, with `src/tests/bench_g4_bulk.py::test_g4_bulk_cost[mixed-200]` as the selector.

The coordinator lifecycle and delivery selection passed 58 tests in 86.82 seconds. The consumer selection passed 76 tests in 56.87 seconds. After adding the later target-chunk conflict case and strengthening the through-row rollback assertion, the focused follow-up passed six tests in 4.60 seconds using `./runproj exec './runtests --pytest src/tests/test_database_relationship_guards.py -k "mixed_batch or rollback"'`. The mixed benchmark passed in 16.11 seconds.

### Option C recommendation

Michael deferred Option C. Based on the isolated ownership-count probe, the reviewer estimates about five seconds of potential savings in the 15.8-second scalar worker, roughly 30%. This is an unmeasured extrapolation. Every workload met its target or ceiling, and C would reduce what an intermediate checkpoint verifies before the code has established full lock coverage.

The bulk boundary currently locks the worker selection, which can differ from the durable initial reservation. Generic guarded attempts and custom blocks still have no guaranteed initial lock coverage. If C is revisited, require the writer boundary to prove the full initial set was locked for the same transaction, alias, attempt and generation after successful acquisition. A successful nested lock savepoint retains locks in its enclosing transaction, while a rollback of an enclosing savepoint can release them. Acquisitions inside rollback-capable scopes cannot create reusable proof. Preserve full checks for all uncovered callers and the renewal and final paths. No reduced checkpoint was introduced.

### Final 990-row follow-up

Measured product revision `f5501cf6`. The database-only rerun used the same row-progress-only harness as the previous matrix and reuses its F6 `bbf98cef` medians. Each workload used one warm-up and three measured deliveries. Coverage and call-site tracing were off, and the SQL counter was on.

```bash
./runproj exec 'unset POWERCRUD_G4_ATTRIBUTE; export POWERCRUD_G4=database POWERCRUD_G4_ROW_PROGRESS_ONLY=1 PYTEST_ADDOPTS="-s --no-cov -k 990"; ./runtests --pytest src/tests/bench_g4_bulk.py'
```

Elapsed columns are medians in seconds. SQL is launch, dequeue, worker and monitor. Redis is the median worker command count. Maximum binds cover all measured phases. See the preceding final measurement table for the F6 rows and the previous database measurements.

| Operation | Rows | Revision | Launch | First save | Worker | Monitor | SQL by phase | Redis | Max bound parameters | Worker samples | Worker SQL/row | Worker / F6 |
| --- | ---: | --- | ---: | ---: | ---: | ---: | --- | ---: | ---: | --- | ---: | ---: |
| scalar | 990 | Database | 0.149 | 0.188 | 15.825 | 0.063 | 48 / 2 / 14321 / 43 | 54 | 991 | 15.617, 15.825, 15.909 | 14.47 | 0.90× |
| fk | 990 | Database | 0.153 | 0.243 | 16.797 | 0.061 | 48 / 2 / 15361 / 43 | 57 | 991 | 16.730, 16.797, 17.150 | 15.52 | 0.92× |
| m2m | 990 | Database | 0.151 | 0.212 | 21.650 | 0.058 | 48 / 2 / 20892 / 43 | 72 | 991 | 21.650, 21.517, 21.976 | 21.10 | 1.05× |
| mixed | 990 | Database | 0.150 | 0.299 | 22.425 | 0.059 | 48 / 2 / 21920 / 43 | 72 | 991 | 22.344, 22.564, 22.425 | 22.14 | 1.07× |
| delete | 990 | Database | 0.157 | — | 0.496 | 0.061 | 48 / 2 / 239 / 43 | 9 | 1485 | 0.495, 0.509, 0.496 | 0.24 | 0.04× |

The single database selection passed all five cases, with eight deselected, in 318.22 seconds. The harness recorded PostgreSQL 16.15 (Debian 16.15-1.pgdg13+2), Read Committed, psycopg 3.3.6 and django-q2 1.11.1, matching the prior F6 comparison. Scalar, FK and M2M met the provisional 1.5× target and 2× ceiling. Mixed met its 2× ceiling. Delete had no provisional target. Treat the FK ratio as parity at this sample size.

Mixed first save fell from 42.572 seconds in the previous 990-row database pass to 0.299 seconds. The later [bind diagnostic](#reviewer-acceptance-and-bind-diagnostics) identified the 1,485-bind through-table delete, the 991-bind launch preflight and the other selection-sized queries. The timing evidence applies to this environment only. Other backends, independent lock waits, connection counts and the original sample variant were unmeasured in this pass.

### Reviewer acceptance and bind diagnostics

The reviewer accepted `1c1d6cf1`, `e3414a80`, `f5501cf6` and `911c2ea5` without blockers. Michael accepted the unmeasured G4 items and deferred Option C. Independent lock waits and overlapping-job timings move to the Phase H manual SQL Server evidence. Tests cover NOWAIT refusal and clean ResourceContention under contention. Other runtime backends and the original sample variant were unmeasured and accepted.

At `911c2ea5` the reviewer reported 250 coordinator tests passed, two skipped and one Redis-dependent retirement test failed in their sandbox without Redis. Their PowerCRUD selection passed 110 tests with two Redis-unavailable skips. The reviewer used PostgreSQL 16 at Read Committed, Django 6.1.4 and psycopg 3.3.9, and did not rerun the benchmarks.

A temporary execute wrapper on product revision `f5501cf6` captured SQL text and parameter counts for statements over 500 binds. The diagnostic used the final follow-up command with one delivery per case and no warm-up. All five deliveries passed their committed-row assertions in 92.79 seconds. This is statement-shape evidence. The wrapper was removed after capture.

- **1,485 binds, delete worker.** `DELETE FROM "sample_book_genres" WHERE ("sample_book_genres"."book_id" IN (990 placeholders) AND "sample_book_genres"."id" IN (495 placeholders))`. This is the through-table delete, with 990 selected book IDs and 495 collected link IDs.
- **991 binds, launch of each workload.** `SELECT %s AS "a" FROM "task_coordinator_resource" WHERE ("task_coordinator_resource"."execution_id" IS NOT NULL AND "task_coordinator_resource"."key" IN (990 placeholders)) LIMIT 1`. This is PowerCRUD's direct resource preflight in `async_mixin.py`, using 990 resource keys and one projection bind.
- **990 binds, other launch and worker queries.** The launch resource-key lookup in `TaskCoordinator.check_conflict`, PowerCRUD's selected-book count, PK and row reads, and the delete collector's through-link reads use their own full selection predicates. The coordinator's internal resource statement chunking leaves these queries and the through-table delete outside its budget.

The 990-key full-check median rose from 6.305 ms to 7.031 ms. Against the previous 990-row database matrix, the final FK and M2M rows show 1.55 and 2.04 additional worker statements per selected row, respectively. The ownership count takes an extra statement at 990 keys, and that count is used at multiple checkpoints. The workload-wide SQL differences are observed totals rather than a per-call attribution.

G5 cleanup inventory candidates are the vestigial database-path `all_resources` argument on `DatabaseLeaseReservations.owns` and the unpaced `bulk_delete_task` progress callback. The Phase H register owns the manual 1,000- and 2,500-selected-row cases, actual initial-resource counts, largest statements, and contention timing.

### Launch preflight follow-up and remaining selection-sized SQL

In `06e9f660` the launch-time resource preflight checks at most 499 keys plus the `EXISTS` projection bind per statement. It exits on the first held key. The reviewer accepted it after 115 PowerCRUD tests passed with two Redis-unavailable skips on PostgreSQL 16 at Read Committed. The reviewer did not run the coordinator suite or benchmarks.

Michael kept the existing Django collector delete. The traced through-table statement binds selected book IDs plus through-row IDs. This is an unverified risk at the default 1,000-row cap when enough links are present to exceed SQL Server's 2,100-parameter limit. Django's `IN` splitting can produce multiple predicates in one statement. Collector batching of related objects does not independently budget the added verified-PK predicate. The manual H cases will verify the preflight fix and test the delete prediction.

The source audit searched both packages for literal and dynamic `__in` lookups, bulk ORM operations, and generated ordering and collector queries. These are remaining statements that scale with the bulk selection or its derived resource or relationship set. Line numbers refer to `06e9f660`.

| Location | Statement shape |
| --- | --- |
| `src/powercrud/mixins/bulk_mixin/view_mixin.py:114` | Selection metadata count filtered by all selected PKs. |
| `src/powercrud/mixins/bulk_mixin/view_mixin.py:279` | Bulk POST's selected-PK queryset and the reads or synchronous writes that evaluate it. |
| `src/powercrud/tasks.py:98`, `:224` | Delete and update worker selected-PK querysets. Count, PK extraction and row evaluation inherit the same predicate. |
| `packages/django-task-coordinator/src/task_coordinator/manager.py:1680` | Initial conflict lookup by all derived resource keys. This is separate from the chunked `EXISTS` preflight. |
| `packages/django-task-coordinator/src/task_coordinator/relationships.py:210`, `:237` | Protected delete root and related-row locks, with one lookup value per root or frontier PK. |
| `packages/django-task-coordinator/src/task_coordinator/relationships.py:252`, `:257`, `:261`, `:264`, `:275`–`:277` | Collector discovery receives the full root set and applies backend batching where it supports it. Verification reads the collector querysets and adds a full verified-PK predicate to fast deletes and queryset-based field updates. This produces the observed two-list through-table delete. |
| `packages/django-task-coordinator/src/task_coordinator/retirement.py:110` | Retirement counts all durable initial resource keys to verify release evidence. |
| `packages/django-task-coordinator/src/task_coordinator/management/commands/list_unresolved_executions.py:44` | Operator inspection combines execution ID with all durable initial resource keys. |

Adjacent paths scale with other input sizes. Per-object M2M mutations in `src/powercrud/mixins/bulk_mixin/operation_mixin.py:564`–`:568` depend on link counts rather than the number of selected source records per statement. The dropdown sort fallback in `src/powercrud/mixins/filtering_mixin.py:359`–`:364` uses an option-sized `CASE` and `IN` list. Dependent form filters in `src/powercrud/mixins/form_mixin.py:605`–`:638` can bind multivalued field selections. The gate deletion in `packages/django-task-coordinator/src/task_coordinator/retirement.py:138` scales with attempts rather than selected records. These paths were inspected and left unchanged.

#### Serial suite and timing verification

Product revision `06e9f660`. The suites ran serially with the development containers available.

```bash
./runproj exec 'TASK_COORDINATOR_TEST_POSTGRES=1 ./runtests --pytest --suite coordinator'
./runproj exec './runtests --pytest --suite powercrud'
```

| Selection | Passed | Skipped | Failed | Deselected |
| --- | ---: | ---: | ---: | ---: |
| Coordinator | 253 | 0 | 0 | 0 |
| PowerCRUD default server | 1,282 | 24 | 0 | 119 |
| PowerCRUD minimal settings | 5 | 2 | 0 | 0 |
| PowerCRUD Bootstrap server | 32 | 0 | 0 | 0 |

The 24 default skips required Bootstrap settings. The two minimal-settings skips require a separately isolated q2-absent environment and blocked optional imports respectively. The server command deselected the Playwright cases. The coordinator suite took 138.49 seconds. The PowerCRUD selections took 79.46, 3.78 and 3.62 seconds.

The focused timing used a temporary copy of `src/tests/bench_g4_bulk.py` with the delivery loop limited to one iteration and its first sample retained. That temporary copy was removed after the run.

```bash
./runproj exec 'unset POWERCRUD_G4_ATTRIBUTE; export POWERCRUD_G4=database POWERCRUD_G4_ROW_PROGRESS_ONLY=1 PYTEST_ADDOPTS="-s --no-cov"; ./runtests --pytest "src/tests/bench_g4_single_local.py::test_g4_bulk_cost[delete-990]" "src/tests/bench_g4_single_local.py::test_g4_bulk_cost[scalar-990]"'
```

Both cases passed in 18.57 seconds on PostgreSQL 16.15 at Read Committed, psycopg 3.3.6 and django-q2 1.11.1.

| 990-row case | Prior worker median (s) | Single worker sample (s) | Worker SQL, prior → now | Launch SQL, prior → now | Maximum launch binds, now |
| --- | ---: | ---: | ---: | ---: | ---: |
| Delete | 0.496 | 0.534 | 239 → 239 | 48 → 49 | 990 |
| Scalar | 15.825 | 15.612 | 14,321 → 14,321 | 48 → 49 | 990 |

The worker statement totals were unchanged and the single timings are consistent with the previous worker timings at this sample size. The added statement is in launch. Other launch lookups still reached 990 binds and the delete worker still reached 1,485. The full matrix was skipped because the preflight change only affects launch. SQL Server behavior remains for the manual H run.
