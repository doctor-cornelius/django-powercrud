# Phase F — Planning notes

The [Phase F plan](phase_F_plan.md) follows the [overall checklist](../0_async_hardening-plan.md#phase-f--formalise-and-enforce-the-lifecycle). Use the [E4 evidence](../phase_E/phase_E_notes.md#phase-e4--repeat-the-baseline-and-close-issue-13) for the pre-F cache-era baseline and the [review evaluation](../review_post_D/review_evaluation.md) for the original findings. Phase F builds on hardening issues 6–11 in the [shared register](../0_async_hardening-notes.md#key-async-hardening-issues). The external feedback at Phase E closeout came from source inspection. The F6 handoff links the Phase F runtime checks and records the [final cache-era baseline](#reproducible-f6-baseline).

## Proposed work packages

| Work package | Completion evidence |
| --- | --- |
| F1 — Agree the lifecycle contract | Approved on 2 December 2026. The contract records the transition matrix, diagram, evidence rules and cache-era baseline. |
| F2 — Enforce transitions and expiry rules | The agent records coordinator regression results for the started-then-expired case, guarded claim and expiry ordering, observational reads and reconciliation races. |
| F3 — Verify q2 duplicate and final delivery | The agent records controlled regressions and separate-worker broker evidence for live suppression, final acknowledgement and late delivery without a visible result. |
| F4 — Approve access and verify transaction boundaries | The user approves the access policy. The agent records PowerCRUD denial and safe response checks and demonstrates mid-operation rollback for routed update and delete. |
| F5 — Verify authorised Request stop | The agent records stop/commit and retry race results and walks through both outcomes in DaisyUI and Bootstrap. |
| F6 — Document the lifecycle and storage handoff | The agent maps the final diagram and specification to implemented transitions and verification evidence, then records the Phase G proof and cleanup obligations. |

F1 precedes implementation. F2 and F3 establish the worker rules used by F5. F4 settles access and proves the transaction boundary before the control is exposed in F5. F6 closes out the phase.

## Plan Phases

### Phase F1 — Agree the lifecycle contract

The external reviewer approved commit `6290425a` with no blockers. The user approved the [F1 lifecycle contract](phase_F_lifecycle_contract.md) and the three verification requirements below on 2 December 2026. F1 is complete and F2 is next. F5 includes queued cancellation. A distinct dashboard control for stopping between attempts remains a presentation choice.

- Inventory current states, flags, journals and coupling by file before changing them. Capture the paths for claim, release, publication and cleanup, plus relevant code size for the later simplification comparison.
- Define the task key, execution identity and attempt identity. Use monotonic start evidence, such as the successful claim count, to determine whether the execution ever reached a worker. A claimed attempt can still fail before the callable runs. Record outcome and publication evidence separately.
- Define what queue-wait expiry, running-lease expiry and a publication delay mean. A deadline can affect admission and reconciliation. It cannot establish whether application writes committed. A successful claim and a never-started expiry closure must be mutually exclusive.
- Define how active duplicates, known-final executions and missing or stale execution evidence are handled. Preserve uncertainty when the evidence cannot settle the outcome. Describe the stop-versus-commit orderings and when reservations can be released.

### Phase F2 — Enforce transitions and expiry rules

- Prove configuration and write paths enforce the same WriteGuard coverage for the old and replacement writers on the same resources and alias before allowing automatic guarded release. A crashed unguarded task with unresolved effects needs the audited override unless ordinary release evidence is recovered. Record this liveness trade-off in the implementation and operator guidance.
- Reproduce the reported sequence by claiming and ending an attempt, allowing its deadline to pass, then observing and reconciling it. Verify that neither reconciliation nor delayed delivery describes it as never started. Test actual never-started expiry as the control.
- Put expiry and reclamation behind explicit guarded operations. Verify that inspection cannot mutate lifecycle state and that renew, claim, expiry and replacement cannot trample a newer owner. Exercise unconfirmed submission and both orderings of force-close and late completion.
- Keep transition rules inspectable independently of q2 and the cache. Use the coordinator suite for rule and race checks.

#### Started-attempt expiry regression

The dev Compose coordinator test reproduced the original read mutation. A conflict lookup after the deadline rewrote a stopped reservation with one claim to `expired` and set `was_running` to false. The queue expiry predicate used that flag instead of checking the retained claim count.

Conflict reads now leave the record unchanged. The queue expiry and delivery admission paths require positive zero-claim evidence before reporting that a task never started. The regression exercises reconciliation after the read and includes a matching, genuinely unclaimed reservation as the control.

In dev Compose, `./runtests --pytest --suite coordinator packages/django-task-coordinator/tests/coordinator_tests/test_launch_delivery.py` passed all seven tests with no skips. This selection used the coordinator test settings, file-based coordination cache, and ORM broker.

The managed q2 identity now carries an absolute claim deadline. The reservation verifies that deadline before first claim or retry. A controlled clock test renews a running lease past the envelope deadline and verifies that another delivery cannot claim. The full coordinator suite passed 162 tests with no skips in dev Compose through `./runtests --pytest --suite coordinator`.

The separate PowerCRUD selection, `PYTEST_ADDOPTS="--no-cov -rs --tb=short" ./runtests --pytest --suite powercrud src/tests/test_c5_bulk_reservations.py`, passed eight tests with no skips in dev Compose. The Redis and PostgreSQL DatabaseCache renewal race now checks that the first read can observe the expired snapshot and that a fresh read sees the committed renewal.

#### Guarded handover and operator release

Set `TASK_COORDINATOR_GUARDED_HANDOVER = {"powercrud:conflict:model:": "default"}` in Django settings to require guarded handover for PowerCRUD's default shared resource prefix and the `default` PostgreSQL write alias (legacy cache-backed path only, removed in G5.3). The optional WriteGuard table must be installed on that alias. Apply the same setting and database routing to all launchers, workers and reconciliation processes in the deployment. Resolve in-flight attempts before changing the policy, routing or code version.

The launcher and worker accept the built-in update and delete paths with their default persistence implementation in this mode. Custom bulk persistence and the synchronous bulk view fallback cannot participate. The worker records which resource guards it acquired while holding the application transaction. Reconciliation releases only if the matching attempt's guard record covers the whole reservation, no acquisition is pending, and the configured alias still matches. This serialises cooperating writers. Direct database writes outside the guarded PowerCRUD paths are outside that guarantee.

A held reservation with unknown effects can be closed without releasing it. To override release through PowerCRUD, run `manage.py pcrud_cleanup_async --force-task TASK --reason REASON --release-despite-unknown-effects --actor ACTOR`. The standalone equivalent is `TaskCoordinator.force_cleanup_task(task_key, reason=reason, release_despite_unknown_effects=True, actor=actor)`. The coordinator records the matching execution, owner, attempt, actor, reason, time and uncertainty before the release, then logs the audit record. A later matching worker report can establish ordinary release or resolve effects without another callback.

#### Retry and reporting

Standalone launch and the PowerCRUD launch wrapper accept `safe_replay=True` for an operation whose database and external effects can safely be repeated after the earlier attempt ends. Built-in PowerCRUD bulk operations can instead establish rollback through their transaction boundary. Deployments with model hooks or custom writers that perform additional external actions must account for those effects before declaring a replay safe. A confirmed commit blocks retry in all cases. Reconciliation can recover a retained result without executing the task again, and status reads leave the stored outcome unchanged.

#### Acceptance results

- The PostgreSQL handover test used two normal PowerCRUD launches on separate connections. It paused the original after its final ownership check. Reconciliation held the reservation with incomplete guard coverage and with an alias mismatch, then released it with the matching proof while effects remained unknown. The replacement waited for the original database transaction and saw the original committed value before writing its own. A late commit resolved the original observation without reopening admission. The same test rejected a custom bulk writer.
- The Redis and PostgreSQL DatabaseCache checks covered injected renewal failures and both force-close and terminal-admission orders. Unguarded renewal failure kept the reservation until rollback and the matching end report. The coordinator's real q2 test killed a worker and verified that force-close held the resource, with release available through the audited override.
- The real q2 worker and monitor replayed a proved rollback. A separate write committed and then raised during progress reporting with safe replay declared. The database retained the committed row, the observation reported success with reporting details, and the receipt did not initiate another attempt.
- The full coordinator run passed 165 tests with no skips through `PYTEST_ADDOPTS="--no-cov -rs --tb=short" ./runtests --pytest --suite coordinator` in dev Compose. This covered simultaneous first claims, both claim and queue-expiry orders, late submission and completion, the read-only polling regression, publication recovery from an admitted result, and worker renewal past the delivery deadline.
- The separate dev Compose run with `PYTEST_ADDOPTS="--no-cov -rs --tb=short" ./runtests --pytest --suite powercrud` passed 1,197 main server cases, five minimal-settings cases and 32 Bootstrap cases. There were 24 skips in the main settings, all for the Bootstrap overlay, and two minimal-settings skips for cases requiring absent optional dependencies. The server selection deselected 115 cases. The targeted PowerCRUD reservation and management-command selection passed 83 cases with no skips.

The PostgreSQL handover case uses separate connections with q2's synchronous launch path under a controlled checkpoint. This demonstrates transaction ordering and the managed launch and write paths. F3 owns separate-worker broker acceptance, including receipt recovery after cache loss. No production cutover was performed.

#### External review follow-up

The external reviewer cleared the single-record handover blocker at
`0d7c7ada` in Part A of the F4 review. The orphaned-marker limitation is
tracked in the [F6 inventory](#cache-compensation-inventory).

The reviewer identified a gap for single-record form updates, inline saves and deletes. Those paths use conflict checks and can write without taking WriteGuard rows. Guarded release now installs a separate per-resource marker before releasing the original reservation. Only a managed launch with an enforced matching guard alias can bypass the marker. Other writers see an ordinary conflict. Markers belong to the original reservation and survive replacement cleanup. Matching commit or rollback evidence, or an audited override, clears the conflict.

In a guarded namespace the managed single-record view paths check conflicts even when the view disables async bulk or ordinary conflict checking. Edit POSTs check before loading the instance they may persist. A nested write transaction holds its guard locks until the outer transaction ends.

This protection depends on the cache retaining the resource and handover records. Loss of both can remove the conflict barrier. F3 covers cache-loss recovery for receipts, and G owns durable coordination storage.

The PostgreSQL handover test now sends real HTTP POST requests to the sample form update, inline edit and delete routes while the original worker is paused before commit. All three report a conflict with async bulk disabled on the view. The guarded replacement still enters guard acquisition and waits, and the original status remains unknown until the commit report arrives. The coordinator test separately verifies that an unguarded acquisition fails, replacement cleanup preserves the original marker, and an audited override can clear it.

Dev Compose reran `./runtests --pytest --suite coordinator` and `./runtests --pytest --suite powercrud` separately with `PYTEST_ADDOPTS="--no-cov -rs --tb=short"`. The full runs passed 165 coordinator tests and 1,234 PowerCRUD tests across the main, minimal and Bootstrap selections, with the same 26 environment-specific PowerCRUD skips. The subsequent focused selections for `test_state_locks.py`, `test_c5_bulk_reservations.py` and `test_delete_mixin.py` passed 20 coordinator and 17 PowerCRUD tests with no skips.

### Phase F3 — Verify q2 duplicate and final delivery

The worker classifies T13 using the same reservation revision as claim. A
live or possibly live attempt keeps its broker receipt. Automatic acknowledgement
of a suppressed ORM delivery requires a matching signed broker row and positive
evidence from the reservation. An expired public result and failed publication
leave that decision available while the execution evidence is retained.
Compacted or missing evidence can still require operator recovery. G owns
retention through the disposal window.

#### Separate-worker acceptance

The [cluster delivery tests](../../../../packages/django-task-coordinator/tests/coordinator_tests/test_f3_cluster_delivery.py)
start an isolated qcluster from the dev Compose Django container. The cluster
runs two workers, its pusher and its monitor against the ORM broker in the
coordinator suite's SQLite test database. q2 1.11.1 uses a 30-second worker
timeout, 60-second broker retry and 50-millisecond polling in this selection.
The coordinator uses a five-second conflict TTL and a one-second public terminal
result TTL. The test changes the lock timestamp on the exact ORM row to advance
redelivery. It observes the row and the monitor boundary, and uses a one-shot
lost acknowledgement to keep a completed job's real original receipt for replay.

The two workers receive the same receipt before either claims. Exactly one
attempt enters business logic. The receipt survives redelivery during the live
lease, after the envelope's claim deadline, after lease loss, and after force-close
while the original worker is suspended. The monitor acknowledges a later
delivery once the original reports its end. An unresolved handover marker still
blocks writes. Result expiry, injected publication failure, never-started queue
expiry and never-started force-close also permit safe acknowledgement. A token
for a different ORM row leaves both receipts intact until they are processed
with their own identities. Suppressed deliveries skip result saving, callback
dispatch and cleanup.

#### Cache capacity and recovery rehearsal

| Coordination cache | Receipts needing recovery | Removed in rehearsal | Outstanding after rehearsal |
| --- | ---: | ---: | ---: |
| Redis, isolated key prefix, database 15 | 0 | 0 | 0 |
| DatabaseCache, `MAX_ENTRIES=300`, `CULL_FREQUENCY=2` | 0 | 0 | 0 |
| DatabaseCache, `MAX_ENTRIES=20`, `CULL_FREQUENCY=2` | 1 | 1 | 0 |

Each capacity run applies 35 ordinary cache writes. In the pressured DatabaseCache
run, Django's own culling removes the launch identity. The original receipt
redelivers and remains after the monitor processes it again. The test stops and
joins the isolated cluster, checks the signed execution identifier against the
queue row, and deletes that one row with a matching queue, primary key and
payload. After restart, a control job is acknowledged and the removed row stays
gone. The normal file-cache cases leave zero receipts needing operator recovery.
The file-cache identity controls deliberately leave four before fixture teardown.
They cover missing identity, a legacy stamp, a changed claim deadline, and an
old delivery for a reused key. Those four are counted separately from the
capacity comparison.

The operator steps and sizing guidance are in the
[async reference](../../../mkdocs/reference/async.md#recovering-an-unclassifiable-orm-broker-receipt).
The rehearsal uses isolated test queues. Automatic suppressed-receipt
acknowledgement was exercised with the ORM broker.

#### Verification commands

The coordinator and PowerCRUD suites ran separately inside dev Compose:

```bash
./runproj exec --command 'PYTEST_ADDOPTS="--no-cov -rs --tb=short -s" ./runtests --pytest --suite coordinator'
./runproj exec --command 'PYTEST_ADDOPTS="--no-cov -rs --tb=short" ./runtests --pytest --suite powercrud'
```

The coordinator suite passed 173 tests with no skips, including five qcluster
tests. The deadline check uses UTC and Australia/Sydney and probes the exact
deadline as well as missing, malformed and mismatched values. Python's resource
tracker reported one leaked test semaphore at suite shutdown.

PowerCRUD passed 1,234 tests in total, including the PostgreSQL guarded-handover
and single-record write checks. The main selection passed 1,197, skipped 24
Bootstrap-only cases and deselected 115 cases. The minimal selection passed
five and skipped two cases requiring a different optional-dependency
environment. The Bootstrap selection passed all 32 cases.

### Phase F4 — Approve access and verify transaction boundaries

The launch user can poll and request a stop under the agreed policy. An
application can grant either action separately for a matching execution.
Staff and superuser status confer no automatic grant. Existing executions
without a retained launch user require explicit delegation. Progress polling
returns a safe summary and an application can explicitly select additional
details. The PowerCRUD route retains GET, CSRF-protected read-only POST, and
HTMX status 286. F5 applies the stop policy to the control and endpoint.

The coordinator retains the launch principal before delivery and binds live
progress to its execution. A temporary owner record gives the deferred launch
view 60 seconds to poll the submission status before execution identity is
available. That record grants no stop access.

The managed update and delete paths use the model's write alias even when
WriteGuard is disabled. Many-to-many writes must use that alias too. F4's
boundary covers these built-in database writes and same-alias cascades.
Custom persistence or side effects outside the transaction require their own
proof before F5 can report **Stopped**. The existing transaction helper
retains commit evidence through the actual connection's on-commit callback.

#### Verification

- The HTTP tests cover task-owner access, unauthenticated and ungranted callers,
    action-specific delegation, deferred submission, task-key reuse, wrong
    methods, missing CSRF, redacted errors and application-approved details.
- The routed SQLite test runs the managed bulk code without WriteGuard on an
    isolated non-default alias. A failure after the first update or delete
    leaves both original rows visible on a fresh connection and records zero
    committed rows. Both success controls commit. A nested write records its
    commit only after the outer transaction commits on that same alias.
- The PostgreSQL tests verify same-alias through-table and cascade rollback,
    explicit rejection of a mismatched through-table route, and the existing
    guarded handover and single-record write conflicts.

The suites ran separately in dev Compose:

```bash
./runproj exec --command 'PYTEST_ADDOPTS="--no-cov -rs --tb=short" ./runtests --pytest --suite coordinator'
./runproj exec --command 'PYTEST_ADDOPTS="--no-cov -rs --tb=short" ./runtests --pytest --suite powercrud'
```

The coordinator passed 173 tests with no skips. PowerCRUD passed 1,240
tests across the main (1,203), minimal (5) and Bootstrap (32) selections.
There were 24 Bootstrap-only skips under the main settings and two
optional-dependency skips in the minimal selection. The main selection
deselected 115 tests.

#### F4 review follow-up

The reviewer accepted the task-access design and identified a synchronous
rollback gap. Bind built-in synchronous bulk reads, writes and transactions
to the same write alias. For update and delete through the normal views,
observe the first write, inject a failure and verify that all original rows
remain on a fresh connection.

Stamp the model label and operation into the execution identity from trusted
launch data. Show how to bind a manager subclass to the launch views and
progress route, how to grant `view_progress` and `request_stop` separately,
and what access ownerless tasks and administrators have by default.

The synchronous regression exercises the real bulk view's edit and delete
paths on an isolated routed SQLite alias without a task context. It observes
the first write inside the transaction, fails the second, checks the form error
and verifies both original rows on a fresh connection. Successful controls
verify the same alias for both writes. The subject test checks both built-in
operations against the retained identity and signed broker package, including
an attempted worker-argument override. The bound custom manager grants polling
using the subject and denies stop. [Delegation guide](../../../mkdocs/reference/async.md#access-to-task-progress)

The separate dev Compose coordinator and PowerCRUD commands above were
rerun for the review fixes. Coordinator passed 173 tests with no skips.
PowerCRUD passed 1,242 tests across the main (1,205), minimal (5) and
Bootstrap (32) selections, with 26 settings-specific skips and 115 main
selection deselections. The external reviewer confirmed at `9a36f6ce` that
both findings were resolved and F4 could close.

A future standalone launch API could let callers supply a trusted task
subject. Today PowerCRUD's built-in bulk jobs populate it through
`AsyncManager`. The standalone API addition is outside Phase F.

#### Cache-specific findings for the rest of Phase F

Fix new cache-specific findings in code when they can cause corruption, lost
updates, false completion or stop reports, or unauthorised actions. Document
cache-specific liveness, operator convenience and recovery findings in the
F6 inventory for G. Continue fixing store-independent defects in the phase
that owns them.

### Phase F5 — Verify authorised Request stop

- Lifecycle code decides stop acceptance and target, commit precedence, retry blocking and reported status. The store reads current state and conditionally persists the decision. Reuse the decision and lifecycle scenario tests in G with different store fixtures. Keep backend-specific concurrency tests for each implementation.

- Exercise an unrelated rollback error after an accepted stop and before a stop checkpoint. Verify **Failed**, preserved error details and blocked retry. Verify **Stopped** for rollback caused by acting on the stop, after safe release.
- Bind a request to the active execution and attempt. Verify that an accepted stop cannot result in a retry even with retries enabled, and that a stale request aimed at a previous attempt has no effect. Exercise stop before commit, commit winning the race, and an interrupted worker whose outcome is still uncertain. Verify that losing progress data cannot change confirmed status.
- Show **Stop requested** while the outcome is pending. Show **Stopped** after confirmed rollback, recorded outcome and safe release, and **Completed** when commit wins. Use synchronised automated checks for transaction ordering and run a browser walkthrough of both outcomes in each maintained template pack. Record the saved rows, reservation reuse or retention as applicable, and modal outcomes. [Shared stop acceptance](../0_async_hardening-notes.md#stop-request-acceptance)

#### F5 verification

The stop request uses the manager-bound progress URL and requires a separate
task-level grant. The reservation update orders stop against first claim and
retry. The worker stores matching rollback evidence and its cause, and release
has its own evidence. The PowerCRUD async reference documents the user action.

The automated Chromium selection passed eight tests each under
`tests.settings` (DaisyUI) and `tests.settings_bootstrap`. The stop scenarios
use the actual progress endpoint and write transaction. The test supplies the
queued modal and controls worker timing instead of starting a separate
cluster. It checks pending status, rollback after stop, commit winning after
the final checkpoint, and unrelated rollback. It checks the resulting book
and whether the matching reservation was released in all three cases.

The separate q2 delivery test runs the signed bulk update through the real ORM
broker, worker and monitor in the test process. It accepts stop after a save
inside the transaction, then verifies the original row, **Stopped**, released
ownership and receipt acknowledgement with retries configured.

Commands ran sequentially in dev Compose:

```bash
./runproj exec --command 'PYTEST_ADDOPTS="--no-cov -rs --tb=short" ./runtests --pytest --suite coordinator'
./runproj exec --command 'PYTEST_ADDOPTS="--no-cov -rs --tb=short" ./runtests --pytest --suite powercrud'
./runproj exec --command 'PYTEST_ADDOPTS="--no-cov -rs --tb=short" ./runtests --pytest src/tests/test_c5_bulk_reservations.py::test_bulk_retry_requires_transaction_evidence'
./runproj exec --command 'PYTEST_ADDOPTS="--no-cov -rs --tb=short -x" ./runtests --playwright src/tests/playwright/test_async_progress.py'
./runproj exec --command 'DJANGO_SETTINGS_MODULE=tests.settings_bootstrap PYTEST_ADDOPTS="--no-cov -rs --tb=short -x" ./runtests --playwright src/tests/playwright/test_async_progress.py'
```

The coordinator passed 185 tests with no skips. Both conditional admission
races assert the compatible result pairs. The worker-loss test advances the
lease and reconciliation deadlines, confirms unknown effects and checks that
the original reservation stays held and retry stays closed. In the F3
identity-only cluster test the replacement did not invoke its callable on one run with
a five-second claim window. The log timestamps straddled that window at
startup. Giving that case a 30-second window kept startup timing out of its
identity assertions, and the coordinator rerun passed.

PowerCRUD passed 1,246 server tests across the main (1,209), minimal (5)
and Bootstrap (32) selections. The main selection deselected 118 items and
skipped 24 Bootstrap-only cases. The minimal settings skipped two cases that
require missing or blocked optional dependencies. The focused ORM delivery
selection passed all three transaction cases.

Implementation commits are `8d4eea55` (coordinator) and `9dfebf2e`
(PowerCRUD and its stable documentation). The F5 review range starts at
`2922870a`.

#### F5 external review

The external reviewer reviewed `2922870a..dcdb1c29` on
`async_hardening/phase_F` and cleared F5 with no blockers. They verified from
the code that a stale target leaves a replacement attempt untouched, an
accepted stop blocks retry admission, and the result follows transaction,
attempt-end and release evidence. The review was read-only. The suite results
above are the separate implementation verification.

The optional modal follow-up now explains when the task has already started
and asks for a fresh stop request. The Chromium rollback case in both template
packs makes first claim win after the browser submits its queued target,
checks the notice and confirms the first click did not stop the new attempt.
The second click targets that attempt and the test verifies rollback and release.

### Phase F6 — Document the lifecycle and storage handoff

- Map the acquisition journal, registry, release checks, retirement and cleanup flags to the properties they protect. Keep exact ownership protection when the mechanism changes. Track result publication and external cleanup as separate failure and retry obligations. Preserve the existing completion hook's at-most-one callback-attempt contract unless retry and idempotency semantics are agreed explicitly.
- Hand off the proof for same-alias commit evidence and fencing. Before inferring rollback from a missing marker, G must show that the previous attempt can no longer commit. Preserve uncertainty for unsupported, external or nontransactional effects. Carry forward the redelivery identity horizon and key reuse decision, including safe handling when there is no finite bound.
- Record residual q2 callable-envelope coupling for future adapter work. At closeout map the diagram and specification to the implemented rules and test results. Distinguish controlled tests, real broker and worker results, and browser evidence.

#### Cache-compensation inventory

The inventory describes the handoff at `bbf98cef`. The G column gives the
intended disposition. G records the final decision and its evidence for every
row, including any approved retention.

| Mechanism | Guarantee today | Planned Phase G disposition |
| --- | --- | --- |
| Pending acquisition journal and internal release steps in `cleanup_pending` | Recover interrupted multi-key acquisition or release | Replace with atomic database acquisition and release. Preserve external cleanup obligations. |
| Task and membership registries, cache compare-and-swap and DatabaseCache raw SQL | Discover tasks and serialize cache record changes | Replace with database queries and conditional transactions. |
| Handover markers, including orphaned markers | Keep conflicting writes blocked while the original writer's effects are unknown | Replace with durable ownership and prove equivalent guarded handover. |
| Recovery after cache loss removes execution identity | Preserve uncertain receipts for operator review | Retain identity through the disposal window. Preserve safe handling of receipts unclassifiable for other reasons. |
| Cache-capacity validation | Reduce coordination record loss from culling | Remove coordination-specific validation. Assess display-only needs separately. |
| Permanent retirement keys and legacy key readers | Prevent unsafe reuse and read old coordination formats | Replace with durable lifecycle state and retention. Remove legacy readers after the drain. |
| Cache-backed execution ownership and deferred-submission authorisation | Establish the authorised execution and caller | Keep access decisions independent of cache. |
| Per-row stop checkpoint | Read the reservation for stop in addition to the ownership check during managed bulk writes | Count both reads in the F6 baseline. Verify G's query cost on representative large batches and preserve checkpoint ordering if the reads are combined. |
| Lifecycle decisions over the reservation record | Pure decisions read the current dictionary fields, including attempt-end, retry failure, effects, stop-caused rollback and release evidence | Identify the evidence fields G must supply through an equivalent record or a port of the decisions. Keep the pure decision tests and map the cache-backed tests to database fixtures. |
| Terminal evidence and publication | `accept_terminal` orders admission against force-close. `publish_terminal` copies admitted evidence into the public result record, and `_recover_terminal_record` can repair interrupted publication. | Replace both cache records. Inject publication failure after durable outcome admission and prove recovery without re-execution or extending public visibility. |
| Dispatch claim | `claim_completion_dispatch` claims one optional callback attempt. A crash after the claim can leave the callback undone. | Replace the marker with a durable claim. Test duplicate result delivery and interruption after claiming. Preserve one callback attempt unless a new contract is agreed. |
| External cleanup | `_cleanup_task_artifacts` releases exact resource versions, clears display and legacy artifacts, invokes dashboard cleanup and records progress in the cleanup journal. | Separate atomic resource release from external work. Interrupt after release, resume cleanup and check replacement ownership, dashboard state and callback count. |
| Submission and worker-start markers | `_record_submission_issue`, `_execute_reserved` and `_reconcile_task` distinguish uncertain submission, rejection and worker start. | Replace cached evidence. Race a late submitter response against the first claim and verify it cannot overwrite admitted work or close a newer execution. |
| Progress key as a retirement guard | `state._reclaim_task` treats progress-key presence as evidence that a writer may still be active, including a legacy task without a reservation. Progress text is display data. | Prove durable evidence rules out live admitted attempts and the cutover drain rules out outstanding legacy work. A known identity with unexpectedly missing reservation evidence is an inconsistency. Verify retirement when the display key is missing or stale, and verify it is blocked when authoritative evidence is inconsistent. |
| Wall-clock deadlines across hosts | `Reservations._live`, claim and reconciliation compare application wall-clock deadlines created on other processes. The worker's own cutoff uses monotonic time. Cross-host decisions assume bounded clock skew. | Use database time for cross-host deadline checks in the same conditional statement that decides expiry, claim or closure. Keep the worker's monotonic cutoff as a conservative margin. Exercise skewed application clocks and the actual database backends. |
| Legacy resource and active keys | `Reservations.conflicts`, `TaskCoordinator._launch` and cleanup honour older locks, task indexes and active markers during compatibility. | Verify the cutover drain, then remove legacy readers alongside the old store. Include tasks with interrupted cleanup in the drain evidence. |
| q2 result and callable envelope | `q2._prepare_delivery` wraps the callable and stamps the identity and deadline, `_bind_worker` validates the stamp, and the monitor and result lookup use q2 metadata. q2's optional result cache is also read by the adapter. | Carry the envelope coupling explicitly. Verify finality, receipt safety and reconciliation through real q2 delivery with optional result caching disabled or unavailable. A q2 result cache can serve display or optional result retrieval once coordination correctness no longer depends on it. |

Carry the F5 coverage forward using the following map. Keep each backend's
concurrency evidence identifiable.

| Current tests | G coverage |
| --- | --- |
| Coordinator `test_stop_decisions.py` | Keep the store-free target, idempotency and display decisions. Supply the same evidence from database fixtures in integration tests. |
| Coordinator `test_state_locks.py` | Re-express both first-claim and retry races, stop before monitor retry admission, stale attempt and worker loss with database reservations. Verify the matching reservation stays held while effects are unknown. |
| PowerCRUD `test_async_polling.py` | Exercise the same owner, delegate, CSRF, stale execution and response rules with database-backed identity and admission. |
| PowerCRUD `test_c5_bulk_reservations.py` | Drive the real q2 ORM receipt through rollback after stop, ordinary rollback and committed reporting failure. Check saved rows, retry, receipt acknowledgement and matching resource release. |
| PowerCRUD Playwright `test_async_progress.py` | Keep both template packs. Exercise stale queued cancellation and a fresh attempt target, stop-caused rollback, unrelated failure, and commit while the stop is pending. Check the saved row and reservation release in the same run. |

If a reservation disappears while its handover marker survives, the marker
can keep blocking writes. Existing cleanup and override require the matching
reservation. Defer recovery tooling to G. Any manual intervention requires
evidence that the original writer can no longer write and an audit of the
exact marker removed. A resource key can contain several markers, so removing
the whole key can remove another writer's protection.

#### Reproducible F6 baseline

Baseline source commit `bbf98cef1c7d22193a60af6be5fec4cb409c177a`.
The earlier F1 figures remain in the lifecycle contract. Count every physical
line, including comments and blanks, in tracked Python files under
`packages/django-task-coordinator/src/task_coordinator/` at the measured
commit. Include migrations and package initialisers. Exclude tests, examples,
packaging files and PowerCRUD source from the line total. Reproduce with
`git ls-tree -r --name-only <commit> <source-directory>`, reading each
`.py` blob with `git show <commit>:<path>` and counting records with
`awk 'END {print NR}'`.

| Module | Lines | Module | Lines |
| --- | ---: | --- | ---: |
| `__init__.py` | 5 | `apps.py` | 19 |
| `cache_operations.py` | 166 | `config.py` | 63 |
| `context.py` | 151 | `exceptions.py` | 32 |
| `lease.py` | 83 | `lifecycle.py` | 79 |
| `manager.py` | 1,607 | `q2.py` | 1,317 |
| `reconstruction.py` | 123 | `reservations.py` | 598 |
| `state.py` | 476 | `tracking.py` | 306 |
| `types.py` | 294 | `write_protection.py` | 131 |
| `write_guard/__init__.py` | 1 | `write_guard/apps.py` | 10 |
| `write_guard/models.py` | 10 | `write_guard/migrations/__init__.py` | 1 |
| `write_guard/migrations/0001_initial.py` | 19 | **Total, 21 files** | **5,491** |

Count distinct top-level field names per persisted record type, across reads
and writes, including legacy readers and diagnostic fields. Count each name
once within its record type. Exclude nested dictionary fields, the adapter's
CAS revision envelope, and application result contents from this field
comparison. List variant shapes under the same record type.

| Record | Field count | Fields or value shape |
| --- | ---: | --- |
| Reservation identity, admission and time | 11 | `owner`, `execution`, `state`, `deadline`, `envelope_deadline`, `attempt`, `attempt_count`, `admitted_attempts`, `attempt_ended`, `ended_at`, legacy `was_running` |
| Reservation ownership, release and cleanup | 9 | `resources`, `pending`, `guarded_alias`, `write_guards`, `handover_resources`, `release_override`, `released`, `cleanup_pending`, `cleanup_mode` |
| Reservation stop, retry and result | 9 | `stop_request`, `stop_rollback`, `retry_eligible`, `retryable`, `retry_failure`, `terminal_completion`, `effects`, `conflicting_effects`, `closed_reason` |
| Retained task identity | 5 | `version`, `task_key`, `manager`, `coordination`, `execution`. Execution ID and locator are nested. |
| Retained terminal record | 12 | `version`, `task_key`, `execution_id`, `execution_outcome`, `business_outcome`, `status`, `reason`, `finished_at`, `expires_at`, `details`, `truncated`, `unrepresentable`. Legacy v1 has only `version`, `finished_at` and `expires_at`. |
| Unresolved result marker | 5 | `version`, `task_key`, `execution_id`, `reason`, `observed_at` |
| Dispatch claim | 4 | `version`, `task_key`, `execution_id`, `claimed_at` |
| Retirement marker | 5 | `version`, `task_key`, `expired_at`, `phase`, temporary `identity` |
| Ownership, membership and other markers | — | Resource owner is a task/owner/operation tuple. Handover and membership map owner-specific entries. Task index and legacy trackers use sets. Submission issue, worker-start and temporary access use scalar or principal values. Count these under their key families. |

The reservation total is **29 fields**, including `state`. Six stored state
labels appear in current transitions or compatibility branches
(`queued`, `running`, `stopped`, `rejected`, `terminal`, `closed`) plus
the legacy `expired` label. The contract's *Ended*, *Retry eligible* and
*Ownership lost* are interpreted from the row and evidence. They are not three
additional stored labels.

Count one logical key family per constructor or distinct legacy layout,
independent of namespace, hash, execution ID, or backend. Submission with or
without an execution is one family. Exclude probe keys, lock files used to
implement file-cache CAS, and pure display payloads. Count a mixed-use key if
its presence affects correctness.

| Owner and source path | Count | Key families |
| --- | ---: | --- |
| `reservations.py`, `Reservations` | 4 | Reservation, per-resource owner, per-resource handover marker, versioned active registry |
| `state.py`, key constructors | 8 | Identity, task index, retirement, finished, unresolved, dispatch, submission issue, worker started |
| Legacy layouts in `manager.py` and `reservations.py` | 3 | Legacy active registry, per-task conflict tracker, per-model/resource conflict key |
| PowerCRUD `async_progress.py` and `AsyncMixin` | 1 | Temporary submission access before execution identity is attached |
| `state._reclaim_task` / `TaskCoordinator.get_progress` | 1 | Progress key, counted solely for its retirement guard |
| **First-party total** | **17** | q2's optional result cache is an external dependency recorded separately. |

For a healthy managed write, source inspection gives **two reservation reads
per ordinary row checkpoint**. `WorkerLease.check` reads via
`Reservations.owns`, followed by `Reservations.stop_requested`. The final
checkpoint makes those reads plus one read per reserved resource.
Lease renewal runs separately and conditionally updates the reservation
after checking the matching resources. Initial transaction and guard
acquisition checks, retries and contention are additional. These are logical
reads from the current code. G's workload measurements should record actual
queries and timings for the same checkpoints.

#### F6 transition evidence

This cross-check uses the code at `bbf98cef` and the recorded F2–F5
verification. The policy remains in the [lifecycle contract](phase_F_lifecycle_contract.md).
In the implementation, `stopped` is an ended worker record. Retry eligibility
uses flags on that record. Lease loss is inferred from the deadline and
matching evidence. A closed record can retain both an unresolved outcome
and a release obligation. The cache currently reuses its reservation
deadline field across waiting, running and ended states.

| Transition | Implementation path | Evidence and limits |
| --- | --- | --- |
| T1 Prepare | `Q2Adapter.submit`, `q2._prepare_delivery`, `TaskCoordinator._launch` and `Reservations.prepare` bind identity and reserve before submission reaches the broker. | [F2 acceptance](#acceptance-results) covers late/uncertain submission in coordinator tests. |
| T2 Reject, expire or cancel | `begin_close`, `invalidate_expired_queued` and `lifecycle.request_stop` use zero-claim evidence on the reservation. `claim` can screen an expired delivery before admission. | F2 controlled expiry orders, [F3 separate-worker receipt disposal](#separate-worker-acceptance), and [F5 first-claim race and queued POST](#f5-verification). |
| T3 Claim | `q2._execute_reserved` calls `Reservations.claim` and confirms renewal before the callable runs. Claim advances a matching attempt on the reservation revision. | F2 concurrent claims, F3 separate workers with a shared receipt, and F5 stale queued/retry targets. |
| T4 Renew or suppress | `WorkerLease._run` and `Reservations.renew` check exact resource versions. `claim` suppresses an active duplicate ahead of disposal. | F2 controlled cache renewal faults and a worker continuing past the claim deadline. F3 real broker receipts remained held during ownership loss. |
| T5 Request stop | PowerCRUD's `progress_view` checks the separate action grant and target. `request_task_stop` binds identity, and `lifecycle.request_stop` orders stop against claim and retry. | [F4 access and write-boundary evidence](#phase-f4--approve-access-and-verify-transaction-boundaries), F5 HTTP and decision tests, and both browser packs including the subsequent stale-cancel message. |
| T6 Attempt ends or ownership is lost | `q2._post_execute_in_worker` records attempt end through `Reservations.stop`. `running_lease_expired` and `close_unresolved` drive later reconciliation. | F2 started-attempt expiry and worker loss. F5 controlled worker loss after accepted stop retained the reservation and unknown effects. |
| T7 Authorise retry | `retry_permitted` checks effects or explicit replay coverage. `Reservations.stop`, `allow_retry` and `claim` check admission and attempt identity. | F2 q2 rollback retry and post-commit reporting error. F5 controlled stop versus retry in both orders and real q2 stop with retry configured. |
| T8 Admit outcome | `_retain_final_completion` calls `accept_terminal` before `publish_terminal`. `bulk_write_transaction` supplies effect evidence on the write connection. | F2 admission versus force-close and publication recovery. F4 routed rollback, then F5 controlled commit and rollback with stop pending. An interruption before durable effect evidence can leave uncertainty. |
| T9 Release and close | `can_release`, `release_closed`, `_resume_cleanup` and `finish_cleanup` separate safe release from cleanup. F5 reads positive release evidence for **Stopped**. | F2 PostgreSQL separate-connection handover and real HTTP single-row conflicts. F5 verifies release in the browser and real ORM q2 worker/monitor tests. |
| T10 Operator closes admission | `force_cleanup_task` orders closure through `begin_close`. An explicit override records actor, reason and matching ownership before release. | [F2 guarded handover and operator release](#guarded-handover-and-operator-release), including an unguarded worker loss retaining its reservation. |
| T11 Late or conflicting evidence | `record_effects` retains evidence by admitted attempt and records conflicts without overwriting known effects. Matching late attempt end and `clear_resolved_handover` can establish safe release. | F2 late commit and closure checks. G must prove durable late evidence handling across the same transaction boundary and retention window. |
| T12 Reconcile deadlines | `_reconcile_task` recovers retained publication or looks up q2 evidence. `close_unresolved` uses the reservation deadline plus a TTL, or the end time plus two TTLs. Claim independently checks envelope eligibility. | F2 controlled ended-attempt expiry and late outcome. F3 deadline and missing-identity delivery. Production timing and independent deadline storage are G decisions. |
| T13 Protect receipts before claim | `q2._bind_worker` and `Reservations.claim` classify delivery. `_matches_orm_receipt` verifies the signed broker row before suppressed acknowledgement. | F3 separate workers and monitor cover shared, stale, expired and unclassifiable receipts, result retention and cache culling. They establish ORM broker behaviour for the tested configurations. |

The evidence distinguishes the F2 controlled separate-connection write
ordering, F3 separate qcluster processes, F4 routed transaction and access
tests, and F5 modal tests with controlled workers. F5's in-process ORM broker,
worker and monitor test separately establishes the real q2 stop path.
No suite or production benchmark was run as part of the F6 documentation
closeout. The comparison is a source baseline, with runtime results linked
to the runs that produced them.

#### Phase G acceptance

1. Resolve every inventory row through deletion or retention with a written justification approved by the user.
2. Publish the before-and-after measurements and demonstrate zero cache-dependent correctness paths, including authorisation.
3. Delete the cache-backed coordination store as a fallback. Any exception requires explicit user approval and a stated reason.
4. Before using absence of a commit marker as rollback evidence, show that the marker and covered writes share the actual write transaction and that the old attempt can no longer commit. Exercise stale writers on both sides of handover, matching and mismatched database aliases, and replacements that take the required guards. Keep unsupported, external or unproved effects uncertain. Retain WriteGuard until replacement protection is demonstrated.
5. Prove the receipt identity horizon and key reuse rules with the real broker. If the horizon is unbounded, verify that an arbitrarily late delivery cannot act on a replacement identity. Test active and uncertain receipts separately from public result expiry. Validate recovery of interrupted publication and external cleanup, and preserve the callback dispatch claim independently of both.
6. Record the database-fixture equivalents of the F5 tests listed above and compare ownership/stop checkpoint costs on representative batches. Record the actual backends, isolation and routing tested. G owns schema, production timing and retention values, guard consolidation, and orphaned-marker recovery design.

#### F6 external review

The reviewer cleared `bbf98cef..33adefac` with no blockers after checking the
documentation against the source baseline. No additional runtime verification
was performed in that review. The inventory now includes the cross-host
clock dependency and spells out the retirement proof.

Carry two design suggestions into the G review:

1. Evaluate using a lock on the attempt or reservation row in the
    application's write transaction. Reconciliation would take the same
    lock before checking the commit marker. The protocol must also recheck
    admission under the lock and durably prevent an old attempt from
    starting or re-entering after reconciliation. Prove the alias, isolation,
    lock and visibility behaviour on each supported backend. Treat
    `select_for_update()` as a candidate on backends with suitable row locks.
    Establish equivalent exclusion separately where row locking differs.
2. Consider storing the contract's states directly. Report the proposed
    reservation field count against F6's 29 fields using the same counting
    rules. Identify which compatibility flags disappear and retain the
    attempt, effect, release, publication and cleanup evidence the contract
    needs.
