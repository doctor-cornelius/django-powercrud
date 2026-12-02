# F1 — Lifecycle contract

**Discussion draft.** This specifies the behaviour F2–F5 will implement and verify after review. The transition names describe behaviour and do not prescribe storage fields or public API names. [Phase F plan](phase_F_plan.md)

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

## Identity, evidence and deadlines

- **Task key** is the caller-facing handle. **Execution identity** identifies one submission across redeliveries. **Attempt identity** identifies one successful worker claim within that execution. A valid new claim advances the execution's claim count and gives the worker a fresh attempt identity. An old receipt or attempt cannot acquire or release a newer owner's work.
- A zero claim count on a trustworthy matching record, together with an admission close that prevents any later claim, establishes **never started**. Any successful claim establishes that a worker reached admission, even if the callable was never entered. A missing record cannot establish either fact. Event and outcome evidence must survive later lifecycle transitions for as long as the execution needs to be recognised.
- Record the attempt outcome separately as confirmed commit, confirmed rollback, a known outcome with stated effects, or uncertain. A q2 success flag describes the callable return, and the business result can still be a failure. An exception or missing result alone says nothing about commit. Publication, callback dispatch and external cleanup can fail independently of the outcome. Progress can disappear without changing a confirmed outcome.
- **Queue wait** limits admission before the first claim. **Running lease** limits how long ownership can be relied on without renewal. **Publication delay** determines when to reconcile a missing result after an attempt ends. It does not change the attempt's outcome or reopen admission. Retry admission has its own eligibility and expiry under the execution policy. Decide numerical values and the execution identity retention policy in G.
- Queries observe deadlines and evidence. A guarded claim, expiry, release or reconciliation operation changes lifecycle state. Successful claim and never-started closure must contend on the same execution guard.

## Transitions

The primary states below describe admission and ownership. A stop request, outcome, publication status and cleanup obligation can coexist with those states. In particular, **Closed** means admission has ended. It may still have unresolved effects or pending release. The diagram shows changes of primary state. The table also covers events that leave it unchanged.

