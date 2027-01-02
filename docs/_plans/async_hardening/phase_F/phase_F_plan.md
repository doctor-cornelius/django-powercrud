# Phase F — Formalise and enforce the lifecycle

## Status

- ✅ F1 complete. The [lifecycle contract](phase_F_lifecycle_contract.md) was approved on 2 December 2026.
- ✅ F2 implementation and verification complete. The reviewer cleared the single-record handover blocker at `0d7c7ada`. [F2 review follow-up](phase_F_notes.md#external-review-follow-up)
- ✅ F3 implementation and verification complete. [F3 evidence](phase_F_notes.md#phase-f3--verify-q2-duplicate-and-final-delivery)
- ✅ F4 complete. The external reviewer confirmed both follow-up fixes at `9a36f6ce`. [F4 review follow-up](phase_F_notes.md#f4-review-follow-up)
- ✅ F5 complete. The external reviewer cleared `dcdb1c29` with no blockers. [F5 review](phase_F_notes.md#f5-external-review)
- ✅ F6 complete. The external reviewer cleared `33adefac` with no blockers. [F6 review](phase_F_notes.md#f6-external-review)

## Next

- 🔳 Plan Phase G against the [acceptance criteria](phase_F_notes.md#phase-g-acceptance).

## ✅ Phase F1 — Agree the lifecycle contract

1. ✅ Record the cache-era baseline and agree states, events, guards and evidence for submission, claim, retry, expiry, completion, force-close and reconciliation.
2. ✅ Define queue, lease and publication deadlines, and agree which delivery dispositions are safe to acknowledge. Define commit and rollback evidence and what the system reports while the outcome is uncertain.
3. ✅ Record the approved transition table and state diagram with an acceptance case for each material race and missing-evidence path.

## ✅ Phase F2 — Enforce transitions and expiry rules

1. ✅ Enforce guarded transitions in the existing store and make lifecycle reads observational. Verify claim versus expiry, expiry after a started attempt, concurrent claims, and reconciliation versus late completion or force-close.
2. ✅ Verify enforced guard coverage on both sides of automatic handover, audited override for unresolved unguarded attempts, and retry eligibility including the safe-replay opt-in and launch warning.

## ✅ Phase F3 — Verify q2 duplicate and final delivery

1. ✅ Verify that active duplicates cannot disturb the live attempt and that known-final deliveries can be acknowledged after result visibility ends or publication fails. Exercise acknowledgements through a separate q2 worker.
2. ✅ Exercise and document operator recovery for unclassifiable receipts. Pair it with cache-capacity guidance and validation, and record recovery counts by configuration.

## ✅ Phase F4 — Approve access and verify transaction boundaries

1. ✅ Approve polling and stop access, safe responses and task-level authorisation. Verify managed bulk rollback on the routed write alias.
2. ✅ Verify full rollback for synchronous routed bulk update and delete through the normal view paths.
3. ✅ Record the trusted task subject and document per-action delegation.
4. ✅ Obtain external confirmation that both review findings are resolved.

## ✅ Phase F5 — Verify authorised Request stop

1. ✅ Implement store-independent stop acceptance, target matching, commit precedence, retry blocking and reported status. Verify these decisions with reusable lifecycle tests and verify the cache adapter's conditional updates separately.
2. ✅ Verify attempt-scoped stop, retry suppression and safe release. Distinguish stop-caused rollback from unrelated failure and preserve commit precedence and uncertainty.
3. ✅ Verify queued cancellation and the first-claim race. In DaisyUI and Bootstrap verify stop, including a pending request that resolves to **Completed** when commit wins. Cover authorised progress and POST handling and denial cases in the PowerCRUD suite.

<a name="phase-f6--document-the-lifecycle-and-storage-handoff"></a>

## ✅ Phase F6 — Document the lifecycle and storage handoff

1. ✅ Complete the cache-compensation inventory, measure the F6 baseline and record Phase G removal criteria. Identify the publication, callback, retention and cleanup obligations that survive the move to transactions.
2. ✅ Reconcile the diagram, transition specification and test evidence from F2–F5. Record the Phase G proof requirements and remaining design decisions.
