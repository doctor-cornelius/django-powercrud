# G5.1 — Legacy coordination inventory

Implementation base `a4aaf7b1`. Reviewer product reference `ad5d9eae`. F6 baseline `bbf98cef`. Michael approved the 17-row set and drain prerequisites. Retained cache uses are subject to G5.2 proving cache-independent access and correctness. Michael approved the separate cleanup decisions recorded below. [Canonical F6 inventory](../phase_F/phase_F_notes.md#cache-compensation-inventory) · [G1–G4 evidence](phase_G_notes.md)

## F6 dispositions

Coordinator source references below are relative to `packages/django-task-coordinator/src/task_coordinator/` unless identified as PowerCRUD. The search terms are also the audit and final removal search seeds.

Search scope was `packages/django-task-coordinator`, `src` and `docs/mkdocs`. Each row was searched with fixed-string alternatives from its last column. Searches for `CoordinatorConfig.from_snapshot`, `construct_manager`, `task_coordinator_write_guard`, `task_coordinator.write_guard` and `MIGRATION_MODULES` checked reconstructed entry points and WriteGuard registration separately.

| F6 mechanism | Proposed disposition and rare case | Replacement and evidence | Search terms |
| --- | --- | --- | --- |
| Pending acquisition journal and internal release | Remove cache journal; atomic reserve/release covers crash between resource updates; keep external cleanup separately | database_resources.py, database_execution.py; G2.1/G3.3 | Reservations.prepare, pending, cleanup_pending |
| Task and membership registries, CAS and DatabaseCache SQL | Remove conditional cache store; execution discovery and transactional resource ownership preserve concurrent members | manager.py `_reconcile_database_tasks`, database_resources.py; G2.1 | ConditionalCache, DatabaseCache, members, task_index_key |
| Handover and orphaned markers | Remove cache handover and delete the unreleased WriteGuard app, model and migration outright in G5.3; gate fences old attempts before release and ordinary writes contend on durable resources | write_protection.py, database_execution.py, database_resources.py; G2.2–G3.5 | handover_resources, clear_resolved_handover, WriteGuard, TASK_COORDINATOR_GUARDED_HANDOVER |
| Execution identity lost after cache loss | Remove cache identity loss handling; durable identity and retired markers classify late copies; genuinely unclassifiable receipts still require investigation | state.py `get_cleanup_identity`, q2.py database binding, retirement.py; G3.4 | identity_key, get_cleanup_identity, unclassifiable |
| Cache-capacity validation | Remove coordination-specific capacity checks and CAS backend requirements; assess display cache separately | manager.py `_validate_cache_capacity`, checks.py; G5.2 fault proof pending | _validate_cache_capacity, validate_cache_backend, MAX_ENTRIES, CULL_FREQUENCY |
| Permanent retirement keys and legacy readers | Remove legacy layouts after drain; durable single-use marker protects ORM/Redis replay; brokers without proven disposal retain full identity | retirement.py, q2.py; G3.4 | retired_key, reclaim_expired_terminal, lookup_legacy_name |
| Execution ownership and deferred authorisation | Remove cached principal grant; pending row binds pre-commit principal and matching execution promotion; retain trusted action-specific grants | PowerCRUD async_progress.py and async_mixin.py, database_execution.py; G2.1/G5.2 | submission_access_key, PendingAccess, grant_async_task_access |
| Per-row stop checkpoint | Remove old reservation reads; retain exact DB Stop, lease and commit gate; handle late Stop and renewal loss | write_protection.py, lease.py, database_execution.py; G2.2/G4 | check_write_checkpoint, check_task_ownership, all_resources |
| Lifecycle decisions over reservation fields | Remove reservation-dictionary readers used only by legacy coordination; retain shared decisions and tests where the DB path still uses their semantics | lifecycle.py, database_execution.py; G1–G3 | retry_permitted, request_stop, safely_ended, unclaimed |
| Terminal evidence and publication | Remove cached terminal and unresolved records; preserve DB publication obligation and visibility deadline after interrupted reporting | database_execution.py and q2.py `_dispatch_database_completion`; G2.2/G3.3 | finished_key, unresolved_key, publish_terminal, publication_pending |
| Dispatch claim | Remove cached callback claim; keep committed single-attempt callback claim across duplicates and interruption | q2.py `_dispatch_database_completion`; G3.3 | dispatch_key, claim_completion_dispatch, callback_claimed |
| External cleanup | Remove cache release journal; retain durable obligation and exact-owner release; G5.2 must prove cache errors do not block required cleanup or retirement | q2.py `cleanup_database_display`, retirement.py, tracking.py; G3.3 and reviewer finding | _cleanup_task_artifacts, external_cleanup_pending, cleanup_dashboard_data |
| Submission and worker-start markers | Remove cache markers; durable submission and claimed attempt distinguish rejection, lost enqueue response and worker beating submitter | database_execution.py, manager.py `_record_submission_issue`, q2.py; G2.1/G3.4 | submission_key, worker_started_key, record_submission_issue |
| Progress as retirement guard | Remove progress presence as evidence; retain best-effort display; missing durable evidence blocks retirement independently of cache | retirement.py, manager.py `get_progress`; G3.4/G5.2 | _reclaim_task, get_progress, progress_prefix |
| Cross-host wall-clock deadlines | Remove cache-store wall-clock decisions; preserve ORM database-time decisions and conservative local monotonic cutoff | database_execution.py, lease.py, config.py; G3.1 | Reservations._live, envelope_deadline, Now(), CONFLICT_TTL |
| Legacy resource and active keys | Remove legacy readers after Phase H accounts for outstanding jobs, receipts and interrupted cleanup; retain durable resource namespace semantics | manager.py `check_conflict`, reservations.py, database_resources.py; G3.4/G4 | active_prefix, conflict_prefix, conflict_model_prefix, get_active_tasks |
| q2 result and callable envelope | Retain signed delivery, receipt verification and optional result retrieval; remove only cache authority and obsolete identity readers; preserve public completion adapters | q2.py, retirement.py; G3.1/G3.3/G3.4 | _prepare_delivery, _bind_worker, lookup_legacy_name, fetch_cached, cached |

## Removal surfaces

| Surface | Remaining consumers to account for |
| --- | --- |
| Reservation store, state and cache CAS | Coordinator `manager`, `q2`, `state`, `reservations`, `cache_operations`, `context`, `lease` and `write_protection`; PowerCRUD `async_manager`, `async_context`, `async_progress`, `async_mixin` and bulk view. Follow `CoordinatorConfig.from_snapshot`, `construct_manager`, q2 worker and completion paths, and scheduled entry points before dropping readers. |
| WriteGuard | `write_guard/apps.py`, model and `0001_initial`; coordinator protection helpers, PowerCRUD protection adapter and guarded bulk/ordinary write callers, C5 fixtures and legacy handover tests. Preserve demonstrated ordinary and managed database write exclusion. |
| Settings and checks | Audit legacy prefix settings, `TASK_COORDINATOR_GUARDED_HANDOVER`, `CONFLICT_TTL`, `CLEANUP_GRACE_PERIOD`, `MAX_TASK_DURATION`, cache-capacity checks and W003–W005 in coordinator checks, sample and PowerCRUD defaults/scheduling. `CONFLICT_TTL` has durable timing consumers and pre-G3 delivery compatibility, so removal of the cache store does not by itself settle its alias disposition. Preserve display TTL, result visibility, and capability and timing validation. |
| Tests | Coordinator `test_state`, `test_state_locks`, `test_lifecycle`, `test_f3_cluster_delivery`, `test_q2_adapter`, `test_configuration_validation`; PowerCRUD `test_async_polling`, `test_c5_bulk_reservations`, compatibility and browser cases. Retire tests of legacy mechanics only after mapping behavioral guarantees to database coverage. Keep the database launch, execution, capability and relationship suites and the store-free decisions. |
| Benchmarks and documentation | Preserve historical F6/G4 commands and the cache-mode comparator in `src/tests/bench_g4_bulk.py` as historical evidence. Audit runnable benchmark selectors, sample config, coordinator package documentation, and MkDocs async reference, config options and bulk async guide for changes at the applicable step. |

## Proposed decisions

- **Conflict lookup.** The sole product caller passes a dictionary with one model and selected PKs. `check_conflict` builds one key per distinct normalized PK and projects the PK from a single `pk__in` with `execution_id__isnull=False`. At 1,000 selections there are at most **1,000 binds**, including for a job that later acquires descendants. `IS NOT NULL` and the projection add no binds. This leaves **1,100** below SQL Server’s 2,100 limit. Standalone or raised-cap calls have no such bound. Descendant acquisition is separate and its ownership updates are chunked. Michael approved deferring chunking. Carry G4.2 forward if the final G5 source trace confirms that all measured paths are preserved. [Caller](../../../../src/powercrud/mixins/async_mixin.py#L372) · [Lookup](../../../../packages/django-task-coordinator/src/task_coordinator/manager.py#L1658) · [G4 bind diagnostic](phase_G_g4_results.md#reviewer-acceptance-and-bind-diagnostics)
- **Checkpoint and progress.** Michael approved removing the unused database-path `all_resources` argument as signature cleanup. Preserve the initial-resource check, descendant acquisition validation, Stop handling and final gate. Michael approved keeping bulk-delete progress cadence. Protected deletion already reports once for the batch. [G4 workload results](phase_G_g4_results.md)
- **WriteGuard release history and removal.** Michael approved deleting the app, model and migration outright in G5.3. Local tag containment checks found no tag containing the early Phase C commits `90941da4` and `4d922b61` or the migration commit `61d71402`. The `0.9.18` tag tree and changelog had no WriteGuard code or mention. PyPI listed only `0.9.18` artifacts from 30 November onward. Inspection of its SHA-256-verified wheel and sdist found no WriteGuard paths or references. GitHub listed no pre-release from that period, TestPyPI had no PowerCRUD project under the distribution name, and neither index had a `django-task-coordinator` project. No publicly published pre-release build containing WriteGuard was found in those channels. Development and test databases may hold a stray unused table. [PyPI release](https://pypi.org/project/django-powercrud/0.9.18/) · [GitHub releases](https://github.com/doctor-cornelius/django-powercrud/releases)

## Phase H drain prerequisites for legacy readers

- Inventory all producers, namespaces, broker routes, worker and monitor processes. Block new coordinated submissions and pause schedules that launch them.
- Account for queued, already-dequeued, running, retryable and suppressed deliveries, including locked or unacknowledged receipts and copies in worker or monitor queues. For Redis, account for lost workers after admission as well as messages still queued.
- Reconcile interrupted acquisition, handover, release and external cleanup, including cleanup left pending after release. Keep unexplained receipts and inconsistent closure evidence for investigation. Release stranded protection only after proving the old writer exited or was durably fenced and identifying the exact owner and generation.
- Capture the drain evidence before replacing old processes. Phase H covers the 0.9.19 upgrade and downgrade check and downstream instructions. [Phase H checklist](../0_async_hardening-plan.md#phase-h--validate-and-release)

## Proposed retentions

- Durable execution, attempt, resource and pending-access state, trusted action-specific grants, same-transaction commit evidence, fencing and exact-owner release.
- Durable publication, the single callback-attempt claim, external cleanup and result visibility deadlines. Preserve permanent retirement markers and full identity where safe retirement is unproved.
- Signed q2 callable envelopes and receipt verification, public completion adapters, optional result retrieval and best-effort progress display. The display cache has no lifecycle or access authority.
- Shared checkpoint and lease semantics, stable resource-key namespacing, the durable timing compatibility alias where still consumed, and store-free lifecycle decisions and tests.

A GET that races pending-access promotion re-reads the durable execution and checks the requester against the promoted identity before returning progress; the temporary cached grant plays no part. [Poll race evidence](phase_G_notes.md#g21-chunk-1--submission-and-access) · [Polling code](../../../../src/powercrud/async_progress.py)

## Verification

The commands below ran serially. The canary run used the same selections with `-p g5_canary_temp` appended to `PYTEST_ADDOPTS`.

```bash
./runproj exec 'export PYTHONPATH=".:$PYTHONPATH" PYTEST_ADDOPTS="--no-cov -q"
TASK_COORDINATOR_TEST_POSTGRES=1 ./runtests --pytest --suite coordinator \
    packages/django-task-coordinator/tests/coordinator_tests/test_database_execution.py \
    packages/django-task-coordinator/tests/coordinator_tests/test_launch_delivery.py::TestLaunchDelivery::test_retirement_defers_until_orm_submitter_returns \
    packages/django-task-coordinator/tests/coordinator_tests/test_launch_delivery.py::TestLaunchDelivery::test_retirement_orders_real_broker_receipts_and_late_worker_copies \
    packages/django-task-coordinator/tests/coordinator_tests/test_launch_delivery.py::TestLaunchDelivery::test_admitted_worker_renews_past_signed_delivery_deadline \
    packages/django-task-coordinator/tests/coordinator_tests/test_launch_delivery.py::TestLaunchDelivery::test_database_retry_requires_real_monitor
./runtests --pytest --suite powercrud \
    src/tests/test_c5_bulk_reservations.py::test_database_bulk_post_defers_real_delivery \
    src/tests/test_c5_bulk_reservations.py::test_database_coordinator_runs_builtin_bulk_update \
    src/tests/test_async_polling.py::TestProgressPolling::test_database_pending_access_requires_matching_principal_and_row \
    src/tests/test_database_relationship_guards.py'
```

The temporary pytest fixture patched the shared `Reservations` and `ConditionalCache` constructors, the legacy backend validation path, the state key constructors and cache-only helpers, the PowerCRUD temporary grant key helper, and common Django cache operations for the identified legacy key families. It raised before entering the store and failed at teardown if application code caught a hit. Durable identity reads and normal progress cache access remained available. Instrumentation covered pytest's process only. Thread-local cache backend instances that were created later and separately spawned q2 workers were outside its direct cache interception. The broker cases still exercised real receipts, but a clean parent result supplies no additional canary evidence for the child process.

| Selection | Baseline | Strict canary |
| --- | --- | --- |
| Coordinator | 48 passed | 47 passed, 1 failed, 1 teardown error on the same test |
| PowerCRUD | 67 passed | 66 passed, 1 failed, 1 teardown error on the same test |

There were no skips in these selections. A broader coordinator baseline covering both entire test modules passed 58 tests with no skips or failures.

The positive control, `test_state_locks.py::TestConflictDetection::test_add_conflict_ids_success`, failed as expected at legacy backend validation, with one call failure and one teardown error. Each flagged database test passed its isolated canary rerun. For those reruns the temporary fixture seeded only the optional progress key in the coordinator case and used database mode for shared setup in the PowerCRUD case. Both test bodies otherwise ran with the same canary. No test changes were committed. The strict hits demonstrate a display setup dependency and a mixed test fixture. They do not demonstrate database correctness falling back to cache. The isolated reruns do not prove cache independence or substitute for G5.2.

- **Coordinator cleanup fixture exposed a legacy reader on the database manager.** `test_released_cleanup_resumes_after_callback_claim_and_expiry` calls `create_progress_key` to seed an optional display artifact. That helper reads the cached retirement marker even with a database alias. The canary interrupted the read, the helper caught its error, and the test failed because it had no display artifact to check. The production search found only the legacy `add_active_task` caller in these packages. Propose removing its cached retirement check with the legacy path, accounting for any public callers of `create_progress_key`; seed optional progress directly in the database recovery test. This hit supplies no evidence that durable ownership or cleanup relied on a cached retirement record. [Progress helper](../../../../packages/django-task-coordinator/src/task_coordinator/manager.py#L1711) · [Cleanup test](../../../../packages/django-task-coordinator/tests/coordinator_tests/test_database_execution.py#L220)
- **PowerCRUD pending-access test has unrelated legacy setup.** `test_database_pending_access_requires_matching_principal_and_row` inherits setup that creates a cache-mode `AsyncManager` before the test body constructs its own database-mode manager. The canary blocked that cache backend validation. Propose moving the durable test to database-only setup when the legacy fixtures are removed. This hit does not implicate the pending access implementation. [Shared setup](../../../../src/tests/test_async_polling.py#L34) · [Pending-access case](../../../../src/tests/test_async_polling.py#L269)

The bundled PowerCRUD dashboard manager inherits the no-op `cleanup_dashboard_data` and persists dashboard state through `ModelTrackingMixin.async_task_lifecycle`. That method calls `get_task_observation`. Its database observation path can read cached progress for an active execution, while terminal evidence comes from the database. The shared cleanup path still deletes cached progress before invoking either hook. G5.2 owns the failing reproduction and verification of both completion and retirement, including the effect of a timeout on held locks. [Tracking lifecycle](../../../../packages/django-task-coordinator/src/task_coordinator/tracking.py#L186) · [Database observation](../../../../packages/django-task-coordinator/src/task_coordinator/manager.py#L1053) · [Cleanup](../../../../packages/django-task-coordinator/src/task_coordinator/q2.py#L1534)