| ID | State and event | Evidence or guard | Result, reservations and receipt |
| --- | --- | --- | --- |
| T1 | Prepare submission | Fresh execution with the required reservations and retained identity | **Queued**. Establish admission before dispatch. An uncertain enqueue response leaves this state eligible for a matching claim before the deadline. A late submitter response cannot overwrite worker evidence. |
| T2 | Queued → definite rejection or queue expiry | Reliable rejection or elapsed queue deadline, zero claims, and an atomic guard against claim | **Closed**, never started. Release only matching reservations. A known-final matching delivery can be acknowledged. |
| T3 | Queued or Retry eligible → claim | Matching execution, valid claims and deadline, admission open, and no accepted stop | **Running**. Grant exactly one attempt and retain ownership. The admitted delivery follows the adapter's normal result and receipt handling. |
| T4 | Running → renewal or duplicate delivery; Awaiting outcome → matching delivery before retry or finality | Renew only the current running attempt with verified resource ownership. Admission must satisfy T3 to grant a new attempt | Keep the state. Update the lease only on successful renewal. Suppress the delivery without acknowledging it or changing the active attempt's receipt or result path. |
| T5 | Running → stop request | Match the active execution and attempt. Reject stale requests without changing the current attempt | **Running** with **Stop requested**. Block later claims for that execution. Hold reservations while the outcome is pending. |
| T6 | Running → attempt ends or lease is lost | Use matching attempt evidence. Lease loss initiates reconciliation and cannot prove transaction outcome | **Awaiting outcome**. Retain any known effects. Missing evidence remains uncertain. A stale owner cannot renew or publish a conflicting outcome. |
| T7 | Awaiting outcome → retry authorised | The ended attempt has a retryable failure under the existing execution policy, admission and ownership still permit retry, and no stop was accepted | **Retry eligible**. Keep reservations tied to the execution. A matching redelivery can claim one fresh attempt. Missing or delayed publication alone cannot authorise retry. |
| T8 | Running, Awaiting outcome or Retry eligible → final outcome admitted | Matching execution and current attempt evidence, sufficient finality, and no earlier admission closure | **Outcome recorded**. Retain the canonical outcome even if publication fails. A final admitted delivery may be acknowledged once there is positive finality and the outcome or pending publication obligation is retained. |
| T9 | Outcome recorded → release and cleanup | Matching owner and a safe handover boundary | **Closed**, with canonical outcome preserved. Release only the matching claims. Retry incomplete external cleanup independently. Report **Stopped** for a requested stop after confirmed rollback and safe release. Report **Completed** if the supported operation committed first. |
| T10 | Queued, Running, Awaiting outcome or Retry eligible → operator closes admission | Explicit operator decision tied to the matching execution and owner. Order closure against both claim and outcome admission | **Closed**. Block new claims and preserve any previously admitted outcome. If closure wins, a late ordinary completion cannot overwrite it. Record unknown effects where evidence is missing and release only once safe handover is established. |
| T11 | Outcome recorded or Closed → delayed or duplicate delivery | Positive evidence that the envelope belongs to an execution with final delivery disposition | Keep canonical state and acknowledge without rereading a display result or invoking the callable, hook or cleanup again. |
| T12 | Any state → unmatched or missing identity | Verify the envelope against current or retained identity. A positively stale envelope cannot act on a newer execution. Missing evidence alone cannot prove finality | Leave reservations unchanged. Dispose of a positively identified stale delivery without touching the current execution or receipt. For an unclassified delivery, suppress execution and leave it eligible for broker recovery. F3 checks the real receipt behaviour. |
| T13 | Awaiting outcome or Retry eligible → publication or retry deadline passes | A deadline elapsed, with no conclusive new evidence | Reconcile explicitly. Publication delay leaves the state unchanged. When retry admission expires, move **Retry eligible** to **Closed** and retain the evidence already held. Keep unknown effects uncertain and require safe handover before release. |

```mermaid
stateDiagram-v2
    [*] --> Queued: T1 prepare
    Queued --> Closed: T2 reject or expire before claim
    Queued --> Running: T3 claim
    RetryEligible --> Running: T3 claim retry
    Running --> Running: T4 renew or suppress duplicate
    AwaitingOutcome --> AwaitingOutcome: T4 suppress while unresolved
    Running --> Running: T5 record stop request
    Running --> AwaitingOutcome: T6 attempt ends or lease lost
    AwaitingOutcome --> RetryEligible: T7 authorise retry
    Running --> OutcomeRecorded: T8 admit final outcome
    AwaitingOutcome --> OutcomeRecorded: T8 admit final outcome
    RetryEligible --> OutcomeRecorded: T8 admit final outcome
    OutcomeRecorded --> Closed: T9 release and close
    Queued --> Closed: T10 close admission
    Running --> Closed: T10 close admission
    AwaitingOutcome --> Closed: T10 close admission
    RetryEligible --> Closed: T10 close admission
    AwaitingOutcome --> AwaitingOutcome: T13 reconcile missing outcome
    RetryEligible --> Closed: T13 retry admission expires
```

### Stop, commit and safe handover

A stop request is cooperative. At a safe checkpoint before commit, a supported bulk write can observe the request and roll back. A request arriving after the last effective checkpoint can remain pending until commit or rollback is known. If the application transaction commits, preserve and display the committed outcome even if the request was accepted. If a confirmed rollback follows the stop, record it, release safely and show **Stopped**. If the worker disappears without sufficient outcome evidence, show **Stop requested** with outcome unknown and keep the execution ineligible for retry.

Safe handover requires evidence that the old attempt completed its write boundary or protection that prevents it from committing an unsafe write after handover. A deadline, operator closure or missing q2 row does not supply that proof. If safe handover cannot be established, retain the release obligation and fail closed for that handover. F2 verifies the cache-era limits. G proves the database protocol on the actual application write alias. If it uses a commit marker, the marker and writes must commit together, and reconciliation must establish that the old attempt can no longer commit before inferring rollback from absence of the marker. Outside that proof, effects can remain uncertain.

