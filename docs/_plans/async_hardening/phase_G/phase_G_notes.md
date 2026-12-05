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

PostgreSQL is the verification scope for Phase G and Phase H. Record versions, isolation, aliases and actual routing, independent connections or processes, lock acquisition and wait outcomes, marker visibility, committed rows, and the point at which the old attempt is barred. Show claimant and recovery winning in turn, concurrent replacements, alias mismatch, rollback or commit uncertainty, and stop and renewal while a write holds the gate. Check deadline predicates against the database clock. The external reviewer checks the protocol in G1 and the observed proof in G2–G3. [Database verification scope](../0_async_hardening-notes.md#database-verification-scope)

| Backend or arrangement | Proposed evidence requirement |
| --- | --- |
| PostgreSQL | Use one configured coordinator alias per deployment for coordinator state and guarded writes. Verify `default` and a named alias as separate deployment configurations, with mismatched routing rejected. Prove exclusion, post-wait marker visibility and durable fencing with separate connections on the selected isolation level. Include overlapping batches and lock timeouts. Record the backend and driver used. H repeats release acceptance on PostgreSQL. [Agreed B4 scope](phase_G_g1_design_draft.md#g11--what-the-coordinator-promises) |
| Other guarded-write configurations | Reject unsupported configurations explicitly. Any future support claim requires equivalent concurrency evidence. |
| Guarded application write routed away from the coordinator alias | Reject before that write and roll back any partial covered changes. Broker delivery can have its own alias or store and has separate receipt tests. |

Before product code starts, the user approves the supported backend and routing scope, transaction and recovery approach, unsupported-configuration behaviour, and the state representation. The reviewer records which database behaviours still require runtime proof. `select_for_update()` and the lock layout are design candidates.

#### G1 external review follow-up

The reviewer accepted the single coordinator alias (B4) at `58f36c31`. The revised draft pins reads to that writable alias and records the rejection policy for guarded writes routed elsewhere. It addresses the three remaining findings for reviewer confirmation. The guarded override must fence the writer before release (B1). A cascading delete must protect the complete set of affected protected records or refuse the delete (B2). First-use creation must commit separately under fail-fast exclusion, including for dynamic descendants (B3). The draft also treats a failed lock acquisition as unacquired, takes the database time after acquiring the required locks, and keeps Read Committed explicit. The proof matrix specifies PostgreSQL behavioural tests using the ORM. [G1 design and proof matrix](phase_G_g1_design_draft.md#proof-required-before-adopting-the-design)

### G2 — Build and verify durable coordination

Make preparation and exact-owner release atomic across resource rows. Protect an execution and attempt against late submission responses, duplicate claims, expired admission, stale renewal, stale stop and old cleanup. Start from the [F6 transition map](../phase_F/phase_F_notes.md#f6-transition-evidence) and [F5-to-G test map](../phase_F/phase_F_notes.md#cache-compensation-inventory). Keep the store-free stop decisions and record the database-fixture equivalents. Test rollback of partial acquisition, replacement during lease loss, conflicting and disjoint operations, repeated or dynamic descendant coverage, and outcome admission racing operator closure. Keep reads observational.

Store trusted principal, manager and operation subject for PowerCRUD's access checks even during deferred submission. Preserve separate progress and stop permission checks, CSRF and exact execution/attempt targeting. Test owner, delegated grant, denied caller and stale execution over HTTP. In both template packs, verify queued cancellation losing first claim, accepted stop followed by rollback, an unrelated failure and a commit while Stop is pending. Inspect saved data and matching release alongside status. Exercise the Authors demo and the no-payload polling scenario using the database-backed path.

Retain and audit the explicit release override where proof is unavailable. Record the actor, time, reason, exact execution, attempt and resources, plus outstanding uncertainty. G3.2 covers reconciliation of stranded protection. Avoid repairing or deleting an entire resource's protections when only one owner's evidence can be resolved.

### G3 — Set policy and prove recovery and replacement

Record separate purposes, values and owners for queue and envelope admission, lease and renewal, attempt budget and retry, outcome reconciliation, publication and result visibility, and identity retention. Use database time in the same conditional statement that decides a cross-host expiry, claim or closure. Keep a conservative local monotonic worker cutoff. Exercise fast and slow application clocks and checks near the deadline on the actual backends. Show a healthy admitted worker can finish while renewing beyond the envelope's claim deadline.

Determine the supported q2 redelivery and disposal window before setting identity retention or task-key reuse. Use an immutable execution identity so a late delivery referring to an earlier execution cannot act on a replacement sharing its task key. If no finite horizon is proved, preserve identity or a durable tombstone as required by the chosen policy, or demonstrate durable rejection of arbitrarily late deliveries without sacrificing receipt safety. Test active or possibly active shared receipts, known-final and stale receipts, and unclassifiable legacy or missing-identity receipts through real q2 broker and separate worker/monitor runs, including with optional result caching disabled or unavailable. Record receipt dispositions and counts requiring operator intervention. Public result expiry and envelope expiry are independent of safe receipt acknowledgement.

Retire tasks only when durable evidence excludes live admitted attempts and pending protection that would make retirement unsafe. Test live and final tasks with absent or stale progress keys. A known identity missing expected reservation evidence is an inconsistency. Block retirement and record the evidence for operator investigation. For legacy work, document the drain checks for queued, running, retryable and unacknowledged receipts and interrupted cleanup before removing readers from the release path. H rehearses and executes that drain. Use exact-owner recovery for stranded protection and record the old writer's exit or fence proof before ordinary release.

| Obligation | Expected recovery and recorded evidence |
| --- | --- |
| Outcome publication | Interrupt after canonical outcome admission. Recover public status from the durable outcome without rerunning the job or extending the original visibility deadline. Record the repeated publication result and prove that force-close and late evidence follow T8–T12. |
| Completion callback | Preserve a durable claim for at most one callback attempt. Inject interruption after claim and duplicate delivery. Record callback counts. An interruption after claim can leave the callback undone. Any retry contract requires separate user agreement on idempotency and failure semantics. |
| Resource release and external cleanup | Release matching resource ownership atomically when safe. Interrupt after release, resume external work, and verify replacement ownership, dashboard state, display artifact cleanup and independent callback count. Record the durable obligation and how recoverable cleanup steps are repeated safely. |

Keep WriteGuard until replacement protection is demonstrated and reviewed. Consolidation is eligible only when the replacement covers the same resources and write aliases for managed and single-record workflows, resolves the stale-worker cases and preserves exact-owner cleanup. The user approves the disposition after G3.4. The user also approves the deadline values, supported broker assumptions, redelivery and reuse policy, and operational recovery rules before they are made defaults.

### G4 — Measure resource and query costs

Use comparable datasets and settings for the pinned baseline and the candidate. Include small and large batches, disjoint and overlapping resources, mixed resource types, dynamic descendants, retries, stop and reconciliation. Include checkpoints at ordinary rows and at final commit. F6 counted two logical reservation reads per ordinary row and two plus one per reserved resource at the final checkpoint, with renewal and guard work additional. Measure actual queries and elapsed time rather than assuming logical reads correspond to database calls.

Record commits, backend and alias, isolation, broker and cache setup, data size, batch boundaries, query counts and timings, lock waits and timeouts, and connection usage during job, heartbeat and reconciliation. Check backend parameter limits and transaction-wide atomicity when batching. Measure connection lifetime across long-lived workers, connection failure and reconnection. Record the effect of each material change and re-run ordering, ownership and rollback tests when it changes checkpoint, lock or transaction behaviour.

### G5 — Close the F6 inventory and verify removal

Use the evidence map below with the [canonical F6 inventory](../phase_F/phase_F_notes.md#cache-compensation-inventory). At closeout, enter a disposition, justification, replacement code, evidence and user approval for each row. The mapping is preliminary and records no approvals.

| F6 mechanism | Planned disposition and evidence |
| --- | --- |
| Pending acquisition journal and internal release steps | G2.1 and G3.3 replace internal cache compensation with atomic acquisition and release. Preserve external cleanup separately. |
| Registries, cache CAS and DatabaseCache raw SQL | G2.1 replaces them with conditional database operations and queries. Show concurrent members survive unrelated changes. |
| Handover markers, including orphaned markers | G2.2–G2.3 and G3.2–G3.4 prove durable write exclusion and exact-owner recovery. |
| Identity loss after cache loss | G3.1 proves durable receipt classification with missing cache and safe handling of genuinely unclassifiable deliveries. |
| Cache-capacity validation | G5.2–G5.3 removes coordination validation and checks any display-only settings separately. |
| Permanent retirement keys and legacy readers | G3.1–G3.2 proves retention and safe retirement. G5.3 records reader removal and the H drain dependency. |
| Execution ownership and deferred-submission authorisation | G2.1 and G5.2 prove access based on durable identity and trusted grants even before delivery. |
| Per-row stop checkpoint | G2.2 and G4 compare costs and preserve stop and ownership ordering. |
| Lifecycle decisions over reservation fields | G1.3 and G2.1–G2.2 map the evidence needed by T1–T13 and preserve the pure tests and database-fixture equivalents. |
| Terminal evidence and publication | G2.2 and G3.3 prove admission against force-close and independent result publication recovery. |
| Dispatch claim | G3.3 proves a durable claim and at most one callback attempt. |
| External cleanup | G3.3 proves recovery after atomic release without changing replacement ownership. |
| Submission and worker-start markers | G2.1 proves late submission responses cannot clobber an admitted or newer execution. |
| Progress key as a retirement guard | G3.2 proves missing and stale display cache have no authority and durable inconsistencies block retirement. |
| Cross-host wall-clock deadlines | G3.1 proves database-clock conditional decisions and conservative local monotonic cutoffs. |
| Legacy resource and active keys | G3.2 and G5.3 document the drain prerequisite, including interrupted cleanup, and verify absence of legacy readers on the release path. |
| q2 result and callable envelope | G3.1 and G3.3 verify real receipt safety and outcome recovery with the optional result cache disabled or unavailable. Record retained q2 coupling and any optional retrieval use. |

Publish the comparison at named commits against F6's **5,491 lines in 21 coordinator Python files**, **29 reservation fields**, and **17 first-party correctness key families**, plus the separately tracked q2 result cache. Follow the [F6 counting rules](../phase_F/phase_F_notes.md#reproducible-f6-baseline), report other record counts and moved responsibilities, and pair the source counts with G4 workload results. Audit all correctness paths from launch and access to retirement. Run cache absent or unavailable, evicted and stale-cache scenarios, including deferred authorisation and polling without progress, and confirm that failures or stale values affect only optional display or retrieval. Keep observational polling free of lifecycle writes. Verify the final tree has no cache-backed coordination fallback, with any exception explicitly approved and justified by the user.

## Recommended implementation sequence

| Chunk | Work and dependencies | Evidence required to advance |
| --- | --- | --- |
| 1. Agree the protocol | G1.1–G1.3. Start with the routed write and recovery boundary. | Reviewer findings and user approval of the gate, state and support scope, with backend proof cases identified. |
| 2. Build the database store and prove write safety | G2.1–G2.3 after G1. Keep existing safeguards while proving replacements. | Database-fixture lifecycle results and separate-connection write/recovery races on the agreed backends. Show atomic acquisition, safe replacement, no stale commits after fencing, and cross-path exclusion. |
| 3. Prove deadlines, delivery and recovery | G3.1–G3.4 against the new store. Agree policy values as evidence becomes available. | Clock and retirement tests, real broker receipt and reuse runs, and separate outcome publication, callback and cleanup fault results. Reviewer records the replacement proof and the user approves the guard disposition. |
| 4. Measure and tune | G4.1–G4.2 after the recovery path is complete. Capture comparable baseline runs before changing the measured paths. | Costs recorded on the agreed backends, material limits addressed and affected correctness cases rerun. If retirement changes a measured path, repeat that measurement on the final tree. |
| 5. Retire cache coordination and close | G5.1–G5.3 after the safety and cost evidence. Verify the final candidate after removing fallback and applying the approved guard disposition. | Approved disposition for every inventory row, published comparison, and cache-independent correctness and authorisation. Record the drain prerequisites for H. |

For each verification run, record the commit, backend and isolation, route and connection arrangement, test or workload invocation, expected and observed result, and evidence link. Identify controlled concurrency and fault tests, real separate-worker/q2 tests and browser checks in the evidence record. Production rehearsal and release evidence go in Phase H.
