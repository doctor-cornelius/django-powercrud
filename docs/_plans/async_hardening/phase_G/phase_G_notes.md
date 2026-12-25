# Phase G — Design and verification notes

- Chunks budget every fixed ownership bind, including both null values on release. The transaction, lock ordering, full-set validation and final gate query stay in place. The corrected chunking tests passed before the final pass. [Chunking evidence and mixed design note](phase_G_g4_results.md)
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

PostgreSQL is the only automated test environment in Phase G. The design applies to any backend passing the capability checks. Phase H adds manual SQL Server pre-release verification to the automated PostgreSQL acceptance. Record versions, isolation, aliases and actual routing, independent connections or processes, lock acquisition and wait outcomes, marker visibility, committed rows, and the point at which the old attempt is barred. Show claimant and recovery winning in turn, concurrent replacements, alias mismatch, rollback or commit uncertainty, and stop and renewal while a write holds the gate. Check deadline predicates against the database clock. The external reviewer checks the protocol in G1 and the observed proof in G2–G3. [Database verification scope](../0_async_hardening-notes.md#database-verification-scope)

| Backend or arrangement | Proposed evidence requirement |
| --- | --- |
| Any backend passing the capability checks (evidence recorded so far: PostgreSQL) | Use one configured coordinator alias per deployment for coordinator state and guarded writes. Verify `default` and a named alias as separate deployment configurations, with mismatched routing rejected. Prove exclusion, post-wait marker visibility and durable fencing with separate connections on the selected isolation level. Include overlapping batches and lock timeouts. Record the backend and driver used. H repeats release acceptance on PostgreSQL. [Agreed B4 scope](phase_G_g1_design_draft.md#g11--what-the-coordinator-promises) |
| Configurations failing the capability, isolation or alias rules | Reject explicitly. |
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

The startup check reports invalid configurations with `task_coordinator.E001` or `task_coordinator.E002` and warns for supported, unverified backends with `task_coordinator.W001`. PostgreSQL remains the only behaviourally verified backend. SQL Server is next, in the Phase H manual run. The G5 removal gate, manual SQL Server run and H4 documentation requirements are recorded in the plans. Handling a lost connection after the guarded block is tracked under G3.2.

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

G3.5 records the replacement evidence and Michael's approved disposition. G5.3 removes WriteGuard with the legacy cache path.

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

#### G3.5 — Acceptance and WriteGuard review

Acceptance starts at `580aac95`. The PowerCRUD relationship fixture checks the running Django app registry for the absence of `task_coordinator.write_guard` and reads the live PostgreSQL transaction isolation setting. The standalone coordinator suite likewise omits WriteGuard from its installed apps and configures PostgreSQL at Read Committed. Keep the legacy WriteGuard tests as comparison evidence.

| Configuration or boundary | Replacement evidence for review |
| --- | --- |
| PowerCRUD managed bulk and ordinary writes, one writer alias | `src/tests/test_database_relationship_guards.py` exercises cooperating form, inline, delete, bulk FK and M2M, and declared cascade and SET_NULL paths. Ordinary-writer-first tests hold the real POST at save or delete discovery. The opposing order holds the coordinator reservation or parent resource before the competing write. Check initial and discovered resources, old and new FK parents, shared through rows, and that refused work leaves business rows intact. |
| Router and declaration boundaries | `test_database_coordinator_bypasses_read_router` checks for application reads and absence of coordinator-table SQL on the mirror. `test_database_coordinator_runs_builtin_bulk_update` covers the default and named writer and checks application and gate writes on that writer. The mirror is a second connection to the same PostgreSQL test database. The routing and relationship suites exercise mismatched aliases and undeclared writes before mutation. |
| Standalone cooperating jobs and recovery | `test_database_execution.py` and `test_launch_delivery.py` cover attempt gating, worker-first and recovery-first ordering, rollback and a lost commit reply, retry, exact-owner release and override. Review the G2 committed rows and fences alongside the G3.2 unresolved closure and late evidence. Complement these with the shared standalone relationship guard checks for competing FK and through-table changes. |
| Cache-backed guarded handover | The cache path still acquires WriteGuard when guarded handover is configured. Its guarded-handover tests are comparison evidence. Retain WriteGuard for this configuration. |
| Direct ORM and undeclared custom writers, cross-alias effects, other databases | The protocol covers cooperating writes on the coordinator write alias. Direct writes that bypass it and wider effects cannot inherit that guarantee. Keep unverified configurations out of the consolidation scope. SQL Server live verification remains in Phase H. |

| G3 acceptance area | Evidence to review |
| --- | --- |
| G3.1 timing | PostgreSQL database-time checks with skewed application clocks and real ORM admission before envelope expiry followed by renewal and completion after expiry. |
| G3.2 unresolved recovery | Busy gate, lost commit reply, Stop and retry ordering, late commit and rollback evidence, and exact-owner override. |
| G3.3 completion and schedule | Interrupted publication, callback claim and cleanup after resource release. The recorded five-minute dev schedule and its q2 worker run are historical live evidence. The acceptance schedule test verifies installation and checks. |
| G3.4 retirement and delivery | Real ORM enqueue barriers and receipt disposition, real Redis queued and held deliveries, an admitted worker lost after dequeue, single-use keys, and recovery from interrupted compaction. |

The external reviewer found no blockers, and Michael approved the WriteGuard disposition. Database-backed coordination uses Resource rows, RelationshipGuard, the attempt gate and the commit marker on any supported backend. The reviewer verified the protocol on PostgreSQL 16 at Read Committed. SQL Server verification is scheduled for the manual Phase H run. Retain WriteGuard only for cache-backed guarded handover until G5.3 removes that path. When an ordinary writer holds the resource first, NOWAIT refuses the managed job immediately. G3.5 is complete.

Server acceptance through `./runproj exec 'TASK_COORDINATOR_TEST_POSTGRES=1 ./runtests --pytest --suite all'` completed successfully. The main PowerCRUD selection contained 1,278 tests, the Bootstrap server selection passed 32, and the PostgreSQL coordinator suite passed all 248. The separate portable run through `./runproj exec './runtests --pytest --suite coordinator'` passed 227 with 21 backend-specific skips. The focused `./runtests --pytest src/tests/test_database_relationship_guards.py` runs under `tests.settings` and `tests.settings_bootstrap` passed 23 each with the live isolation and WriteGuard assertions.

The focused browser runs used `./runtests --playwright src/tests/playwright/test_async_progress.py` through the same container under both settings modules. Each pack passed all nine tests. This runner mode rebuilt assets and produced no tracked asset changes.

Until G5.3, database-backed launch and worker paths bypass the legacy table check and write permits even if the WriteGuard app is registered. The PostgreSQL follow-up passed all 77 tests in `src/tests/test_c5_bulk_reservations.py` and `src/tests/test_bulk_view_mixin.py` through `./runproj exec` and `runtests`. The named-writer and default-writer cases simulated the legacy app being registered without its table and still verified managed writes and ordinary-write exclusion.

### G4 — Measure resource and query costs

The fresh baseline, candidate, and tuning measurements are recorded in the [G4 workload results](phase_G_g4_results.md).

#### G4.1 review outcome and G4.2 working rules

The external reviewer accepted G4.1 at `913de3b9` without blockers. Independent lock waits and overlapping active bulk jobs were unmeasured deviations from the G4.1 plan. Michael's separate acceptance of those deviations is pending.

- The provisional worker-time target is within 1.5× F6 for scalar, FK and M2M edits, with a 2× ceiling. The mixed FK/M2M ceiling is 2×. Revisit the targets with the reviewer after attribution. Mixed batching remains in scope after the shared per-row work and scalar-only preparation.
- Keep one job and one all-or-nothing transaction. Plan internal statement chunks around 500, allowing for fixed parameters and actual statement shape. PowerCRUD owns `BULK_MAX_SELECTED_RECORDS`. Its supported size is 1,000 selected records. The G4 performance fixtures reached 990. Above 1,000 is untested. A coordinator-level resource limit is an open decision. Keep backend names in evidence and test-scope wording.
- Documentation and test-only instrumentation are delegated. The reviewer gets one round to agree on removing the duplicate exact check at existing checkpoint sites with the commit gate unchanged, scalar-only lock reuse, and internal statement chunking. Scalar reuse applies only to primary keys in the set locked by `bulk_write_transaction` before queryset iteration. Keep the per-instance alias check and use the per-row lock for any other primary key.
- Michael must approve any change to checkpoint frequency, final gate reads, snapshot boundaries, progress checks, public coordinator setting or refusal, or job splitting. If a safety issue remains disputed after one reply each, give Michael the two positions in short paragraphs for a decision.
- G4.2 product changes stay gated on the reviewer accepting Task A and the applicable decisions above. [Attribution, parameter bounds and options](phase_G_g4_results.md)

##### Decisions following the attribution review

- The reviewer accepted Tasks A–D without blockers. Michael accepted the unmeasured lock waits and overlapping active jobs for G4.1. Capture lock waits in final G4.2 verification if the measurement is inexpensive.
- The reviewer withdrew the local-only lease-check proposal. Michael authorized assessment of throttling or coalescing while retaining exact checks on published updates and preserving final progress. The sample stays intact. The comparison suppresses child display updates in the benchmark harness only. Changing progress behavior still requires Michael's approval.
- Keep the 1.5× target and 2× ceiling provisional until the one-update-per-row comparison is reviewed. Use internal statement chunks of about 500 with documented caller responsibility, one job and one rollback boundary. Michael chose to leave the coordinator without a resource ceiling for now and revisit that decision before public release. Chunking implementation is pending Michael's approval and reviewer agreement on its design.
- Duplicate write-check removal has conditional reviewer agreement. Propose a checkpoint-specific exact check at each existing site. Keep `DatabaseLeaseReservations.owns()` returning true after `StopRequested` and leave the final commit gate unchanged. Provide before and after statement counts before calling the change verified. Any snapshot or frequency change still needs Michael's approval.
- Scalar lock reuse has conditional reviewer agreement. Reuse only for PKs recorded in the batch lock before queryset iteration and keep the per-instance alias check and per-row fallback. Verify a PK appearing after selection, an alias mismatch, Stop during preparation, and full rollback after a later write failure.
- Michael authorized the uninstrumented row-only baseline, then cadence, duplicate checkpoint removal, scalar lock reuse, and internal statement chunking in that order. The baseline must be recorded before cadence begins. Each change requires its own reviewed checkpoint, serial timing and tagged runs, and PostgreSQL lifecycle verification. Cadence applies to intermediate row reports only. Publish the first and final reports synchronously and use a monotonic comparison with no deferred callback. Stop for Michael if a change would move the agreed observation boundary, checkpoint frequency, or final gate reads. Mixed FK/M2M work is a design note after the four changes. Preserve current M2M reread behavior in that first design.
- The reviewer accepted the baseline and cadence evidence. The 0.88× FK result at 200 rows is consistent with parity within noise. Retain the later exact read and fail closed on its database errors. Keep the legacy lease check, database `owns()` semantics and the final commit gate. Verify lifecycle and rollback after each change. Michael confirmed a single performance pass after (d) and the mixed design note. [Evidence](phase_G_g4_results.md)

The G4.2 changes landed as cadence `93a3d018`, one exact checkpoint read `4fe01c9a`, exact scalar lock reuse `7a6c4f07`, and resource statement chunking `d2da50d4`. The mixed-edit design note is `963dca04`. The final row-only comparison of F6 `bbf98cef` and database-backed `d2da50d4` passed all ten 990-row cases on PostgreSQL at Read Committed. Worker median ratios were scalar 1.35×, FK 0.92×, M2M 1.10×, mixed 3.09×, and delete 0.04×. Mixed exceeded its provisional 2× ceiling in this pass and met it in the follow-up below. [Final measurement pass](phase_G_g4_results.md#final-990-row-measurement-pass)

G4.2 follow-up review approved exact count chunking, scalar Option A and mixed FK/M2M batching in that order. The chunking commit is `1c1d6cf1` and scalar Option A is `e3414a80`. The database final gate retains its initial-resource count. The misleading `all_resources` argument is on the G5 cleanup list. Mixed batching landed in `f5501cf6`. Michael authorized one final database-only 990-row matrix. All five cases passed on PostgreSQL at Read Committed. Scalar, FK and M2M met the 1.5× target and mixed met its 2× ceiling. Michael accepted the remaining measurement limits and deferred Option C. The reviewer accepted the changes and G4 is closed after the bind diagnostics. [Follow-up evidence](phase_G_g4_results.md#chunked-ownership-count-probe)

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
| Handover markers, including orphaned markers, and legacy write permits | G2.2–G2.3 and G3.2–G3.5 prove durable write exclusion and exact-owner recovery. G5.3 removes cache handover markers and WriteGuard, including the app, model, migration, legacy write helpers, PowerCRUD adapter, `_require_write_protection`, and `TASK_COORDINATOR_GUARDED_HANDOVER` and its consumers. See the F6 guarded-handover and reservation ownership inventories. |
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

#### G5 review requirements

[G5.1 inventory and proposed dispositions](phase_G_g5_1_inventory.md)

[G5.2 results and F6 comparison](phase_G_g5_2_results.md)

Reviewer base revision `ad5d9eae`. The canary and inventory are recorded in the linked G5.1 report. Michael approved the three cleanup decisions and the unreleased WriteGuard disposition. G5.1 is complete. Retentions are subject to G5.2 proving cache-independent access and correctness.

1. **G5.1 — Inventory and disposition.** Record the search terms and remaining callers, imports, settings, system checks, tests, benchmarks and documentation in both packages for each proposed removal. Record the rare case each fallback handles and the durable replacement or Phase H drain prerequisite. Run a test-only canary that fails on entry to the legacy coordination path from database-path scenarios. Record its scope and each hit. Identify intentional legacy coverage, a database-path fixture missing durable evidence, or a production path still reaching the fallback. Submit the dispositions to Michael before deletion.

    - **Second conflict lookup.** At the supported 1,000-selected-record cap, PowerCRUD's caller passes one model and at most 1,000 distinct selected PKs to `check_conflict`. The database branch hashes each model/PK into one resource key and binds those keys in one `pk__in`. The `IS NOT NULL` filter and projected PK add zero binds. That gives **1,000 keys and 1,000 binds**, with **1,100** of SQL Server's **2,100** parameters to spare. The count at this lookup is also **1,000 for a job with descendants**, because this caller passes only selected roots. The acquired resource set can grow beyond 1,000 as descendants are discovered. The selection cap gives no bound for that combined set, and descendant ownership updates already use `resource_key_batches(..., fixed_binds=2)`. A standalone caller that supplies descendant IDs directly to `check_conflict` adds one bind per distinct key, so 1,100 extra keys reach the limit and 1,101 exceed it. [PowerCRUD caller](../../../../src/powercrud/mixins/async_mixin.py#L372) · [Coordinator lookup](../../../../packages/django-task-coordinator/src/task_coordinator/manager.py#L1658) · [Descendant acquisition](../../../../packages/django-task-coordinator/src/task_coordinator/database_execution.py#L410)
    - **Proposed rerun disposition.** The capped lookup's 1,000 binds are within budget. Michael approved deferring chunking after verification of the caller and bind count. Carry forward G4.2 with a source trace if the final changes preserve the measured paths. Changing the lookup's batching triggers one database-only 990-row G4.2 matrix on the final G5 tree. Trace the final diff for other triggers, including progress pacing, the exact checkpoint and lease checks, scalar lock reuse and 500-row preparation checks, resource and ownership chunking, mixed FK/M2M batching, and the launch preflight. If those measured paths are preserved, explain why the existing evidence applies. The supported 1,000-record high-link-density delete and exploratory 2,500-row run remain in Phase H. [G4 final matrix](phase_G_g4_results.md#final-990-row-follow-up) · [Phase H register](../0_async_hardening-notes.md#interim-stable-documentation-through-phase-g)

    - **Unreleased WriteGuard.** Delete the app, model and migration outright in G5.3 under Michael’s approved disposition. Development and test databases may hold a stray unused table. [Release-history evidence](phase_G_g5_1_inventory.md#proposed-decisions)

2. **G5.2 — Prove cache independence before deletion.** Test immediate cache exceptions, a bounded hang or timeout, eviction, stale done progress and foreign-owner access entries as distinct faults. Use a short timeout and observe whether the database transaction holds locks while the cache call waits and when it releases them. Cover deferred authorisation, observational polling and completion through retirement. Keep the broker available while injecting faults into optional cache access. Publish the comparison against F6 `bbf98cef` from `refs/heads/benchmarks/g4-f6-baseline`, with added and removed lines and files by sub-step and separate product and test counts. Refresh the source comparison for the final G5.3 candidate.

    - **Completion regression.** In `cleanup_database_display`, the first action is an unguarded `manager.cache.delete`. The completion transaction catches `CompletionLockBusy`; a cache exception escapes, so required dashboard cleanup is skipped and `external_cleanup_pending` stays set. Retirement calls the same method when canonical outcome is absent and external cleanup is pending, so it can also be blocked by a cache fault. Reproduce the completion failure on the existing database path and commit the failing test by itself before committing the fix. At the reviewed revision PowerCRUD inherits the coordinator's no-op `cleanup_dashboard_data`. Its bundled tracking manager handles required dashboard cleanup through `ModelTrackingMixin.async_task_lifecycle`, which also obtains a task observation. Trace the bundled dashboard manager’s observation and cleanup paths for indirect cache access, including any configured overrides, before fixing the direct cache delete. Verify the retirement call site under cache faults as well. Verify that cache faults cannot prevent required cleanup and that an actual cleanup-hook failure still leaves the obligation pending. Preserve the existing callback and cleanup idempotence contracts. [Completion path](../../../../packages/django-task-coordinator/src/task_coordinator/q2.py#L1534) · [Retirement call](../../../../packages/django-task-coordinator/src/task_coordinator/retirement.py#L134) · [Default cleanup hook](../../../../packages/django-task-coordinator/src/task_coordinator/manager.py#L1871) · [PowerCRUD tracking manager](../../../../src/powercrud/async_dashboard.py#L7) · [Tracking lifecycle](../../../../packages/django-task-coordinator/src/task_coordinator/tracking.py#L186)

3. **G5.3 — Verify prerequisites, then delete.** Delete the unreleased WriteGuard app, model and migration outright under Michael’s approved disposition. Verify startup and explicit-use capability checks before removing the fallback. After deletion, audit the final tree and run the full coordinator and PowerCRUD server suites serially through `./runproj exec` and `runtests`. Record pass, skip and failure counts and reasons separately from the reviewer's sandbox results. Phase H owns the actual drain, rehearsal and downstream cutover.

#### G5.3 commit sequence and release gate

The reviewer accepted the post-commit cache deletion follow-up and the three-chunk sequence. G5.3 awaits Michael's release. Once Michael releases a chunk, plan and implement it in one pass. Run the relevant test selections before pushing each of the five commits and remove legacy tests with the mechanisms they cover. Investigate failures before changing any tests. Stop for Michael on a proposed exception to fallback removal or on a hidden dependency beyond intentional coverage of a retired path.

Use capability-based wording in edited docs and messages. Coordination uses the Django ORM and requires `select_for_update`, `NOWAIT` and explicit Read Committed isolation. SQLite is refused. SQL Server must work, with manual verification in Phase H. Oracle and MySQL/MariaDB are supported and remain unverified. Name PostgreSQL only when reporting evidence or test scope.

##### G5.3.1 Database-only coordination

1. Verify the startup system check and explicit-use capability validation before removing the fallback. Include an explicit test that enabling coordination without an alias fails, and verify synchronous-only PowerCRUD without a coordinator database. Remove obsolete settings and checks. Record every removed legacy setting and its consumers for the Phase H upgrade guide. Retain `CONFLICT_TTL` and every setting with a durable timing or delivery consumer unless Michael approves removal. [Settings inventory](phase_G_g5_1_inventory.md#removal-surfaces)
2. Remove the cache coordination store, conditional cache operations and their runtime callers. Trace remaining cache uses against the G5.1 inventory, including optional progress display and q2 result retrieval. Send Michael that trace in a short inline update after commit 2 and continue unless a test failure or stop condition requires a pause.
3. Remove legacy readers and helpers, including the cached retirement check in `create_progress_key`. Apply the [custom-backend refusal wording](#g53-user-facing-refusal-wording) and review the remaining messages. Consider renaming `cleanup_database_display` in this cleanup and covering the retirement lock probe with an ORM-broker-only test. The chunk ends with three tested commits and the inventory trace. The checkpoint signature cleanup moved to G5.3.3 with the remaining non-database lease branches.

Phase H upgrade guide record for commit 1:

| Removed setting | Former consumers | Current control |
| --- | --- | --- |
| `CLEANUP_GRACE_PERIOD` | PowerCRUD defaults and manager config, legacy lifetime validation and startup notice W004 | `TASK_COORDINATOR_TIMING["UNRESOLVED_LIMIT"]` |
| `MAX_TASK_DURATION` | PowerCRUD defaults and manager config, legacy lifetime validation and startup notice W005 | Worker timeout in `Q_CLUSTER` |
| `CLEANUP_SCHEDULE_INTERVAL` | PowerCRUD defaults and the manager's advisory interval attribute | `TASK_COORDINATOR_TIMING["RECOVERY_INTERVAL"]` drives the recovery schedule |

Commit 2 removes cache reservations, the active and ownership registries, conditional cache operations and cached deferred access. The G5.1 trace leaves optional progress reads and writes, post-commit progress deletion, the explicit cache health diagnostic, and q2 result lookup and probe cleanup. The cached retirement check in `create_progress_key` is still listed for commit 3. q2 keeps its configured cache-alias check.

Commit 2 verification passed 149 coordinator tests on PostgreSQL, 132 focused PowerCRUD server tests and three browser Stop cases. The browser cases cover rollback, commit and unrelated write failure through the durable attempt and real HTTP Stop endpoint.

Commit 3 removes the cached retirement read from `create_progress_key` and resolves inline lock details through the durable resource owner. Inline write admission still uses the database conflict check. Completion requires the retained identity and exact execution and attempt. The old unsigned completion and name-only result readers are retired. Optional q2 result lookup and probe cleanup, progress display, the cache diagnostic and post-commit progress deletion remain.

For the Phase H upgrade guide, manager configuration stored with an execution must round-trip through JSON without changing values or their types. Module-level dashboard formatter functions still work in `format_user`, `format_affected` and `format_payload`. The snapshot stores their import paths and reconstruction verifies they are callable. Sets, tuples, lambdas and other unsupported configuration are refused before enqueue. Subclass formatter methods are unaffected.

Commit 3 passed 145 coordinator tests on PostgreSQL and 139 focused PowerCRUD server tests. The ORM retirement probe has its own test case with no Redis broker dependency. The Redis case still covers queued, dequeued and lost delivery.

##### G5.3.2 WriteGuard

Before edits, list every `AsyncMixin` branch conditioned on `get_guarded_handover_alias` or `TASK_COORDINATOR_GUARDED_HANDOVER`. Compare current and proposed database-mode behavior with the setting present and absent. Include conflict-check enablement, the fail-closed return from `_check_for_conflicts`, and the form, delete and submission branches. Stop for Michael before editing if any behavior changes. If the behavior matches, delete the unreleased app, model and migration with their remaining references, including the PowerCRUD adapter. Record the comparison and targeted test results for commit 4.

The reviewer accepted the [behavior audit](phase_G_g5_3_2_writeguard_behavior_notes.md) at `5cdf59b1` by source review. Michael approved retiring the setting and all policy effects. Commit `e8709b0c` removes the setting, WriteGuard app, model and initial migration. A failed default conflict lookup still logs and lets the request continue under the durable write guard. Existing locator keys remain readable and have no policy effect. Completion without coordinator identity logs the task name. Development and test databases may retain an unused WriteGuard table.

Focused verification through `./runproj exec` and `runtests` passed 202 PowerCRUD tests, 73 coordinator tests on PostgreSQL, and five minimal-settings tests with two skips. The coordinator selection covered execution, real broker delivery and the q2 adapter, including old locator compatibility and the missing-identity warning. The source inventory leaves retired identifiers in compatibility assertions and historical planning records.

##### G5.3.3 Fixtures and final verification

Commit 5 (`65911e66`) removes the unreachable non-database lease branches, the unused `all_resources` parameter and their obsolete fixtures. The [final verification report](phase_G_g5_3_3_results.md) records the server suites, G5.1 inventory rerun, database-only 990-row matrix and source comparison against F6 `bbf98cef`. Michael reviews the measured source-size comparison.

The reviewer accepted the paired G4/G5 rerun. Update-worker medians differed by −1.7% to +2.8%, worker SQL medians were within 20 statements, and every applicable F6 target was met. The original matrix remains recorded. No bisection is needed. Pair revision comparisons in one session because repeated measurements of the same revision on the same machine varied by about 10–13% across sessions. The cause is unknown. [Paired results and F6 ratios](phase_G_g5_3_3_results.md#paired-g4-and-g5-benchmark)

The retained Authors Stop variants use a separate database connection so the accepted Stop commits independently and survives the worker transaction rollback. The same-connection variant would roll back its Stop write with the application writes. The sample skip messages describe the automated test scope. Phase H tracks the three affected MkDocs pages and the old cache-size tuning prose. [Sample lifecycle follow-up](phase_G_g5_3_3_results.md#sample-lifecycle-follow-up) · [Phase H documentation register](../0_async_hardening-notes.md#interim-stable-documentation-through-phase-g)

Verify the remote tip and give Michael one copy-ready brief with the branch and commit range at the top, followed by the result in plain English, the checks run and any checks left unrun. The external reviewer checks that the final diff and evidence match the recorded dispositions. [F6 counting rules](../phase_F/phase_F_notes.md#reproducible-f6-baseline) · [G4 matrix](phase_G_g4_results.md#final-990-row-follow-up)

#### G5.3 user-facing refusal wording

Split the custom persistence rejection in `AsyncManager.validate_guarded_callable` from the unsupported-worker rejection. Use “A custom persistence backend cannot be used for background bulk updates.” Keep enforcement at launch and worker admission.

| Location | Other wording to review in G5.3 |
| --- | --- |
| PowerCRUD `async_manager.py` | Review the configured write alias message and remove the obsolete legacy guarded handover message. |
| Coordinator `manager.py` | Guarded handover requires a supported managed bulk writer. |
| Coordinator `q2.py` | The queued task’s guarded handover policy differs from the worker deployment. |
| Coordinator `write_protection.py` | The async write protection app is required; run the `task_coordinator_write_guard` migration before queuing bulk writes. |
| PowerCRUD bulk and async mixins | A guarded background worker is required; custom form or bulk persistence requires a cooperating database write guard. Review clarity while preserving database write protection. |

The Books sample, documentation and manual acceptance setup belong to [Phase H](../0_async_hardening-notes.md#books-custom-backend-and-background-bulk-updates).

#### G5.4 Recover guarded bulk writes after worker timeout

Live dev job #100 changed Pages on 1,000 Books. q2 killed its worker at the configured 250-second timeout. The database recorded rollback and fenced the attempt. Recovery retained all 1,000 locks because the worker never wrote its attempt-end record. Stop was requested after the worker died. An audited operator release and a separate dashboard repair closed the incident. Commit `783ac95f` removed the artificial sleeps that drove the Books timeout. The same edit completed in 14.24 seconds on an isolated test database. That run did not exercise a supervisor kill.

##### G5.4.1 Trace the write boundary and reproduce the failure

- Trace launch and worker admission to `guarded_write` for scalar, FK, M2M and mixed updates, and for deletes including collector cascades and through-table deletes. Record the actual write alias and show that every covered write and the commit marker share one transaction under the same attempt gate. Verify which callables can set `supports_rollback_evidence=True`. The reviewer checks the trace before accepting the assumption that an absent commit marker proves rollback.
- Use a separate q2 supervisor and worker, a real broker and an isolated test database. Give the test worker a short timeout. Make a covered write, signal that it reached the intended point, then hold the test worker before commit until the supervisor kills it. Capture q2's timeout evidence, application rows, attempt and gate state, resource ownership, receipt disposition and dashboard status. Repeat with Stop submitted after lease expiry. Keep the sample's production-facing Books delays removed.
- **Reviewer evidence only.** In the reviewer's PostgreSQL 16.15 sandbox, a second psycopg connection was refused with NOWAIT while the first held the gate after releasing its inner savepoint. The second connection acquired the lock after outer rollback and after termination of the lock-holding database session. Oracle and MySQL/MariaDB remain unverified.

##### G5.4.2 Settle covered outcomes and report Stop accurately

- Automatic rollback settlement without `ended_at` is limited to `supports_rollback_evidence=True`. Require an expired lease, acquisition of the exact `AttemptGate` with NOWAIT, no `committed_at`, and a durable `barred_at` established under that lock. Refuse settlement on conflicting effects or changed attempt, ownership or resource generation. A busy gate leaves protection in place. Apply the same evidence checks when recovery has already closed admission as unresolved. Jobs without the capability retain their existing attempt-end or audited override requirement.
- Admit `confirmed_rollback`, release the exact owner's locks and run normal completion so history shows **Failed** without operator repair. Verify idempotence across repeated recovery passes. A committed marker takes precedence and recovery delivers the committed outcome. For a hard-timeout rollback under this rule, close without entering `retry_eligible` or opening a `retry_deadline`. q2 timeout and broker redelivery settings still govern the runner and its receipts. The coordinator must refuse execution of a late copy and settle its receipt safely. Preserve existing retry behavior for jobs without covered rollback evidence.
- Preserve Stop behavior and verify lock release in each case. An accepted queued cancellation releases locks before claim. A running worker that acts on Stop rolls back and releases locks through normal completion. If commit wins, retain the committed outcome and release normally. A Stop recorded after lease expiry does not turn worker loss into a stopped outcome. Recovery releases locks for the confirmed covered rollback and reports the timeout as Failed.
- Use Michael's wording. While the worker can act on Stop use “Stop requested. Waiting for the worker to stop.” After lease expiry while checking the outcome use “The background job stopped responding. Checking whether any changes were saved.” After worker loss with confirmed covered rollback use “The job stopped unexpectedly before finishing. No records were changed.” Only use the last message for `supports_rollback_evidence=True`.
- Keep an audited operator path for cases that cannot settle automatically. Assess what the dashboard must expose for those cases so the user can tell whether recovery is pending or needs an operator. Any new dashboard action that releases locks requires its own design and approval.

##### G5.4.3 Verify failure ordering and hand off backend checks

| Case | Acceptance evidence |
| --- | --- |
| Pre-commit hard kill with covered rollback, with and without late Stop | All writes rolled back, Failed result through normal completion, no held locks or retry window, and no operator repair. Record elapsed time to settlement relative to lease expiry and the recovery schedule. |
| Pre-commit hard kill without rollback evidence | Missing attempt-end evidence still prevents automatic release. Verify the existing audited override and retry behavior. |
| Expired lease with the writer transaction still open | NOWAIT fails to take the gate and recovery leaves the locks and outcome alone. |
| Kill after commit and before attempt-end reporting | The write and commit marker survive, the committed outcome is recorded, and exact-owner release completes without repeating the write. |
| Late or redelivered receipt after closure | No new attempt or writes. Account for receipt handling and show that a safely settled receipt does not incorrectly prevent retirement. |
| Normal Stop and commit racing Stop | Queued cancellation and cooperative rollback release locks. Commit precedence survives and completion releases locks. |

The implementer records commands, versions, timings and results, with reviewer evidence kept separate. The external reviewer checks the write trace, release predicate, outcome and retry rules, and the reproduction evidence. Phase H's manual SQL Server verification must repeat the pre-commit hard kill and the two-connection gate test. Check successful savepoint release with the outer transaction still open, NOWAIT refusal from the second connection, and gate acquisition after outer rollback and session termination. [Phase H database verification scope](../0_async_hardening-notes.md#database-verification-scope)

## Recommended implementation sequence

| Chunk | Work and dependencies | Evidence required to advance |
| --- | --- | --- |
| 1. Agree the protocol | G1.1–G1.3. Start with the routed write and recovery boundary. | Reviewer findings and user approval of the gate, state and support scope, with backend proof cases identified. |
| 2. Build the database store and prove write safety | G2.1–G2.3 after G1. Keep existing safeguards while proving replacements. | Database-fixture lifecycle results and separate-connection write/recovery races on the agreed backends. Show atomic acquisition, safe replacement, no stale commits after fencing, and cross-path exclusion. |
| 3. Prove deadlines, delivery and recovery | G3.1 timing and configuration, G3.2 worker failure and operator recovery, G3.3 interrupted completion and scheduled recovery, G3.4 retirement and late delivery, then G3.5 acceptance and WriteGuard review. | Clock and retirement tests, real broker receipt and single-use key runs, and separate outcome publication, callback and cleanup fault results. Reviewer records the replacement proof and the user approves the guard disposition. |
| 4. Measure and tune | G4.1–G4.2 after the recovery path is complete. Capture comparable baseline runs before changing the measured paths. | Costs recorded on the agreed backends, material limits addressed and affected correctness cases rerun. If retirement changes a measured path, repeat that measurement on the final tree. |
| 5. Retire cache coordination and close | G5.1–G5.3 after the safety and cost evidence. Verify the final candidate after removing fallback and applying the approved guard disposition. | Approved disposition for every inventory row, published comparison, and cache-independent correctness and authorisation. Record the drain prerequisites for H. |

For each verification run, record the commit, backend and isolation, route and connection arrangement, test or workload invocation, expected and observed result, and evidence link. Identify controlled concurrency and fault tests, real separate-worker/q2 tests and browser checks in the evidence record. Production rehearsal and release evidence go in Phase H.