## Worked acceptance cases

These are proposed checks. The agent runs and records the automated or live-worker evidence in the named package.

| Case | Expected outcome and reservations | Expected delivery handling | Verification |
| --- | --- | --- | --- |
| Enqueue response is lost, worker arrives before deadline | A matching delivery may claim once. Pending or unknown submission evidence cannot undo its claim, result or ownership. | Use normal receipt handling for the claimed attempt. | F2, controlled submitter/worker ordering. |
| First claim races queue expiry | Expiry wins only with zero claims and closes admission before release. If claim wins, keep ownership and start evidence. | A delivered envelope for the expired execution is known final. The claim winner follows normal receipt handling. | F2, both guarded orderings. F3, late receipt. |
| Attempt ends, publication is delayed, then the deadline passes | Keep evidence that an attempt started. Reconcile its outcome or report uncertainty. A read neither changes admission nor releases claims. | A known-final delivery is disposable. Missing finality alone does not justify acknowledgement or a fresh claim. | F2, observation and reconciliation. F3, late delivery. |
| Two deliveries arrive together, or an old attempt reports after a retry claims | One claim gets ownership. An old attempt cannot replace the newer outcome or release its claims. | Suppress the duplicate without acknowledging away the live attempt's receipt. Handle attempt evidence only for the matching admitted attempt. | F2, claim ordering. F3, separate-worker receipt check. |
| Force-close races final outcome admission | Outcome first preserves the canonical result. Closure first blocks late ordinary publication and preserves any uncertainty. Exact owner release still needs safe handover. | A later receipt for the known closed execution can be acknowledged. It cannot reopen admission. | F2, both orderings. F3, receipt after force-close. |
| Result publication fails or the visible result expires | Keep canonical evidence and recover pending publication or cleanup independently. Release only matching claims after safe handover. | Acknowledge a known-final receipt without redispatch or callback. | F2, recovery. F3, separate worker after failed publication and after retention expiry. |
| Late delivery arrives after key reuse or identity has disappeared | The old envelope cannot claim the newer execution or alter its reservations. Missing evidence leaves effects uncertain. | Dispose of positively stale envelopes. Suppress unclassified envelopes without treating them as final. | F3, stale and missing identity cases. G, retention and unbounded redelivery design. |
| Stop is accepted before an effective checkpoint, with retries enabled | Roll back and record the outcome. Release safely before showing **Stopped**. The execution cannot grant another attempt. A request for an earlier attempt leaves the current one unchanged. | A subsequent final delivery is acknowledged. A duplicate during rollback cannot disturb the in-flight attempt's receipt. | F5, synchronised transaction and retry tests plus both template packs. |
| Commit wins despite the stop request | Preserve the committed rows and show **Completed**. Release claims after the outcome and safe handover are established. | Use normal final handling for the completed attempt and acknowledge known-final duplicates. | F5, synchronised commit ordering and both template packs. |
| Worker disappears after a stop request | Keep **Stop requested** with outcome unknown. Block retries and retain the release obligation until safe handover is proved. | Suppress a redelivery while finality is unresolved. Acknowledge only once matching final disposition is established. | F5, interrupted worker evidence. G, commit-marker and fencing proof. |

## Decisions for review

1. Confirm that operator closure ends admission and can leave the write outcome unknown. If safe handover is unproved, it leaves the release obligation outstanding.
2. Confirm that live duplicates leave the active receipt alone, known-final deliveries can be acknowledged after visible results expire, and unclassified deliveries remain suppressed pending recovery. G settles how long identity is retained and what happens when redelivery has no finite bound.
3. Confirm that stop remains pending until the outcome is known, blocks retries for the execution, and can resolve to **Completed** when commit wins. F4 will settle who can poll or request a stop.
