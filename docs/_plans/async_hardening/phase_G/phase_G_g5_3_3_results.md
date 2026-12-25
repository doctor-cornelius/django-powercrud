# G5.3.3 final verification

Product revision `65911e66`, based on `2c8baea5`. The only runtime constructor for `WorkerLease` is database q2 admission. It supplies the coordinator alias. The old fallback calls passed an argument that `WorkerLease.check()` no longer accepted. The cleanup removes those calls and the `all_resources` parameter from both packages. An active lease without a database alias is rejected at the write boundary. Ordinary writes still use the routed transaction when there is no worker lease. The database path still waits for the checkpoint, verifies the exact attempt and observes Stop before writing.

The C5 transaction tests now exercise ordinary routed writes directly. They retain assertions for commit, rollback, deferred callbacks, cascading deletes, through-table changes and mismatched routing. Existing coordinator tests exercise the real database worker gate, Stop after the local wait and rollback on checkpoint errors. The focused run passed 71 PowerCRUD tests and three coordinator tests.

## G5.1 inventory rerun

The audit used the fixed-string alternatives from all 17 rows of the [G5.1 inventory](phase_G_g5_1_inventory.md#f6-dispositions), against `packages/django-task-coordinator`, `src` and `docs/mkdocs`. It also repeated the five separate entry-point and registration searches from G5.1. The additional checkpoint searches for `all_resources`, `record_effects` and `reservations.stop_requested` had no matches in that scope.

| G5.1 row | Remaining uses |
| --- | --- |
| Pending acquisition journal and internal release | Durable pending submission/access and publication/cleanup obligations, their tests and unrelated uses of the word “pending”. The cache acquisition journal is gone. |
| Task and membership registries, CAS and DatabaseCache SQL | Optional progress-cache savepoint handling, sample cache aliases and the progress-fault tests use `DatabaseCache`. Membership references include application relations and test fixtures. No coordination CAS or task index remains. |
| Handover and orphaned markers | Retirement assertions and historical references. No active policy reader, app or migration remains. |
| Execution identity lost after cache loss | `get_cleanup_identity` reads durable evidence. Unclassifiable receipt diagnostics and tests remain. |
| Cache-capacity validation | Old tuning prose still mentions `MAX_ENTRIES` and `CULL_FREQUENCY`. The coordinator has no cache-capacity check. |
| Permanent retirement keys and legacy readers | Durable retirement and replay tests protect against old deliveries. The old cache reader is gone. |
| Execution ownership and deferred authorisation | `PendingAccess` and trusted action-specific grants are durable. The cached submission grant is gone. |
| Per-row stop checkpoint | `check_write_checkpoint` and `check_task_ownership` remain database worker checks. The synchronous shim still allows ordinary writes. |
| Lifecycle decisions over reservation fields | Store-free lifecycle helpers and their tests remain, alongside database Stop and retry decisions. |
| Terminal evidence and publication | Durable `publication_pending` evidence remains. Cached finished and unresolved records are gone. |
| Dispatch claim | Durable `callback_claimed` evidence and duplicate-delivery tests remain. |
| External cleanup | Durable `external_cleanup_pending` and dashboard cleanup hooks remain. |
| Submission and worker-start markers | `record_submission_issue` and exact-attempt admission preserve submission and claim evidence. Cache markers are gone. |
| Progress as retirement guard | `get_progress` and the progress prefix serve display. Retirement relies on durable evidence. |
| Cross-host wall-clock deadlines | ORM database time, `envelope_deadline`, local monotonic lease checks and the `CONFLICT_TTL` timing compatibility alias remain. |
| Legacy resource and active keys | Version-1 snapshot decoding still accepts former active/conflict prefix fields and discards them. `conflict_model_prefix` still names durable resource keys. Active-task enumeration and resource conflict decisions use database state. |
| q2 result and callable envelope | Signed preparation and worker binding, durable receipt classification and optional q2 result lookup remain. Other “cached” hits include display, memoization, tests and documentation. |

The separate entry-point searches account for configuration snapshot reconstruction and manager construction in durable delivery. The WriteGuard registration searches account for removal assertions. Other `MIGRATION_MODULES` hits are test settings. The async reference, configuration options and bulk async guide still contain old cache-coordination guidance. Phase H owns the upgrade guidance and drain rehearsal.

## Source comparison with F6

Physical lines in tracked Python files at `bbf98cef` and `65911e66`, using the F6 scope and counting blank lines, comments and migrations. Test counts are separate. The coordinator uses durable execution, attempt, gate, resource and pending-access rows. Zero cache key families carry coordination correctness. Optional display, q2 broker/result storage and cache capability probes are outside that count.

| Scope | F6 files | G5 files | F6 lines | G5 lines | Added | Removed | Net lines |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Coordinator product | 21 | 28 | 5,491 | 5,772 | 2,789 | 2,508 | +281 |
| Coordinator tests | 26 | 27 | 5,250 | 4,483 | 2,724 | 3,491 | −767 |
| PowerCRUD product | 95 | 95 | 21,071 | 21,369 | 483 | 185 | +298 |
| PowerCRUD tests | 72 | 74 | 40,516 | 41,281 | 2,017 | 1,252 | +765 |
| Sample tests | 5 | 6 | 2,730 | 2,917 | 197 | 10 | +187 |

Added and removed counts use `git diff --no-renames --numstat` over the same scopes. The coordinator product row is the canonical F6 source-size metric.

## Execution evidence

The implementation run used `./runproj exec env TASK_COORDINATOR_TEST_POSTGRES=1 ./runtests --pytest --suite all` on `65911e66`. The harness reported Python 3.15.3 and Django 6.1.2.

| Server selection | Passed | Skipped | Failed |
| --- | ---: | ---: | ---: |
| PowerCRUD and sample | 1,267 | 24 | 0 |
| Minimal settings | 5 | 2 | 0 |
| Bootstrap overlay | 32 | 0 | 0 |
| Coordinator | 146 | 0 | 0 |

The main suite skipped 24 Bootstrap cases under the default template settings and deselected 119 browser tests. The dedicated Bootstrap server selection passed. Two minimal-settings cases require a separate environment with django-q2 absent or optional imports blocked. Browser runs on the parent revision `2c8baea5` recorded 112 passed and seven skipped under the main settings and 30 passed under Bootstrap. This run did not repeat them.

The coordinator run included the real ORM and Redis retirement delivery cases. The external reviewer's earlier Redis-less runs remain separate evidence. At `33176e4a` their combined selection had 254 passes and eight Redis-dependent failures. At `5be48888` their coordinator run had 145 passes and one Redis-dependent failure, and their selected PowerCRUD run had 191 passes.

Coordination uses the Django ORM and requires `select_for_update`, NOWAIT and explicit Read Committed. SQLite is refused for coordination. SQL Server must pass the manual Phase H run. Oracle and MySQL/MariaDB are supported and remain unverified.

## Database-only 990-row matrix

Command used on the final product revision:

```bash
./runproj exec 'unset POWERCRUD_G4_ATTRIBUTE; export POWERCRUD_G4=database POWERCRUD_G4_ROW_PROGRESS_ONLY=1 PYTEST_ADDOPTS="-s --no-cov -k 990"; ./runtests --pytest src/tests/bench_g4_bulk.py'
```

Each workload uses one warm-up and three measured deliveries. SQL counting is enabled, with coverage and call-site attribution off. The comparison uses the recorded row-progress-only F6 and final G4 medians. [G4 evidence](phase_G_g4_results.md#final-990-row-follow-up)

Five passed and eight were deselected in 391.08 seconds. The harness reported PostgreSQL 16.15 (Debian 16.15-1.pgdg13+2), Read Committed, psycopg 3.3.6 and django-q2 1.11.1.

Elapsed columns are medians in seconds. SQL counts are medians for launch, dequeue, worker and monitor. Redis is the median worker command count. Maximum binds cover all phases and measured runs.

| Workload | Launch | First save | Worker | Monitor | SQL by phase | Redis | Max binds | Worker samples | F6 worker | G5 / F6 | G4 worker | G5 / G4 |
| --- | ---: | ---: | ---: | ---: | --- | ---: | ---: | --- | ---: | ---: | ---: | ---: |
| Scalar | 0.182 | 0.212 | 19.463 | 0.086 | 49 / 2 / 14,381 / 42 | 63 | 990 | 19.209, 19.997, 19.463 | 17.533 | 1.11× | 15.825 | 1.23× |
| Foreign key | 0.173 | 0.268 | 20.209 | 0.068 | 49 / 2 / 15,421 / 42 | 66 | 990 | 20.209, 19.868, 20.554 | 18.263 | 1.11× | 16.797 | 1.20× |
| Many-to-many | 0.178 | 0.264 | 26.352 | 0.066 | 49 / 2 / 20,972 / 42 | 84 | 990 | 26.657, 26.352, 26.029 | 20.578 | 1.28× | 21.650 | 1.22× |
| Mixed | 0.185 | 0.402 | 28.720 | 0.077 | 49 / 2 / 22,040 / 42 | 90 | 990 | 27.864, 28.720, 29.324 | 20.994 | 1.37× | 22.425 | 1.28× |
| Delete | 0.177 | — | 0.612 | 0.071 | 49 / 2 / 239 / 42 | 9 | 1,485 | 0.612, 0.609, 0.756 | 13.669 | 0.04× | 0.496 | 1.23× |

Scalar, foreign-key and many-to-many met their 1.5× F6 target. Mixed met its 2× ceiling. Delete had no target. Worker medians were 20–28% slower than the prior G4 run. The four update workloads used 60–120 more worker SQL statements, and delete used the same number. This was a single matrix without call-site attribution, so the cause of the timing difference is unverified.

## Paired G4 and G5 benchmark

The follow-up ran G4 `f5501cf6` and then G5 `65911e66` in one container session using the command and benchmark flags above. Both used Python 3.15.3, Django 6.1.2, PostgreSQL 16.15 at Read Committed, psycopg 3.3.6 and django-q2 1.11.1. Both passed all five cases with eight deselected. The G4 matrix took 344.92 seconds and G5 took 345.65 seconds. Each workload had one warm-up and three measured deliveries.

| Workload | G4 worker median (s) | G5 worker median (s) | Change | G4 worker SQL median | G5 worker SQL median |
| --- | ---: | ---: | ---: | ---: | ---: |
| Scalar | 17.321 | 17.187 | −0.8% | 14,341 | 14,341 |
| Foreign key | 17.348 | 17.835 | +2.8% | 15,361 | 15,381 |
| Many-to-many | 23.476 | 23.942 | +2.0% | 20,912 | 20,932 |
| Mixed | 25.105 | 24.671 | −1.7% | 21,980 | 21,960 |
| Delete | 0.529 | 0.526 | −0.6% | 239 | 239 |

| Workload | Recorded F6 worker median (s) | Paired G5 / F6 | Target |
| --- | ---: | ---: | --- |
| Scalar | 17.533 | 0.98× | Met 1.5× target |
| Foreign key | 18.263 | 0.98× | Met 1.5× target |
| Many-to-many | 20.578 | 1.16× | Met 1.5× target |
| Mixed | 20.994 | 1.18× | Met 2× ceiling |
| Delete | 13.669 | 0.04× | No target |

The external reviewer accepted the paired evidence. The earlier 20–28% update-worker slowdown did not reproduce, worker SQL medians were within 20 statements, and delete was effectively unchanged. No bisection is needed. The same G4 revision measured 17.321 versus 15.825 seconds for scalar and 25.105 versus 22.425 seconds for mixed across sessions. The same G5 revision measured 17.187 versus 19.463 seconds for scalar. Session-to-session variation on the same machine was of the same order as the earlier gap. Its cause is unknown.

## Sample lifecycle follow-up

The sample skip messages describe PostgreSQL as the automated test scope. The same-connection Stop variant from before `2c8baea5` was dropped because the Stop write would join the worker's application transaction and roll back with it. The retained tests submit Stop over a separate database connection so it commits independently, then verify rollback and the durable stopped outcome. They exercise Stop during preparation and after the first write.
