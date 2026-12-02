# Phase F — Planning notes

The [Phase F plan](phase_F_plan.md) follows the [overall checklist](../0_async_hardening-plan.md#phase-f--formalise-and-enforce-the-lifecycle). Use the [E4 evidence](../phase_E/phase_E_notes.md#phase-e4--repeat-the-baseline-and-close-issue-13) for the cache-era baseline and the [review evaluation](../review_post_D/review_evaluation.md) for the original findings. Phase F builds on hardening issues 6–11 in the [shared register](../0_async_hardening-notes.md#key-async-hardening-issues). The external feedback came from source inspection at Phase E closeout. The runtime checks below are pending.

## Proposed work packages

| Package | Overall step | Completion evidence |
| --- | --- | --- |
| 1. Lifecycle contract and baseline | F1 | The user reviews the transition table, diagram, deadline meanings and evidence rules. Record the existing states, flags and cache mechanisms for the Phase G comparison. |
| 2. Transition enforcement and expiry | F2.1 | The agent records coordinator regression results for the started-then-expired case, guarded claim and expiry ordering, observational reads and reconciliation races. |
| 3. q2 duplicate and final delivery | F2.2 | The agent records controlled regressions and separate-worker broker evidence for live suppression, final acknowledgement and late delivery without a visible result. |
| 4. Access decisions and transaction boundaries | F4.1 | The user approves the access policy. The agent records PowerCRUD denial and safe response checks and demonstrates mid-operation rollback for routed update and delete. |
| 5. Stop request through confirmed outcome | F4.2–F4.3 | The agent records stop/commit and retry race results and walks through both outcomes in DaisyUI and Bootstrap. |
| 6. Lifecycle closeout and Phase G handoff | F3 | The agent maps the final diagram and specification to implemented transitions and verification evidence, then records the Phase G proof and cleanup obligations. |

Package 1 precedes implementation. Packages 2 and 3 establish the worker rules used by package 5. Package 4 can start once package 1 settles the lifecycle meanings. Its policy and transaction checks precede exposing the control. Close out package 6 after packages 2–5.

## Plan Phases

### Phase F1 — Agree the lifecycle contract

- Inventory current states, flags, journals and coupling by file before changing them. Capture the paths for claim, release, publication and cleanup, plus relevant code size for the later simplification comparison.
- Define the task key, execution identity and attempt identity. Use monotonic start evidence, such as the successful claim count, to determine whether the execution ever reached a worker. A claimed attempt can still fail before the callable runs. Record outcome and publication evidence separately.
- Define what queue-wait expiry, running-lease expiry and a publication delay mean. A deadline can affect admission and reconciliation. It cannot establish whether application writes committed. A successful claim and a never-started expiry closure must be mutually exclusive.
- Define how active duplicates, known-final executions and missing or stale execution evidence are handled. Preserve uncertainty when the evidence cannot settle the outcome. Describe the stop-versus-commit orderings and when reservations can be released.

### Phase F2 — Enforce transitions and delivery rules

- Reproduce the reported sequence by claiming and ending an attempt, allowing its deadline to pass, then observing and reconciling it. Verify that neither reconciliation nor delayed delivery describes it as never started. Test actual never-started expiry as the control.
- Put expiry and reclamation behind explicit guarded operations. Verify that inspection cannot mutate lifecycle state and that renew, claim, expiry and replacement cannot trample a newer owner. Exercise unconfirmed submission and both orderings of force-close and late completion.
- Verify exactly one claim for concurrent duplicates. A live duplicate must leave the live attempt and its receipt intact. Known-final acknowledgement must survive result expiry and failed publication after force-close. A late delivery must never claim a different execution that reuses the task key. Verify broker acknowledgement and redelivery separately from worker return values.
- Keep transition rules inspectable independently of q2 and the cache. Use the coordinator suite for rule and race checks, then run the delivery cases through a separate q2 worker in Compose. Record commands, backend settings, skips and observed outcomes.

### Phase F3 — Document the lifecycle and storage handoff

- Map the acquisition journal, registry, release checks, retirement and cleanup flags to the properties they protect. Keep exact ownership protection when the mechanism changes. Track result publication and external cleanup as separate failure and retry obligations. Preserve the existing completion hook's at-most-one callback-attempt contract unless retry and idempotency semantics are agreed explicitly.
- Hand off the proof for same-alias commit evidence and fencing. Before inferring rollback from a missing marker, G must show that the previous attempt can no longer commit. Preserve uncertainty for unsupported, external or nontransactional effects. Carry forward the redelivery identity horizon and key reuse decision, including safe handling when there is no finite bound.
- Record residual q2 callable-envelope coupling for future adapter work. At closeout map the diagram and specification to the implemented rules and test results. Distinguish controlled tests, real broker and worker results, and browser evidence.

### Phase F4 — Verify authorised Request stop

- Discuss the polling and stop policy with the user before wiring the control. Decide who may act on each task and which outcome details the endpoint may return. Verify unauthorised requests, wrong methods, missing CSRF and safe error responses. Keep HTMX status signalling through the existing PowerCRUD presentation contract.
- Check bulk update and delete on the actual write alias, including unprotected routed models. Use a failure partway through each operation to prove that no partial edits survive. Limit **Stopped** to operations with a verified single-alias atomic boundary. Account for routed related writes where applicable.
- Bind a request to the active execution and attempt. Verify that an accepted stop cannot result in a retry even with retries enabled, and that a stale request aimed at a previous attempt has no effect. Exercise stop before commit, commit winning the race, and an interrupted worker whose outcome is still uncertain. Verify that losing progress data cannot change confirmed status.
- Show **Stop requested** while the outcome is pending. Show **Stopped** after confirmed rollback, recorded outcome and safe release, and **Completed** when commit wins. Use synchronised automated checks for transaction ordering and run a browser walkthrough of both outcomes in each maintained template pack. Record the saved rows, reservation reuse or retention as applicable, and modal outcomes. [Shared stop acceptance](../0_async_hardening-notes.md#stop-request-acceptance)
