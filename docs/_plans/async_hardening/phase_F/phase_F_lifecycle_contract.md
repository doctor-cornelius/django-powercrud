# F1 — Lifecycle contract

**Approved on 2 December 2026.** The state–event matrix specifies the required behaviour. The evidence fields describe facts the implementation must establish. [Phase F plan](phase_F_plan.md)

## Cache-era baseline

Source inspection at `2dabc8e9`. Line counts are for whole files and serve as a reference for the Phase G simplification comparison.

| File | Lines | Current responsibility and mechanisms |
| --- | ---: | --- |
| `manager.py` | 1,437 | Prepares identity, reserves resources and registers the launch before q2 delivery. Records uncertain submission. Reconciliation combines retained outcome, submission, reservation and q2 evidence. Force cleanup closes the reservation and records an unknown outcome when terminal evidence is absent. Cleanup releases resource keys, removes progress and updates tracking before completing the journal. |
| `reservations.py` | 388 | Holds `queued`, `running`, `stopped`, `expired`, `rejected`, `terminal` and `closed` records. Compare-and-swap operations protect the owner token, attempt and claim count, registry membership, pending acquisition journal and owner-specific release. Flags include `was_running`, `retry_eligible`, `retryable` and `cleanup_pending`. One deadline covers queue admission, running ownership and the window after an attempt ends. Ownership reads can write expiry. |
| `q2.py` | 1,155 | The pre-enqueue signal binds execution identity and substitutes the worker callable. The worker claims before invoking the callable. The adapter suppresses duplicate delivery, records attempt end and derives q2 finality separately from the business outcome. Suppressed acknowledgement depends on a readable terminal snapshot. |
| `state.py` | 461 | Retains versioned identity, submission and worker-start markers, unresolved evidence, terminal snapshots, the completion dispatch claim, task index and retirement markers. Terminal visibility can expire separately from cleanup. |
| `lease.py` | 83 | Renews running ownership and detects sustained loss. Worker checks consume the lease evidence. |
| `write_protection.py` | 78 | Opens the application transaction on the selected alias, uses optional WriteGuard permits for cooperating writers and checks ownership before leaving the protected transaction. |

