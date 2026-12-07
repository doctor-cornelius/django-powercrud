# Phase G — Design and verification notes

The [Phase G plan](phase_G_plan.md) follows the [parent plan](../0_async_hardening-plan.md#phase-g--replace-authoritative-cache-storage) and [shared decisions](../0_async_hardening-notes.md#phase-g--replace-authoritative-cache-storage). The [approved Phase F contract](../phase_F/phase_F_lifecycle_contract.md) governs transitions T1–T13. The [F6 handoff](../phase_F/phase_F_notes.md#phase-f6--document-the-lifecycle-and-storage-handoff) pins the baseline to `bbf98cef` and links the transition tests. The [external review](../phase_F/phase_F_notes.md#f6-external-review) cleared F6 after source inspection.

The Phase G checkout started at `09b4aebd`, with the same tree as the handover at `21a7d64f`. Preserve the later polling fix (`eb26a4ad`, keep polling a live task with no progress payload) and Authors cooperative Stop demo (`ac0b2374`). Use `bbf98cef` for the published F6 comparison and use the Phase G starting tree for those behaviour regressions. Planning has recorded no new runtime evidence.

G develops and verifies the database-backed design, including the evidence required before retiring legacy readers. H owns installed-artifact acceptance, the drain and rollback rehearsal, production cutover and comprehensive stable documentation. Record affected pages in the [H4 documentation register](../0_async_hardening-notes.md#interim-stable-documentation-through-phase-g). The shared issue links most directly affected are [8–11](../0_async_hardening-notes.md#key-async-hardening-issues), with regression coverage for status, outcomes, manager identity and package boundaries (6, 7, 12 and 13).

## Plan Phases

### G1 — Review the guarded-write design before implementation

#### Write and recovery candidate

Use a coordinator-owned attempt row as the candidate transaction gate. A reservation row is an alternative if its locking scope permits independent lease and stop updates. The initial support proposal puts the gate and commit marker on the actual write alias and connection, inside the outer transaction that owns the covered PowerCRUD changes. Resolve routing for the root operation, related writes, M2M through rows, deletes and cascades, and protected descendants. Include nested atomic blocks, connection loss at commit, and callers that span multiple transactions in the support decision. An independently committed write requires its own coverage and proof. Reject unsupported guarded routing before mutation. Treat effects of an already-started unsupported or unprovable operation, including external effects, as unknown.

1. **Worker enters.** Take the gate on the actual write connection and recheck the exact execution and attempt, fence, resource ownership and applicable admission before starting or re-entering the guarded write. A missing or mismatched gate denies entry. The marker identifies the execution and attempt and is written within the same outer commit as the covered changes. Record how the gate is created before a worker can enter and retained while the attempt can still act.
2. **Recovery enters.** Take the same gate and re-evaluate the matching attempt and the reason for recovery. If the worker still holds it, recovery waits or leaves the attempt unresolved on contention, timeout or an ambiguous database failure. A lease expiry or exception alone only triggers investigation. If the worker already entered, it may still commit while recovery is waiting. Its outcome must be resolved before any conflicting writer proceeds under the replacement protocol.
3. **Recovery fences and reads.** Under exclusion, use a read whose visibility includes the previous holder's completed transaction. Persist a fence that prevents the old attempt from entering again and check the matching marker. Make the fence and recovery decision durable before making rollback-based retry or replacement available. A visible marker establishes commit for the covered changes. Absence establishes rollback only once exclusion, visibility and prevention of re-entry are all proved. If any part of that proof fails, keep the outcome unknown and keep the release obligation.
4. **Replacement writes.** Require the same effective resource protection on all cooperating paths before a replacement can write. An attempt lock orders a worker and its recovery. Resource exclusion must also order different attempts and form, inline and delete writes, including descendants and mixed-resource batches. Prove exact matching release and protect new owners from stale renewals, writes and cleanup.

Evaluate whether a transaction-long attempt lock blocks the stop request, heartbeat or reconciler in a way that defeats cooperative Stop or lease renewal. Compare a separate gate row with short control transactions, and assess a conditional write fence as an alternative if it serializes with recovery and forces a full rollback when a stale attempt loses. Review lock order across control, resource and business rows. Define what the final checkpoint observes if stop or ownership changes and what is allowed once commit is in flight. Test the worker paused before the guard, after the final checkpoint with the transaction open, and after commit before reporting. Include crash before commit, failure after commit, outer rollback after an inner savepoint, and the old worker resuming after a durable fence. A stale worker that loses the fence must leave no business changes. A prior transaction that commits while recovery waits must leave its marker and block retry of that execution.

#### State storage candidate

Consider directly storing Queued, Running, Ended, Ownership lost, Retry eligible, Outcome recorded and Closed. Direct states can remove inference from compatibility labels and flags such as legacy `was_running`, and may absorb some retry or end flags once their remaining uses are mapped. Compare this with keeping the current decision inputs behind a database-backed record. Keep exact claim count, per-attempt end and effects, stop target and cause, release evidence, outcome admission, publication, callback claim, and cleanup obligations. Closed can still have unknown effects or pending release and cleanup. In G1.3, record the proposed reservation field count against F6's **29**, following the [same counting method](../phase_F/phase_F_notes.md#reproducible-f6-baseline). List fields moved to separate records and report their counts so the comparison shows how much was removed and how much was relocated.

#### Backend proof and approval

Implement coordinator database access through the Django ORM and migrations, without raw or vendor-specific SQL. Use fail-fast row locking, an explicit Read Committed configuration check, and deployment settings for optional wait and stalled-connection timeouts. Read the marker in a separate ORM statement after obtaining the attempt lock. Verify Stop and renewal by observing completion while the gate is held. [G1 portable database design](phase_G_g1_design_draft.md#g11--what-the-coordinator-promises)

PostgreSQL is the Phase G behavioural verification scope. Phase H adds manual SQL Server pre-release verification to the automated PostgreSQL acceptance. Record versions, isolation, aliases and actual routing, independent connections or processes, lock acquisition and wait outcomes, marker visibility, committed rows, and the point at which the old attempt is barred. Show claimant and recovery winning in turn, concurrent replacements, alias mismatch, rollback or commit uncertainty, and stop and renewal while a write holds the gate. Check deadline predicates against the database clock. The external reviewer checks the protocol in G1 and the observed proof in G2–G3. [Database verification scope](../0_async_hardening-notes.md#database-verification-scope)

| Backend or arrangement | Proposed evidence requirement |
| --- | --- |
| PostgreSQL | Use one configured coordinator alias per deployment for coordinator state and guarded writes. Verify `default` and a named alias as separate deployment configurations, with mismatched routing rejected. Prove exclusion, post-wait marker visibility and durable fencing with separate connections on the selected isolation level. Include overlapping batches and lock timeouts. Record the backend and driver used. H repeats release acceptance on PostgreSQL. [Agreed B4 scope](phase_G_g1_design_draft.md#g11--what-the-coordinator-promises) |
| Other guarded-write configurations | Reject unsupported configurations explicitly. Any future support claim requires equivalent concurrency evidence. |
| Guarded application write routed away from the coordinator alias | Reject before that write and roll back any partial covered changes. Broker delivery can have its own alias or store and has separate receipt tests. |

Before product code starts, the user approves the supported backend and routing scope, transaction and recovery approach, unsupported-configuration behaviour, and the state representation. The reviewer records which database behaviours still require runtime proof. `select_for_update()` and the lock layout are design candidates.

#### G1 external review and approval

The reviewer accepted B1, B3 and B4 at design level at `528c81fa` and B2 at `3430a405`, with no remaining design blockers once the cascade clarifications were recorded. Revision `85d5d539` records the fresh discovery queries, relationship writers, collector comparison and cooperating-writer boundary. The user approved G1 on 5 December 2026. PostgreSQL runtime evidence remains part of G2–G3. [B2 cascade protocol](phase_G_g1_design_draft.md#cascading-deletes-b2) · [G1 proof matrix](phase_G_g1_design_draft.md#proof-required-before-adopting-the-design)

### G2 — Build and verify durable coordination

Make preparation and exact-owner release atomic across resource rows. Protect an execution and attempt against late submission responses, duplicate claims, expired admission, stale renewal, stale stop and old cleanup. Start from the [F6 transition map](../phase_F/phase_F_notes.md#f6-transition-evidence) and [F5-to-G test map](../phase_F/phase_F_notes.md#cache-compensation-inventory). Keep the store-free stop decisions and record the database-fixture equivalents. Test rollback of partial acquisition, replacement during lease loss, conflicting and disjoint operations, repeated or dynamic descendant coverage, and outcome admission racing operator closure. Keep reads observational.

Store trusted principal, manager and operation subject for PowerCRUD's access checks even during deferred submission. Preserve separate progress and stop permission checks, CSRF and exact execution/attempt targeting. Test owner, delegated grant, denied caller and stale execution over HTTP. In both template packs, verify queued cancellation losing first claim, accepted stop followed by rollback, an unrelated failure and a commit while Stop is pending. Inspect saved data and matching release alongside status. Exercise the Authors demo and the no-payload polling scenario using the database-backed path.

Retain and audit the explicit release override where proof is unavailable. Record the actor, time, reason, exact execution, attempt and resources, plus outstanding uncertainty. G3.2 covers reconciliation of stranded protection. Avoid repairing or deleting an entire resource's protections when only one owner's evidence can be resolved.

#### G2.1 Chunk 1 — Submission and access

The routed Authors bulk POST used an explicit database-backed manager and Django's normal commit callbacks. The progress URL used the same manager. A separate connection observed the committed pending row before promotion. The owner could poll without a Stop target and an unrelated caller received 404. A GET that crossed promotion returned the authorized execution status. The post-promotion checks also covered progress-only and Stop-only grants, CSRF and stale targets.

The PostgreSQL ORM broker received one signed delivery after commit, with the matching execution ID and two resources held under the recorded generation. Outer rollback and savepoint rollback produced no delivery or execution. The replica case used a separate Django connection through a test mirror alias of the same PostgreSQL database. The request completed an application read on that alias. The root route and foreign atomic block cases refused submission before creating any pending or execution state.

Fault injection covered definite refusal before preparation, an exception after the preparation transaction committed, definite refusal at the broker boundary, and acknowledgement loss after the real broker insert. Definite refusal left no delivery and released only unclaimed prepared ownership. A delivery with a lost acknowledgement retained ownership and admitted its first attempt through the worker entry points. The controlled PostgreSQL tests used separate connections to order first claim and queued rejection, cancellation and expiry. The first transition determined claim count and ownership. Manager reconciliation checked the database clock after obtaining the lock and released the zero-claim execution whose deadline had passed during lock contention.

These checks cover real HTTP requests and ORM broker operations, controlled database races and direct worker entry points. The separate worker and monitor retry proof remains in Chunk 2. The migration was applied by test database setup only.

Verified at `e44d521b` with PostgreSQL 16.15 and psycopg 3.3.6. The configured coordinator isolation was Read Committed on `default`. The focused commands ran sequentially in the Django container.

- `./runproj exec 'TASK_COORDINATOR_TEST_POSTGRES=1 ./runtests --pytest packages/django-task-coordinator/tests/coordinator_tests/test_database_execution.py packages/django-task-coordinator/tests/coordinator_tests/test_launch_delivery.py'` passed 27 tests.
- `./runproj exec ./runtests --pytest src/tests/test_bulk_view_mixin.py src/tests/test_async_polling.py src/tests/test_c5_bulk_reservations.py` passed 87 tests. The 10 routed cases also passed on a separate run that captured the server and driver versions in the test report.

#### G2.2 and G2.1 Chunk 2 — Write boundary, recovery, retry and completion

PowerCRUD's built-in bulk update opens the coordinator-owned write transaction around mutation inputs and writes. Its attempt gate and commit marker share that transaction. Final reporting runs after commit, and a reporting failure leaves the saved rows and successful outcome intact. The standalone guard uses the same protocol. The named-alias coverage uses two Django connections to one PostgreSQL test database.

The PostgreSQL checks cover rollback, inner savepoint rollback followed by outer commit, a failed commit reply after writes committed, and a recovery transaction that did not commit. The gate contention test verifies that Stop and renewal complete while the gate is held, that override retains ownership while the gate is busy, and that later recovery sees the commit. The disconnected-writer case uses the real manager reconciliation and force-cleanup entry points and checks that repeating an old override leaves the replacement generation intact.

Separate q2 worker processes and the real ORM monitor exercise one failed standalone attempt and a successful retry. A suppressed duplicate preserves the shared receipt. Monitor admission retains the resource generation, and the retry receives a fresh attempt and gate. Completion acknowledges the receipt and releases ownership. The monitor acknowledges a verified expired receipt after queued reconciliation and preserves an unclassifiable receipt. Duplicate completion keeps the callback claim at one even when the callback fails. External cleanup can be attempted independently.

| Phase F mechanism | Chunk 2 durable evidence |
| --- | --- |
| Attempt deadline, end, Stop and retry failure | `Attempt.lease_expires_at`, `ended_at`, `stopped_at` and attempt evidence for the Stop cause, receipt and prior failure. `Execution.retry_deadline` and the current-attempt pointer serialize retry admission and Stop. |
| Guarded commit and release handover | `AttemptGate.committed_at` and `barred_at`, verified effects on the attempt, exact resource generation and audited override on the execution. |
| Terminal result, publication, callback claim and external cleanup | Bounded canonical outcome and independent obligation fields on the execution. G3 covers interrupted obligation recovery and retention. |

The PowerCRUD run at `572c9b1f` passed 89 tests with `./runproj exec ./runtests --pytest src/tests/test_bulk_operation_mixin.py src/tests/test_c5_bulk_reservations.py src/tests/test_async_polling.py src/tests/test_async_compatibility.py`. The PostgreSQL coordinator run passed 34 tests with `./runproj exec 'TASK_COORDINATOR_TEST_POSTGRES=1 ./runtests --pytest packages/django-task-coordinator/tests/coordinator_tests/test_database_execution.py packages/django-task-coordinator/tests/coordinator_tests/test_launch_delivery.py'`. The suite uses Read Committed on the coordinator connection. The PowerCRUD named alias is a test mirror. The receipt proof is for the q2 ORM broker.

#### G2.3 Chunk 3 — Shared delete and relationship guards

Set `TASK_COORDINATOR_DATABASE_ALIAS` to opt the regular PowerCRUD manager and progress endpoint into database coordination. Install the coordinator tables on that alias. `TASK_COORDINATOR_PROTECTED_RELATIONSHIPS` maps the coordinator namespace to pairs of child model labels and concrete FK field names. Declare both through-model fields for protected many-to-many relationships. The guarded collector requires declarations for reachable `CASCADE` and `SET_NULL` edges, including empty edges, so it can stabilize discovery against inserts. The current guard supports FKs to primary keys and refuses custom cascade actions.

Use `RelationshipGuard.protect_changes` inside the same write transaction as a standalone FK or through-row mutation. The helper acquires the same parent resources as deletion. Ordinary form and bulk persistence overrides opt into the protected path only when they cooperate with that guard. Custom delete validation uses `before_protected_delete`. The guarded collector performs the actual mutation and preserves Django deletion signals. WriteGuard remains deployed according to the existing settings.

The Authors demo uses the regular database-backed factory. Tracking configurations are stored as mappings that the worker can reconstruct, and progress payloads are tied to the retained execution. The database-backed HTTP and q2 checks cover stale queued Stop, a running task with no progress payload, Stop-caused rollback, unrelated failure with Stop pending, and a commit after Stop is accepted.

The independent review packet consists of the Chunk 1 submission and access checks, the Chunk 2 write-boundary and q2 proof above, and the Chunk 3 tests below. Review should trace the shared resource key from reservation to ordinary POST, write and release, then compare the collector's verified target set to the mutations. For handover, check the commit marker and fence against both worker/recovery orders, then check old cleanup and audited override against the replacement generation. In the q2 evidence, distinguish the separate worker-process receipt proof in Chunk 2 from the actual worker and monitor entry points exercised in the Chunk 3 HTTP tests.

PostgreSQL 16.15 with psycopg 3.3.6 ran the database relationship tests on `default` at Read Committed. Barriers held the winning writer at its real POST save or at the collector after discovery. The competing connection attempted reservation, child creation, reparenting or through-row creation. A winning ordinary form or inline POST committed data that a later reservation could use. The opposite ordering was exercised by the existing database reservation conflict tests. The seed-row test held the first resource insert before commit and confirmed the second initializer failed promptly. After release, both callers converged on one resource row.

- The PowerCRUD server selections from `./runproj exec 'TASK_COORDINATOR_TEST_POSTGRES=1 ./runtests --pytest --suite all'` passed 1,235 main, 5 minimal-settings and 32 Bootstrap tests. The coordinator portion exposed two legacy cache fixtures that assumed SQLite. The corrected PostgreSQL rerun with `./runproj exec 'TASK_COORDINATOR_TEST_POSTGRES=1 ./runtests --pytest --suite coordinator'` passed all 210 tests at `c0d38c47`.
- `./runproj exec 'DJANGO_SETTINGS_MODULE=tests.settings ./runtests src/tests/playwright/test_async_progress.py'` passed eight DaisyUI browser tests. The same command with `tests.settings_bootstrap` passed eight Bootstrap browser tests. These checks used the existing browser assets.
- The database-specific pack tests passed 14 cases under each settings module using the same runner with `src/tests/test_database_relationship_guards.py`. They drive real HTTP requests, the q2 ORM broker, worker and monitor, and assert the resulting link rows, release and commit markers. Bulk M2M add, remove and replace each preserve all original links when a parent lock is held.

#### Independent G2 review follow-up

The reviewer accepted G2.1 and G2.3, accepted G2.2 subject to the rollback wording correction, and requested stronger B4 routing evidence and capability-based backend checks. The user approved those changes and a configuration error for undeclared custom form persistence. The four changes were pushed for re-review at `849eb0ff`.

The worker and status reader use `confirmed_rollback` only for calls that declare full rollback evidence. For other calls they report `covered_rollback` and preserve uncertainty about wider effects. Retry admission still uses the existing evidence rules. The B4 test routes application and coordinator reads to the test mirror, then checks that the mirror executes application queries and no coordinator-table queries. The named-writer test asserts that both the application update and the gate update execute on the configured writer.

The startup check reports invalid configurations with `task_coordinator.E001` or `task_coordinator.E002` and warns for supported, unverified backends with `task_coordinator.W001`. PostgreSQL remains the only behaviourally verified backend. The G5 removal gate, manual SQL Server run and H4 documentation requirements are recorded in the plans. Handling a lost connection after the guarded block is tracked under G3.2.

The full server run used `./runproj exec 'TASK_COORDINATOR_TEST_POSTGRES=1 ./runtests --pytest --suite all'`. It passed 225 coordinator, 1,243 main PowerCRUD, 5 minimal-settings and 32 Bootstrap tests. Backend startup tests use controlled connection settings. The PostgreSQL tests provide the behavioural evidence.

#### Independent G2 review closure

On 7 December 2026, the independent reviewer cleared all four follow-ups at `849eb0ff` and closed G2. The reviewer inspected the code and test changes. The suite results above come from the implementation run.

- **G3.2 — Standalone Stop reporting.** When Stop caused a covered rollback, report lifecycle status `stopped` and retain `outcome_unknown = True` if effects outside the guarded transaction remain unproved.
- **G3.1 — Startup checks in database-less builds.** Validate settings without a database connection. Honour Django's `databases` argument and evaluate connection-dependent features such as MySQL/MariaDB `nowait` support only when the alias is included. Report a warning when a connection failure prevents capability verification.
- **G3.1 — MySQL/MariaDB isolation hint.** The E002 hint must tell operators to set `OPTIONS['isolation_level'] = 'read committed'` explicitly. Django's implicit default does not satisfy the coordinator check.

### G3 — Set policy and prove recovery and replacement

#### Agreed G3 policy

| Policy | Default and effect |
| --- | --- |
| First claim | Allow one hour from database preparation. At expiry, bar first claim and release only matching reservations backed by consistent zero-claim evidence. |
| Signed delivery admission | Allow two hours from preparation. Bind the database-stamped deadline to the execution. Expiry bars new claims. A healthy admitted worker continues renewing and can finish within its q2 execution timeout. |
| Lease | Use two minutes, renewing every 40 seconds with a 108-second local monotonic cutoff. Derive renewal from one third of the lease and the cutoff from 90 percent of the lease. Lease loss starts recovery and leaves protection in place until safe release is established. |
| Retry | Allow two admitted attempts total for eligible ORM jobs. The retry window is 15 minutes from the first attempt's database-recorded end, capped by the signed delivery deadline. Keep q2 `max_attempts` at zero. The coordinator counts admitted starts. |
| Unresolved recovery | Close admission 15 minutes after the attempt enters unresolved recovery if it remains unresolved. Preserve held protection, evidence and obligations. Log the closure with the execution identifier and provide a coordinator management command that lists unresolved executions and their held resources. |
| Recovery pass | Run every five minutes by default, covering reconciliation, publication and eligible retirement. Provide a Django system check that warns when the required q2 schedule is missing or misconfigured and identifies how to install or correct it. |
| Publication | Publish immediately when possible. Recover pending publication on the next pass, including after resource release, from the saved outcome with its original visibility deadline. |
| Public result | Show result details for 24 hours from the database completion or closure timestamp. Keep the basic terminal status available after the details expire. |
| q2 execution timeout and redelivery | Keep the sample at 250 seconds for the worker timeout and 300 seconds for ORM receipt redelivery. Keep both values in `Q_CLUSTER`. Validate the cluster timing and each task's effective timeout where the broker provides timed redelivery. |
| Unverified brokers | Retain execution identity indefinitely for SQS, IronMQ, MongoDB and custom brokers. |

Expose queue wait, delivery window, lease, retry attempts, retry window, unresolved limit, recovery interval, `TERMINAL_RESULT_TTL`, `PROGRESS_TTL` and the two-second web resource-initialization wait as settings. Keep the existing progress lifetime of two hours. The web wait applies to the helper that initializes missing resource rows inside an open transaction. Resource row locks still fail promptly on contention. Validate the settings through Django's system checks, including positive durations, a usable lease, delivery window at least as long as queue wait plus retry window, and q2 retry strictly greater than the execution timeout for the ORM broker. Also validate effective per-task overrides at submission.

G3.1 tests each cross-setting check, including the lease and its derived renewal interval. Use controlled connection fixtures for the two G2 startup follow-ups. Verify settings-only checks with the alias omitted from `databases`, capability checks with it included, the warning on connection failure, and MySQL/MariaDB E002 guidance when explicit Read Committed is missing.

Deprecate `CONFLICT_TTL` as an alias for the queue-wait setting on the new database path. Use separate delivery, lease and retry settings. Remove `CLEANUP_GRACE_PERIOD` and `MAX_TASK_DURATION` from the new policy with explicit warnings when configured. Retain `PROGRESS_TTL` and `TERMINAL_RESULT_TTL` with their existing meanings. Preserve the semantics of in-flight legacy records through the Phase H drain. Record each replacement or removal in the [H4 documentation register](../0_async_hardening-notes.md#interim-stable-documentation-through-phase-g).

Use database time in the conditional statement that decides a cross-host expiry, claim or closure. Verify against PostgreSQL with deliberately fast and slow application clocks and cases near each deadline. Show an admitted worker renewing beyond the signed delivery deadline. Use pinned django-q2 1.11.1 with the real ORM broker and separate worker and monitor processes for receipt evidence.

#### G3.1 — Implementation and verification

Settings and startup checks were pushed at `f81c84e2`. Deadline enforcement, result visibility and the additive `0003_execution_closed_at` migration were committed at `31a0b44c`. The test runner applied the migration to its test databases. The dev sample does not install the coordinator app.

- `./runproj exec 'TASK_COORDINATOR_TEST_POSTGRES=1 ./runtests --pytest --suite all'` passed 232 coordinator, 1,243 main PowerCRUD, 5 minimal-settings and 32 Bootstrap tests. The main and minimal selections reported 24 and 2 skips respectively. The PostgreSQL coordinator timing tests ran on `default` at Read Committed. The existing named-alias regression ran in the server selection.
- The startup fixture suite passed 19 checks without live MySQL/MariaDB. It tested alias selection, connection failure, explicit isolation guidance, the delivery-window sum, lease minimum and q2 timeout ordering. A final targeted PostgreSQL check of `test_q2_timeout_override_is_rejected_before_reservation` passed and left no execution or held resource rows for the rejected launch.
- Submitter clocks shifted two hours in either direction produced the same queue and envelope intervals relative to database time. The signed q2 identity matched the retained deadline. Existing separate-connection expiry checks held the execution lock while the deadline passed and evaluated expiry after lock acquisition.
- With the real q2 ORM broker, a separate worker with its wall clock two hours fast held the callable at a file barrier. PostgreSQL recorded renewal of its six-second lease after the eight-second signed delivery window closed. The test then released the callable. The original attempt finished, the execution released its protection, and a separate real monitor acknowledged the receipt. A fast observer still saw a current result. After the test moved the saved visibility deadline into the past, a slow observer saw terminal status without result details. This was controlled delivery through the real broker, worker and monitor processes.

The external reviewer cleared G3.1 on 7 December 2026 after reviewing the diff through `5d48fa8f`. The reviewer found no blockers and did not run the suites. The follow-ups extend an omitted delivery-window default to cover queue wait plus retry time, preserve deprecation warnings alongside `W002`, and record pre-G3.1 lease behaviour in the [Phase H drain prerequisites](../0_async_hardening-notes.md#phase-h--validate-rehearse-and-release). An explicitly configured delivery window must still cover queue wait plus retry time.

The follow-up run passed all 20 database-check tests with `./runproj exec './runtests --pytest --suite coordinator packages/django-task-coordinator/tests/coordinator_tests/test_database_checks.py'`.

#### G3.2 — Exact-owner operator recovery

Run `manage.py list_unresolved_executions`, with `--namespace` when narrowing the inspection to one coordinator. The JSON lists the database alias, task key, execution, current attempt, recovery deadline, expected resource generation and the observed owners of held and initially reserved resource keys. Resource keys are the coordinator's stored identifiers. A missing attempt or mismatched generation requires investigation before any release.

- Match the listing to the current execution and attempt on the configured writable alias. Check the saved gate and attempt-end evidence, and establish that the old writer has exited or is durably fenced before ordinary release. Run the existing manager reconciliation for that namespace and verify the exact resource ownership was cleared.
- If ordinary evidence is insufficient and an override is authorised, use the existing `force_cleanup_task` operation on the matching closed execution with `release_despite_unknown_effects=True`, an identifiable `actor` and a nonblank reason. The database release path rechecks the exact current attempt and generation under locks. A busy gate, missing resources or changed ownership leaves protection in place. Inspect `release_override` for the actor, reason, IDs, generation, affected keys and remaining uncertainty. Verify that any replacement owner is still intact. Record the unresolved effects in the operator handoff.
- Unresolved closure bars claims and retries. A later matching commit marker can still admit a canonical outcome with its original visibility deadline and publication, callback and external-cleanup obligations. A proven covered rollback with matching attempt-end evidence records an outcome and external cleanup, with the callback skipped. Both preserve the unresolved closure reason and require exact-owner release. Preserve outcomes and obligations admitted before closure.

Implementation `ef5bdba9` adds nullable attempt recovery timestamps in migration `0004_attempt_unresolved_deadline`. The test runner applied it to its databases. The G3.2 behavioural cases used PostgreSQL on `default` at Read Committed.

- `./runproj exec 'TASK_COORDINATOR_TEST_POSTGRES=1 ./runtests --pytest --suite all'` passed 239 coordinator, 1,243 main PowerCRUD, 5 minimal-settings and 32 Bootstrap tests. The final focused run on the implementation tree passed 34 tests using `./runproj exec 'TASK_COORDINATOR_TEST_POSTGRES=1 ./runtests --pytest --suite coordinator packages/django-task-coordinator/tests/coordinator_tests/test_database_execution.py packages/django-task-coordinator/tests/coordinator_tests/test_launch_delivery.py::TestLaunchDelivery::test_database_retry_requires_real_monitor'`.
- The controlled worker-entry fault called the real PostgreSQL COMMIT before raising an error. The business row and attempt commit marker survived. The worker closed its connection, suppressed q2 result storage and left the ORM receipt in place. After lease expiry, reconciliation on a fresh connection fenced the attempt and released its exact ownership. A second controlled fault raised during post-guard attempt-end reporting and left the committed row available for recovery.
- A separate connection held the write gate across initial recovery and deadline closure. The coordinator warned, kept the resource owner and reported unknown effects. A matching end report after the gate was released allowed ordinary release without admitting a new outcome. Fast and slow application clocks did not move the closure deadline. Retry stayed eligible with a verified fenced failure and was blocked at the unresolved cutoff. The standalone Stop case rolled back its covered write and reported `stopped` with `outcome_unknown=True`.

#### G3.2 — External review follow-up

The independent re-review of `61c028dc..3139fb43` cleared B1 and D1 on 7 December 2026. G3.2 is closed. The reviewer passed all 36 database execution tests on PostgreSQL 16 at Read Committed and confirmed that the real lock-timeout probe now ends promptly. The re-review verified late outcome admission after automatic closure, preserved operator-closure rules and exact-owner release. Keep the compatibility fallback for development rows closed before automatic closure was explicitly tagged.

The reviewer ran 33 database execution tests on local PostgreSQL 16 at Read Committed and identified the clean-rollback `OperationalError` regression. The agreed follow-up distinguishes an error at guarded commit from an ordinary database error in the guarded body. Michael confirmed on 7 December 2026 that unresolved closure bars claims and retries while allowing matching proven outcomes and their obligations. The earlier no-outcome assertion after late settlement was superseded by that decision.

G3.3 acceptance must cover interruption, unresolved closure, late settlement and subsequent obligation recovery. Prove that a late confirmed commit resumes publication, at most one callback and cleanup, and that a late rollback resumes cleanup without invoking a callback.

The first G3.3 implementation step switches the dev sample to database-backed coordination. Register the coordinator app in the sample's Django settings, set the coordinator alias to `default`, configure explicit PostgreSQL Read Committed on that alias, and apply the coordinator migrations to the dev database. Use this configuration by default. Install the five-minute q2 schedule in the sample once the recovery pass is available, then verify a scheduled run. [G3.3 checklist](phase_G_plan.md#g3--set-deadlines-and-retention-and-verify-recovery-and-replacement)

The follow-up implementation is `03959b93`. The PostgreSQL focused run passed 36 tests. The full regression run (`./runproj exec 'TASK_COORDINATOR_TEST_POSTGRES=1 ./runtests --pytest --suite all'`) passed 243 coordinator, 1,243 main PowerCRUD, 5 minimal-settings and 32 Bootstrap tests. A separate PostgreSQL connection held a business row against the guarded worker's 200 ms lock timeout. The worker kept its usable connection, recorded the attempt end and retained the ORM receipt. q2's monitor opened retry. The late-settlement cases checked the unresolved audit reason, original commit-based visibility deadline, canonical outcomes and durable obligations, while the earlier admitted-outcome case preserved its result after a failed release and elapsed recovery deadline.

#### G3.3 — Dev sample and interrupted completion

The sample switched to database coordination in `f692a1b3`. The dev Django, q2 ORM broker and coordinator use PostgreSQL on `default` at Read Committed. Coordinator migrations `0001` through `0004` were applied. The database check reported three existing legacy timing warnings.

The completion pass finds released executions with unsettled outcomes. Publication keeps the saved expiry, a durable callback claim permits one attempt, and cleanup can resume an abandoned `running` state. The cleanup transaction takes the execution row lock without waiting and deletes only that task's display artifacts. Exact resource release remains part of attempt settlement.

| Interruption | Evidence recorded by the PostgreSQL tests |
| --- | --- |
| Lost guarded COMMIT reply, then interrupted outcome dispatch | A real COMMIT preserved the business row and gate marker. The suppressed worker preserved the ORM receipt. The lease and unresolved deadline elapsed, recovery preserved the closure reason, and late commit settlement saved the outcome before release. A controlled dispatch interruption left publication pending. A later pass published it with the marker-based deadline, called completion once and settled cleanup. |
| Publication and cleanup errors during q2 delivery | The real ORM worker admitted an outcome and released protection before the monitor ran. Controlled faults left publication and cleanup pending on the first monitor delivery. Duplicate monitor delivery settled both with the same expiry and the same single callback attempt. The verified receipt was acknowledged and a deliberately unclassifiable receipt was retained. |
| Process exit after callback claim | A separate real q2 monitor exited after the durable claim, before calling the callback. The duplicate result and reconciliation ran no callback, finished cleanup and left the matching receipt settled. |
| Cleanup after release and after expiry | A controlled fixture kept cleanup in the legacy `running` state, admitted a replacement with a new generation and expired the saved details. A separate connection held the execution row and reconciliation deferred. The next pass removed the old progress artifact, kept the details expired, ran no claimed callback and preserved the replacement generation. |
| Late rollback | A separate connection held the gate through unresolved closure. Matching attempt-end evidence arrived after release of the gate and admitted the rollback with its callback skipped. Cleanup settled on the next pass and preserved the closure reason. |

Recovery implementation `bc688cb6` passed the final focused PostgreSQL run with 38 tests. The full server regression run during implementation passed 244 coordinator, 1,243 main PowerCRUD, 5 minimal-settings and 32 Bootstrap tests. The final focused runs cover the process-exit and contention assertions and the schedule installer test added after the full run started.

- Full server suites used `./runproj exec 'TASK_COORDINATOR_TEST_POSTGRES=1 ./runtests --pytest --suite all'`.
- The final coordinator run used `./runproj exec 'TASK_COORDINATOR_TEST_POSTGRES=1 ./runtests --pytest --suite coordinator packages/django-task-coordinator/tests/coordinator_tests/test_database_execution.py packages/django-task-coordinator/tests/coordinator_tests/test_launch_delivery.py::TestLaunchDelivery::test_database_retry_requires_real_monitor'`.
- Schedule installation and existing cleanup entry point tests passed 17 cases with `./runproj exec './runtests --pytest src/sample/tests/test_recovery_schedule.py src/tests/test_powercrud_tasks_and_utils.py'`.
- After the server tests, `./runproj exec './runtests --playwright src/tests/playwright/test_async_progress.py'` passed all eight daisyUI cases. The same selection with `DJANGO_SETTINGS_MODULE=tests.settings_bootstrap` passed all eight on repeat. The first Bootstrap run passed seven and timed out waiting for the saved-job dialog heading. That test passed in isolation on baseline `f692a1b3`. The trigger for the first failure remains unconfirmed.

Schedule implementation `bbfb1c2b` was installed with `./runproj exec 'python src/manage.py install_recovery_schedule && python src/manage.py check --database default'`. Dev schedule row 1 is a five-minute unlimited repeat on the default cluster. After restarting `powercrud_q2_dev`, a controlled fixture created through the normal attempt, admission and release functions left execution `de179229e5644736a74d0dc86e94c88b` with publication and cleanup pending, a pending progress key and an uncleaned dashboard row.

The scheduler advanced `next_run` from 07:08:57 to 07:13:57 AEDT on 7 December 2026. q2 saved a successful result at 07:09:02 for scheduled task `e6059601f6544a4b92057da624c82bb1`. The worker published the outcome, claimed completion and settled cleanup. The result expiry remained 07:04:49 AEDT on 8 December. The dashboard row showed success and was marked cleaned, and the progress key was absent. The dev connection reported `read committed`.

#### G3.3 — Independent review follow-up

The independent reviewer cleared G3.3 without blockers at `7f14e761`. On PostgreSQL 16 at Read Committed, the reviewer reported 239 coordinator passes, two skips and three child-process delivery failures. The same failures reproduced at `3139fb43` in the review environment. The reviewer did not establish their cause, run the PowerCRUD or browser suites, or reproduce the batching timings.

- **N1 and N4.** Treat recognized NOWAIT lock collisions as deferred completion. The ORM query is shared. Driver diagnostic handling covers PostgreSQL, MySQL/MariaDB, Oracle and SQL Server, with live contention tested on PostgreSQL and driver shapes tested with fixtures. Keep unrelated database failures visible and log a callback failure independently of cleanup. For an execution already released when the pass starts, the summary reports advanced and settled completion as cleaned, contention as uncertain and a no-op as skipped. If the pass releases resources and then defers completion, the key can appear in both `cleaned` for the release and `uncertain` for outstanding completion.
- **N2 and N3.** Required external cleanup can repeat and runs under the execution row lock. The H4 register covers idempotence, database-check invocation, and namespace-specific scheduling. The sample installer is for the default recovery entry point.
- **N5.** The late-rollback test now exercises the current automatic-closure marker. It checks claim and retry after settlement. Keep the legacy closure compatibility rule until its planned removal.
- **F1.** Recovery records unexpected per-task exceptions in the failed summary and continues. A persistently failing obligation remains pending for a later pass. Carry repeated failure visibility into operator guidance and keep the durable evidence available for investigation.
- **F2.** Carry the cleanup and schedule notes into H4 alongside the existing late-rollback audited override and PowerCRUD's unresolved-outcome wording.
- **Browser evidence.** The initial Bootstrap dialog timeout did not reproduce on the full eight-case rerun. The same test passed in isolation on the baseline. The trigger for the initial timeout remains unconfirmed.

The follow-up passed all 245 coordinator tests with `./runproj exec 'TASK_COORDINATOR_TEST_POSTGRES=1 ./runtests --pytest --suite coordinator'`, including the three q2 child-process tests that failed in the review environment. Independent PostgreSQL connections exercised a busy row in both monitor dispatch and reconciliation. A second probe held the row after the callback claim committed, raised during the callback, and verified that the failure was logged separately while cleanup deferred and later finished. Late commit and late rollback both kept claim and retry barred after settlement.

The external re-review cleared N1 and N4 and confirmed N5 without blockers. The reviewer distinguished a live PostgreSQL NOWAIT collision from a deadlock and division by zero. Callback failures are intentionally log-only. The durable claim records the single allowed attempt, and cleanup can settle independently of its result. The SQL Server diagnostic still needs live verification in Phase H.

The final focused run passed 39 tests with `./runproj exec 'TASK_COORDINATOR_TEST_POSTGRES=1 ./runtests --pytest --suite coordinator packages/django-task-coordinator/tests/coordinator_tests/test_database_execution.py'`. The release-then-defer test checks both summary entries on the same pass. Diagnostic fixtures verify that MySQL deadlock 1213 and SQL Server deadlock 1205 remain failures.

#### Agreed retirement policy

Task keys are single-use within their coordinator namespace. After public result expiry, compact an eligible execution to a permanent marker containing the scoped task key, immutable execution ID and basic terminal status. Reserve the same key atomically through retirement. Retain full identity for brokers whose retirement checks have no supporting evidence.

Require established finality, settled submission, release of matching protection and settlement of outstanding obligations before compaction. For ORM, verify under the retirement lock that the execution has no remaining matching broker row and prove the case where an already-dequeued copy survives acknowledgement of the shared row. Also prove that an in-flight enqueue prevents early retirement. For Redis, prove safe handling of an expired message that was still queued before dequeue. Preserve claim evidence for workers lost after admission until their attempts are resolved.

In the claim path, check the marker against the signed delivery's namespace, task key and execution ID before classifying a missing execution as unclassifiable. Treat a matching delivery as final and apply safe broker-specific disposition. For ORM, acknowledge only a verified matching receipt if a row still exists. If the row is already gone, discard the copy. Redis supplies no acknowledgement token, so discard the already-dequeued copy. A retired delivery must invoke neither the callable, callback nor cleanup. Exercise late and already-dequeued copies after retirement for both real brokers with separate worker and monitor processes. Also cover active or possibly active shared receipts, mismatched and unclassifiable deliveries, and optional result caching disabled or unavailable. Record receipt dispositions and counts requiring operator intervention. Public result expiry and envelope expiry are independent of safe receipt acknowledgement.

Retire tasks only when durable evidence excludes live admitted attempts and pending protection that would make retirement unsafe. Test live and final tasks with absent or stale progress keys. A known identity missing expected reservation evidence is an inconsistency. Block retirement and record the evidence for operator investigation. For legacy work, document the drain checks for queued, running, retryable and unacknowledged receipts and interrupted cleanup before removing readers from the release path. H rehearses and executes that drain. Use exact-owner recovery for stranded protection and record the old writer's exit or fence proof before ordinary release.

| Obligation | Expected recovery and recorded evidence |
| --- | --- |
| Outcome publication | Interrupt after canonical outcome admission. Recover public status from the durable outcome without rerunning the job or extending the original visibility deadline. Record the repeated publication result and prove that force-close and late evidence follow T8–T12. |
| Completion callback | Preserve a durable claim for at most one callback attempt. Inject interruption after claim and duplicate delivery. Record callback counts. An interruption after claim can leave the callback undone. Any retry contract requires separate user agreement on idempotency and failure semantics. |
| Resource release and external cleanup | Release matching resource ownership atomically when safe. Interrupt after release, resume external work, and verify replacement ownership, dashboard state, display artifact cleanup and independent callback count. Record the durable obligation and how recoverable cleanup steps are repeated safely. |

Keep WriteGuard until replacement protection is demonstrated and reviewed. Consolidation is eligible only when the replacement covers the same resources and write aliases for managed and single-record workflows, resolves the stale-worker cases and preserves exact-owner cleanup. The user approves the disposition after G3.5.

#### G3.4 — Retirement and late delivery evidence

Implementation `a15c7b29` compacts an execution in place on the configured coordinator database. The unique namespace and task key, immutable execution ID, and basic terminal status survive. The same transaction removes the settled attempts and fences and clears the full execution data. There is no schema migration. Recovery defers on unresolved effects, unsettled submission, failed broker reads, outstanding obligations, or contradictory evidence. Pre-G3.4 rows lack the new route and publisher evidence and retain full identity. SQS, IronMQ, MongoDB, custom brokers and synchronous work also retain full identity. Operators can use the existing cleanup summary and logs to locate blocked executions.

The controlled delivery tests used PostgreSQL at Read Committed, the real q2 brokers and separate worker and monitor processes for late copies. The Redis tests used a unique queue on the Compose Redis service and removed it on exit. The tests moved the stored deadlines into the past to exercise expiry without waiting through the public result window.

| Case | Durable evidence and receipt disposition |
| --- | --- |
| ORM publisher held before insert and after insert | A separate publisher connection paused on both sides of the real ORM write. Recovery closed the expired execution and still reported unsettled submission with zero rows before insert and one after insert. After the publisher returned, the remaining receipt blocked retirement. |
| ORM locked row and already-dequeued copy | A real dequeue locked the row. With expired visibility and stale display progress, recovery retained the full record while the row existed. The verified final worker removed that row before handing a receipt-free suppressed result to the monitor. Recovery compacted the execution, and another delivery of the held copy found the marker. The monitor saved no q2 result and admission count stayed zero. |
| Verified and mismatched ORM receipts after compaction | A matching signed package inserted again was removed by the late worker. A receipt for another signed execution remained in the broker after worker and monitor exit. That mismatch was the one operator-investigation case injected in the retirement delivery test. The existing retry test separately demonstrates shared receipt retention before monitor admission and the missing-record case. |
| Redis queued and already-dequeued cases | With the message still queued, retirement left queue length one. With the message already dequeued, queue length stayed zero through retirement. Both signed packages went through a worker and a monitor using the real Redis broker route. The monitor's optional result-cache write was faulted for these deliveries. Neither case admitted an attempt, saved a q2 result, invoked completion, or reran cleanup. A separate worker was stopped at its admitted callable barrier. Redis was empty after dequeue, and recovery retained the attempt without end evidence. |
| Settled execution with two attempts | The completed ORM retry retained both attempts while public details remained visible. After expiry, unfinished publication, callback and cleanup each blocked compaction. Removing the recorded initial reservation set also blocked compaction. A fault after attempt and gate deletion but before the marker write rolled back both deletions. After restoring the evidence and removing the fault, recovery compacted the execution to basic success status. |

The retired key was rejected on a new submission in the same namespace and accepted in an independent namespace. Real late ORM and Redis copies made no additional callable, callback, or cleanup calls. Basic terminal status remained available through the coordinator API.

At `a15c7b29`, all 248 coordinator tests passed with `./runproj exec 'TASK_COORDINATOR_TEST_POSTGRES=1 ./runtests --pytest --suite coordinator'`. A subsequent PowerCRUD selection passed all 92 tests with `./runproj exec './runtests --pytest src/tests/test_async_polling.py src/tests/test_c5_bulk_reservations.py src/tests/test_bulk_view_mixin.py'`. The final focused rerun passed all three selected tests in `test_launch_delivery.py` through the same PostgreSQL coordinator runner. The selection was `test_retirement_defers_until_orm_submitter_returns`, `test_retirement_orders_real_broker_receipts_and_late_worker_copies`, and `test_database_retry_requires_real_monitor`.

H3 owns the maintenance-window drain and rollback rehearsal. The [Phase H checklist and H4 register](../0_async_hardening-notes.md#phase-h--validate-rehearse-and-release) record how to account for queued, running, retryable, unacknowledged and already-dequeued legacy work, interrupted cleanup, and stranded protection before removing a legacy reader.

The external reviewer cleared G3.4 without blockers. A failed retirement discovery now appears in `failed["__retirement_discovery__"]` and the pass returns its existing summary. An ORM package inspection error identifies the receipt and defers retirement on the affected queue when receipt absence cannot be proved. The receipt remains available for investigation.

### G4 — Measure resource and query costs

Measure retirement separately on each recovery pass. Discovery issues one namespace-scoped query for closed supported executions, including candidates whose visibility deadline is still in the future. Each candidate incurs an attempt lookup, gate locks where present, and an execution lock and deadline read. Each ORM candidate reaching receipt verification can scan and decode the entire recorded queue, so the worst-case payload work is the sum of queue depths across those candidates. Record discovered and due counts, broker rows inspected, queries by alias, elapsed time and lock hold time for empty, mixed and backlogged queues. Compare passes with no retirement, deferrals and successful compactions. This is a code-path cost estimate pending G4 measurements.

Use comparable datasets and settings for the pinned baseline and the candidate. Include small and large batches, disjoint and overlapping resources, mixed resource types, dynamic descendants, retries, stop and reconciliation. Include checkpoints at ordinary rows and at final commit. F6 counted two logical reservation reads per ordinary row and two plus one per reserved resource at the final checkpoint, with renewal and guard work additional. Measure actual queries and elapsed time rather than assuming logical reads correspond to database calls.

Record commits, backend and alias, isolation, broker and cache setup, data size, batch boundaries, query counts and timings, lock waits and timeouts, and connection usage during job, heartbeat and reconciliation. Check backend parameter limits and transaction-wide atomicity when batching. Measure connection lifetime across long-lived workers, connection failure and reconnection. Record the effect of each material change and re-run ordering, ownership and rollback tests when it changes checkpoint, lock or transaction behaviour.

#### Bulk many-to-many preparation

Implementation `df704bed` reads existing links in groups of 500 source rows and protects deduplicated targets in deterministic groups of 500. The existing transaction covers all groups and all application writes. The sample Authors → Genres workload exercises shared target resources, existing links and Authors without links. The fast path is model-independent and also accepts scalar changes in the same edit. The separate FK batching change is recorded below. Mixed FK/M2M edits retain the per-record path.

The benchmark uses three real q2 worker/monitor deliveries per case on PostgreSQL at Read Committed with the ORM broker and a file cache. It resets the links before every run and suppresses only the sample's intentional 100 ms delay inside each Author save. Measurements count statements on the worker connection and separate time to the first completed save from total worker time. Baseline `3686375a` and the candidate ran in separate test databases and caches on the same dev PostgreSQL host. Treat elapsed times as local comparisons because runs overlapped. The sample's benchmark settings did not enable WriteGuard.

The benchmark ran through `./runproj exec` with `POWERCRUD_MEASURE_PREPARATION=1 PYTEST_ADDOPTS=-s ./runtests --pytest src/tests/test_bulk_preparation_cost.py` before the temporary harness was removed. The focused relationship-guard and sample lifecycle selection passed 54 tests, including add/remove/replace contention, a conflict in the second target batch of a 501-Author edit, and an independently committed Stop during either preparation or writes.

| Authors | Coordination and implementation | First save (s) | Total worker (s) | Statements before first save | Relationship protection statements | Existing link reads |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 10 | Database baseline | 0.200 | 0.476 | 349 | 289 | 10 |
| 10 | Database batched | 0.067 | 0.309 | 91 | 31 | 1 |
| 200 | Database baseline | 3.883 | 8.650 | 5,669 | 5,609 | 200 |
| 200 | Database batched | 0.092 | 4.992 | 91 | 31 | 1 |
| 990 | Database baseline | 33.122 | 76.140 | 27,789 | 27,729 | 990 |
| 990 | Database batched | 0.236 | 43.111 | 98 | 38 | 2 |

#### Bulk foreign-key preparation

Implementation `3ac9b7fc` batches snapshots and locked re-reads of selected rows and deduplicates the old and new parent resources. It preserves the source reservation, the comparison after row locking and the single write transaction. Mixed FK/M2M edits retain the per-record path. The 61-test PostgreSQL relationship and sample lifecycle selection passed, including independent reparenting before the locked re-read, a busy source, protected old and new parents, clearing a nullable FK, and confirmed Stop during preparation or writing.

The temporary benchmark used the Books bulk-edit POST and three q2 worker/monitor deliveries per size on PostgreSQL `default` at Read Committed. It scoped a no-op sleep to `sample.models.time` and selected the built-in bulk backend for the test only. The demo's custom backend is rejected by the guarded write path. The fixture used unique Book titles and ISBNs, five original Authors, one destination Author and no Genre links. It reset the original Author IDs before each repetition. Baseline was `df704bed`; the batched run used `3ac9b7fc`. Runs overlapped on the same server with separate test databases and caches.

| Books | FK preparation | First save (s) | Total worker (s) | Statements before first save | FK protection statements | FK source reads |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 10 | Baseline | 0.211 | 0.980 | 381 | 229 | 20 |
| 10 | Batched | 0.146 | 1.023 | 192 | 40 | 2 |
| 200 | Baseline | 2.558 | 22.504 | 4,561 | 4,409 | 400 |
| 200 | Batched | 0.195 | 21.840 | 192 | 40 | 2 |
| 990 | Baseline | 30.584 | — | 21,941 | 21,789 | 1,980 |
| 990 | Batched | 0.486 | — | 208 | 56 | 4 |

At 990 Books the benchmark rolled back immediately after the first save in each repetition, as requested. It verified that no Book retained the proposed Author. Time to the first save fell about 63-fold and preparation statements fell 99.7%. The small and medium runs completed normally. No full-job median is reported for 990 Books.

The correctness run selected `src/tests/test_database_relationship_guards.py` and `src/sample/tests/test_async_samples.py` using `./runproj exec` and `runtests --pytest` with an isolated PostgreSQL test database and file cache. The benchmark was selected explicitly with `runtests --pytest src/tests/bench_fk_preparation.py` before the temporary harness was removed.

### G5 — Close the F6 inventory and verify removal

Use the evidence map below with the [canonical F6 inventory](../phase_F/phase_F_notes.md#cache-compensation-inventory). At closeout, enter a disposition, justification, replacement code, evidence and user approval for each row. The mapping is preliminary and records no approvals.

| F6 mechanism | Planned disposition and evidence |
| --- | --- |
| Pending acquisition journal and internal release steps | G2.1 and G3.3 replace internal cache compensation with atomic acquisition and release. Preserve external cleanup separately. |
| Registries, cache CAS and DatabaseCache raw SQL | G2.1 replaces them with conditional database operations and queries. Show concurrent members survive unrelated changes. |
| Handover markers, including orphaned markers | G2.2–G2.3 and G3.2–G3.5 prove durable write exclusion and exact-owner recovery. |
| Identity loss after cache loss | G3.4 proves durable receipt classification with missing cache and safe handling of genuinely unclassifiable deliveries. |
| Cache-capacity validation | G5.2–G5.3 removes coordination validation and checks any display-only settings separately. |
| Permanent retirement keys and legacy readers | G3.4 proves retention and safe retirement. G5.3 records reader removal and the H drain dependency. |
| Execution ownership and deferred-submission authorisation | G2.1 and G5.2 prove access based on durable identity and trusted grants even before delivery. |
| Per-row stop checkpoint | G2.2 and G4 compare costs and preserve stop and ownership ordering. |
| Lifecycle decisions over reservation fields | G1.3 and G2.1–G2.2 map the evidence needed by T1–T13 and preserve the pure tests and database-fixture equivalents. |
| Terminal evidence and publication | G2.2 and G3.3 prove admission against force-close and independent result publication recovery. |
| Dispatch claim | G3.3 proves a durable claim and at most one callback attempt. |
| External cleanup | G3.3 proves recovery after atomic release without changing replacement ownership. |
| Submission and worker-start markers | G2.1 proves late submission responses cannot clobber an admitted or newer execution. |
| Progress key as a retirement guard | G3.4 proves missing and stale display cache have no authority and durable inconsistencies block retirement. |
| Cross-host wall-clock deadlines | G3.1 proves database-clock conditional decisions and conservative local monotonic cutoffs. |
| Legacy resource and active keys | G3.4 and G5.3 document the drain prerequisite, including interrupted cleanup, and verify absence of legacy readers on the release path. |
| q2 result and callable envelope | G3.1, G3.3 and G3.4 verify deadline enforcement, outcome recovery and real receipt safety with the optional result cache disabled or unavailable. Record retained q2 coupling and any optional retrieval use. |

Publish the comparison at named commits against F6's **5,491 lines in 21 coordinator Python files**, **29 reservation fields**, and **17 first-party correctness key families**, plus the separately tracked q2 result cache. Follow the [F6 counting rules](../phase_F/phase_F_notes.md#reproducible-f6-baseline), report other record counts and moved responsibilities, and pair the source counts with G4 workload results. Audit all correctness paths from launch and access to retirement. Run cache absent or unavailable, evicted and stale-cache scenarios, including deferred authorisation and polling without progress, and confirm that failures or stale values affect only optional display or retrieval. Keep observational polling free of lifecycle writes. Verify the final tree has no cache-backed coordination fallback, with any exception explicitly approved and justified by the user.

## Recommended implementation sequence

| Chunk | Work and dependencies | Evidence required to advance |
| --- | --- | --- |
| 1. Agree the protocol | G1.1–G1.3. Start with the routed write and recovery boundary. | Reviewer findings and user approval of the gate, state and support scope, with backend proof cases identified. |
| 2. Build the database store and prove write safety | G2.1–G2.3 after G1. Keep existing safeguards while proving replacements. | Database-fixture lifecycle results and separate-connection write/recovery races on the agreed backends. Show atomic acquisition, safe replacement, no stale commits after fencing, and cross-path exclusion. |
| 3. Prove deadlines, delivery and recovery | G3.1 timing and configuration, G3.2 worker failure and operator recovery, G3.3 interrupted completion and scheduled recovery, G3.4 retirement and late delivery, then G3.5 acceptance and WriteGuard review. | Clock and retirement tests, real broker receipt and single-use key runs, and separate outcome publication, callback and cleanup fault results. Reviewer records the replacement proof and the user approves the guard disposition. |
| 4. Measure and tune | G4.1–G4.2 after the recovery path is complete. Capture comparable baseline runs before changing the measured paths. | Costs recorded on the agreed backends, material limits addressed and affected correctness cases rerun. If retirement changes a measured path, repeat that measurement on the final tree. |
| 5. Retire cache coordination and close | G5.1–G5.3 after the safety and cost evidence. Verify the final candidate after removing fallback and applying the approved guard disposition. | Approved disposition for every inventory row, published comparison, and cache-independent correctness and authorisation. Record the drain prerequisites for H. |

For each verification run, record the commit, backend and isolation, route and connection arrangement, test or workload invocation, expected and observed result, and evidence link. Identify controlled concurrency and fault tests, real separate-worker/q2 tests and browser checks in the evidence record. Production rehearsal and release evidence go in Phase H.