The original audit reproduced DatabaseCache culling and managed rollback when the ownership check detected loss. E4 replayed all six backend checks, including injected renewal failure and controlled WriteGuard handover. E3 and the E4 example separately demonstrated normal q2 delivery. The started-then-expired misclassification and acknowledgement dependency are visible in the source. F2 and F3 own their runtime verification. [Review evaluation](../review_post_D/review_evaluation.md) · [E4 evidence](../phase_E/phase_E_notes.md#phase-e4--repeat-the-baseline-and-close-issue-13)

## Identity and evidence

| Fact | Meaning |
| --- | --- |
| Task key, execution and attempt | The caller's handle, one submission, and one successful claim of that submission. Redeliveries refer to the execution. Each successful claim grants a fresh attempt identity. |
| Claim count and admission | Claims only increase. A trustworthy matching record with zero claims and closed admission establishes **never started**. Missing identity proves neither started nor never started. Admission never reopens after closure. |
| Stop target | A named attempt, or the execution when cancelling before the first claim. An accepted stop blocks further claims of the execution. A request naming a stale attempt has no effect. |
| Attempt effects and business result | Effects are unknown, confirmed commit, confirmed rollback or other known effects. Keep evidence per attempt, and distinguish it from the callable's return, business result and q2 finality. |
| Transaction and release evidence | Whether the attempt can still write, whether same-resource writer handover is protected, and whether the matching reservations have been released. |
| Publication and cleanup | Track result publication and external cleanup independently of the canonical outcome. Preserve the existing at-most-one callback-attempt contract. |
| Envelope expiry and receipt | A verified absolute claim deadline bound to the execution, and evidence about whether acknowledgement could consume a receipt still in use by an admitted attempt. |

Queue wait limits the first claim. Retry admission and envelope eligibility also have finite windows independent of result retention. The running lease governs ownership. **Phase F adds no coordinator runtime cap by default.** An admitted attempt can keep renewing a valid lease after the claim window closes, subject to its configured execution backend timeout. The publication window triggers reconciliation, and a bounded reconciliation window ends admission when finality remains unresolved. F exercises these rules with controlled deadlines. G sets production timing and retention values.

## States and transitions

**Queued** includes prepared launches with uncertain submission. **Running** has one admitted attempt. **Ended** means matching evidence establishes that the worker attempt has ended, though effects or q2 finality may remain unknown. **Ownership lost** means the lease is unavailable and the attempt's end is unproved. **Retry eligible** permits one new attempt under the retry guard. **Outcome recorded** retains a canonical result and ends admission. **Closed** also ends admission and can retain unknown effects, reservations and unfinished publication or cleanup obligations.

| ID | Event and applicable state | Guard and disposition |
| --- | --- | --- |
| T1 | Prepare → Queued | Bind execution identity and matching reservations before delivery. A late or uncertain submitter response cannot overwrite worker evidence. |
| T2 | Queued → Closed on rejection, expiry or cancellation | Definite rejection, elapsed queue deadline, or an authorised cancellation while still queued. Contend with first claim on the same guard. Require a matching record with zero claims. Release matching reservations and retain the reason. |
| T3 | Queued or Retry eligible → Running | Require matching identity, open admission, an eligible unexpired envelope, applicable deadlines, valid ownership and no accepted stop. Grant one fresh attempt and retain ownership. |
| T4 | Renew or receive a duplicate | Renew only the current running attempt with verified ownership. During a live or possibly live attempt, suppress duplicates without consuming its receipt. Follow the delivery rules below. |
| T5 | Stop in Running, Ended, Ownership lost or Retry eligible | Match the execution and its current or most recent attempt as applicable. In Running, Ended or Ownership lost, record the stop and block retry. In Retry eligible, close admission if the stop wins against the next claim. Leave a terminal execution unchanged and return its current status. |
| T6 | Running → Ended or Ownership lost | A matching attempt-end report goes to Ended. Lease loss starts reconciliation. Use Ownership lost when safe attempt-end evidence is missing. Neither expiry nor an exception establishes rollback. |
| T7 | Ended → Retry eligible | Require matching evidence that the earlier attempt ended and can no longer write, an open retry window and remaining attempt budget, q2 retry policy and no accepted stop. Require either positive evidence of no committed effects or an explicit safe-replay declaration covering the prior effects. A confirmed commit always blocks retry. |
| T8 | Running, Ended or Retry eligible → Outcome recorded | Require matching current-attempt evidence and sufficient execution finality. Retain the outcome even if publication fails. A confirmed commit closes retry admission even if reporting fails. |
| T9 | Outcome recorded → Closed, or finish release in Closed | Retain the outcome. Release matching reservations after safe handover is proved or an authorised override is recorded. Retry eligible publication and external cleanup independently. |
| T10 | Operator closes open admission | Order against claim and canonical outcome admission. Preserve any known outcome. Record uncertainty when effects are unknown. Closing admission does not itself release reservations. |
| T11 | Late or conflicting evidence | A trustworthy matching attempt-end report can move Ownership lost to Ended. While Closed or Outcome recorded, preserve admission and canonical result, and add matching evidence that can resolve previously unknown effects or establish release safety. Keep old attempts' evidence separate. Flag conflicting known evidence for investigation. Late evidence after closure cannot trigger a callback or retry. |
| T12 | Publication, reconciliation or retry deadline | Publication delay triggers reconciliation. Admit finality only under T8. Close admission on reconciliation or retry expiry, preserving existing evidence and release obligations. |
| T13 | Classify delivery before claim | Apply receipt protection before disposal and expiry before T3. A known-final or positively stale receipt can be acknowledged when this cannot consume an admitted attempt's receipt. Suppression does not invoke the callable, callback or cleanup. |

### State–event matrix

Each cell shows the effect when the corresponding transition guard passes. **Same** keeps the primary state and can still record evidence or set a flag. **—** means the event has no lifecycle transition from that state. **New** means a fresh submission before preparation. A missing record on delivery is handled by T13.

| Event | New | Queued | Running | Ended | Ownership lost | Retry eligible | Outcome recorded | Closed |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| T1 Prepare | Queued | — | — | — | — | — | — | — |
| T2 Reject, expire queue wait or cancel before first claim | — | Closed | — | — | — | — | — | — |
| T3 Claim eligible delivery after T13 | — | Running | — | — | — | Running | — | — |
| T4 Renew or suppress a duplicate of a live or possibly live attempt | — | — | Same, renew or suppress | — | Same, suppress | — | — | — |
| T5 Request stop (queued cancellation uses T2) | — | — | Same, record stop | Same, block retry | Same, block retry | Closed, if stop wins | Same, return status | Same, return status |
| T6 Attempt ends or lease is lost | — | — | Ended or Ownership lost | — | — | — | — | — |
| T7 Authorise retry | — | — | — | Retry eligible | — | — | — | — |
| T8 Admit final outcome | — | — | Outcome recorded | Outcome recorded | — | Outcome recorded | — | — |
| T9 Release or finish cleanup | — | — | — | — | — | — | Closed | Same, finish matching release or cleanup |
| T10 Operator closes open admission | — | Closed | Closed | Closed | Closed | Closed | — | — |
| T11 Record late or conflicting evidence | — | — | Same, record or flag evidence | Same, record or flag evidence | Ended on matching end evidence, otherwise same | Same, record or flag evidence | Same, preserve result | Same, preserve closure |
| T12 Publication, reconciliation or retry deadline | — | — | — | Same or Closed | Same or Closed | Same or Closed | — | — |
| T13 Classify delivery and protect receipt | No claim | Screen for T3 | Protect active receipt | No claim | Protect potentially active receipt | Screen for T3 | Acknowledge when safe | Acknowledge when safe |

T13 runs before T3 in every state. Where no claim is allowed, suppress the delivery unless it is known-final or positively stale and safe to acknowledge. T12 can trigger reconciliation without a state change. Reconciliation can admit an outcome through T8 or close admission when its deadline is reached. The T11 cells apply only to evidence that can be associated with an attempt, and a matching end report from the current running attempt follows T6.

### State diagram

```mermaid
flowchart LR
    Start[New submission] -->|T1 Prepare| Q[Queued]
    Q -->|T3 Claim| R[Running]
    R -->|T6 Attempt ends| E[Ended]
    E -->|T8 Admit outcome| O[Outcome recorded]
    O -->|T9 Release and close| C[Closed]
    Q -.->|T2 Reject, expire or cancel| C
    R -.->|T5 Record stop and block retry| R
    R -.->|T6 Lease lost| L[Ownership lost]
    L -.->|T11 Matching end evidence| E
    L -.->|T12 Reconciliation expires| C
    E -.->|T7 Authorise retry| A[Retry eligible]
    A -.->|T3 Claim retry| R
    A -.->|T5 Stop or T12 Retry expires| C
```

The diagram highlights the main path and common exits. The matrix covers the full set of transitions, including operator closure and events that leave the state unchanged.

The state names describe the approved behaviour. The F6 implementation
map records how the cache-era code represents ended attempts, retry
eligibility, ownership loss and cleanup, and where G still needs proof.
[F6 transition evidence](phase_F_notes.md#f6-transition-evidence)

### Envelope and receipt rules

- Protect an admitted attempt's receipt first, including when the attempt may still be using it after lease loss. Suppress the duplicate without acknowledgement if disposal could consume that receipt. A known-final execution can be acknowledged independently of result visibility once that protection is satisfied.
- For any other delivery, verify the execution and envelope expiry before checking admission. An expired envelope cannot claim even if the execution is still Queued or Retry eligible. Dispose of it only when the receipt can safely be acknowledged. Expiry establishes only that the envelope cannot claim. It supplies no evidence about effects or release.
- A delivery with missing identity cannot claim. Where identity and receipt evidence are available, F3 proves acknowledgement safety. If cache loss makes a receipt unclassifiable, suppress execution and leave acknowledgement to a documented operator recovery procedure. That procedure must establish that the receipt can be removed, for example by quiescing the affected workers and checking for in-flight use before broker removal. Unclassifiable messages may continue redelivering until operator recovery. G must retain identity and receipt-safety evidence through the disposal window and demonstrate recovery from the cache-loss case.
- Bind expiry to coordinator-issued execution identity. It must cover all legitimate claims and remain bounded. F3 verifies integrity, time handling and real broker acknowledgement, including shared receipts. Test that missing identity and unclassifiable legacy stamps enter operator recovery without claiming or acknowledging automatically. Pair the procedure with cache-capacity guidance and configuration validation, including DatabaseCache culling. Record how many receipts required operator recovery in each run and under what cache settings. H rehearses the cutover drain.

### Retry evidence and opt-in

PowerCRUD may retry a supported bulk operation when its actual write transaction is known to have rolled back all covered effects. An exception alone supplies no such evidence. A standalone task may explicitly declare that re-running it after a completed attempt is safe even when effects are uncertain. The declaration must cover the operation's database and external effects. T7 still requires evidence that the earlier attempt ended and cannot write, and a confirmed commit still blocks retry. When retries are requested without a supported rollback-evidence path or a declaration, disable automatic retry for that execution and emit a clear launch-time warning. The Phase F implementation selects the public spelling of the opt-in.

### Stop and commit

A queued cancellation targets the execution while it is still queued. If claim wins, return the changed state and require a request for the now-current attempt. Between retries, close admission only if the stop wins against the next claim. A stale request cannot implicitly target a new attempt.

For a running supported bulk operation, stop is cooperative. Check at safe checkpoints. An accepted request blocks further attempts and may remain pending until the transaction outcome is known. If commit wins, keep the committed result and show **Completed**. If acting on the stop causes rollback, record it and release safely before showing **Stopped**. If a known unrelated error causes rollback, show **Failed** and preserve the error details. A commit error of uncertain effect remains unknown until reconciled. F4 owns the access policy and the supported transaction boundary.

### Handover and release

Evidence that the old attempt reached or passed its safe write boundary can support ordinary release. If effects remain unknown and handover cannot be established, retain the release obligation. Phase F must expose an audited **release despite unknown effects** override through PowerCRUD's existing force-cleanup command and an equivalent standalone coordinator entry point. Make the override explicit and record the actor, time, reason, matched owner and outstanding uncertainty. Manual release requires an operator and has no guaranteed elapsed bound.

WriteGuard can order later cooperating writers behind an old transaction that has already passed its final ownership check. That old transaction can still commit after lease expiry. Automatic guarded release requires evidence that the old attempt held the required guards and that configuration and write paths enforce the same guard coverage for replacement writers on the same resources and database alias. Keep effects unknown until resolved by evidence. A crashed unguarded task with unresolved effects requires the audited override unless ordinary release evidence is recovered. This trades today's expiry-based release for protection against the paused-worker gap. G must prove its own same-alias protocol and fence the old attempt before treating an absent commit marker as proof of rollback.

## Reported status

Derive status from authoritative lifecycle, attempt and business evidence. Progress data supplies the progress display. Apply the following rules in order where they overlap.

| Condition | Reported status |
| --- | --- |
| Canonical commit or previously unknown effects resolved to verified commit for a supported bulk write | **Completed**. Show any reporting error separately. |
| Requested stop, confirmed rollback attributable to it, and safe release | **Stopped**. |
| Admission closed with zero claims | **Cancelled** for stop, **Expired** for queue expiry, or the appropriate rejection or closure reason. |
| Accepted stop and confirmed rollback caused by a known unrelated error | **Failed** with the error details. Retry stays blocked. |
| Stop accepted and outcome or required release still pending | **Stop requested**. Show **Outcome unknown** alongside it when the attempt's effects remain uncertain. |
| Known final business result or final failure | **Completed** or **Failed** according to that result. Preserve the last known failure when stop only prevents a retry. |
| Ownership lost or admission closed with unresolved effects | **Outcome unknown**. Late matching evidence can resolve it without reopening admission. |
| Admissible, running or in reconciliation | **Queued**, **Running**, **Retry pending** or **Awaiting outcome**, as applicable. These are display meanings and do not prescribe API values. |

## Lifecycle invariants

F2 verifies these invariants over event sequences.

1. Claim count is monotonic. Never-started closure requires a trustworthy matching zero-claim record and contends with first claim.
2. At most one attempt is admitted at a time. No claim follows closed admission or an accepted stop.
3. Reads never change lifecycle state. Stale attempts cannot change newer ownership, release or outcome.
4. Matching late evidence may resolve unknown effects. Conflicting evidence is recorded for investigation and cannot overwrite known effects.
5. A confirmed commit is never retried. All other automatic retries require T7, including proof the earlier attempt ended and can no longer write.
6. Normal release requires matching ownership and safe handover. The operator override is explicit and separately audited.
7. An expired envelope cannot claim. A duplicate never consumes a receipt still in use by an admitted attempt. Result visibility does not determine acknowledgement.
8. Queue and retry admission are bounded. Loss of ownership triggers bounded reconciliation. A healthy admitted attempt can finish while it continues to renew a valid lease.
9. Closure, release and publication are independent obligations. Progress data cannot change the authoritative outcome.

## Worked acceptance cases

| Case | Expected result | Verification |
| --- | --- | --- |
| Unconfirmed submit, then valid delivery | Claim once. Late submission evidence changes neither owner nor outcome. | F2 |
| First claim races queue expiry | Claim wins and retains ownership, or expiry wins and releases only matching reservations. A later known-final receipt can be acknowledged. | F2, F3 |
| Attempt ends, publication expires | There was a claim. Reconcile known evidence or close as unknown. Reads make no changes. | F2 |
| Lease lost, with and without a late report | Matching end evidence can resolve uncertainty before or after closure. Prove enforced WriteGuard coverage for both writers before automatic guarded release. Exercise the audited override when unguarded effects remain unresolved. | F2, G |
| Duplicate claims and old attempt evidence | One admitted attempt. Late evidence relates only to its own attempt. Protect the live receipt. | F2, F3 |
| Force-close races completion | Preserve the winner's admission decision. Late matching evidence can resolve unknown effects. No late callback or retry. | F2, F3 |
| Commit, then reporting raises | If commit was observed, preserve **Completed** and the committed rows. T7 blocks retry even with a safe-replay declaration. If the worker dies before recording evidence, preserve uncertainty and block retry while the attempt's end and write boundary are unproved. Recover reporting separately. | F2, F5, G |
| Retry is requested without rollback evidence or safe-replay coverage | Warn at launch and disable automatic retry when neither path is configured. Where one is configured, test T7 with a proved rollback, a safe-replay declaration after confirmed attempt end, and a confirmed commit. | F2, F4 |
| Healthy attempt outlives the envelope's claim window | Continue lease renewal and let the admitted attempt finish. Reject a fresh claim on the expired envelope and protect the active receipt. | F2, F3 |
| Publication fails or the visible result expires | Keep canonical evidence and pending publication. Acknowledge safe known-final receipts without redispatch. | F2, F3 |
| Expired, missing, stale or legacy envelope | Never claim expired or mismatched identity. Protect shared receipts. Pair operator recovery with cache-capacity guidance and validation, and record the observed recovery count by cache configuration. Verify retained identity through the disposal window in G and rehearse the drain in H. | F3, G, H |
| Queued stop races first claim | Stop wins and reports **Cancelled**, or claim wins and the queued request returns the changed state. The modal explains that the task already started and offers a fresh request when the attempt can still be stopped. | F5 and F5 browser follow-up |
| Stop before commit, during commit, or before retry | Confirm rollback and release for **Stopped**. In both template packs, verify **Stop requested** can remain visible during commit and then resolve to **Completed**. A stop that wins against retry prevents another claim. | F5 |
| A stop is accepted, then an unrelated error causes rollback | Show **Failed** with the error details and block retry. | F5 |
| Worker disappears after stop | Show pending stop and unknown effects. Block retry. Reconcile to closure and release only through proved handover or explicit override. | F5, G |
