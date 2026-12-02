# Phase F — Formalise and enforce the lifecycle

## Status

- ✅ Planning draft prepared against the [overall checklist](../0_async_hardening-plan.md#phase-f--formalise-and-enforce-the-lifecycle) and the external review of the Phase E closeout.
- 🔳 Lifecycle contract, PowerCRUD access policy, implementation and verification pending. [Phase F notes](phase_F_notes.md)

## Next

- 🔳 Review the proposed lifecycle contract and record approved decisions before implementing transitions.

## Phase F1 — Agree the lifecycle contract

1. 🔳 Record the cache-era baseline and agree states, events, guards and evidence for submission, claim, retry, expiry, completion, force-close and reconciliation.
2. 🔳 Define queue, lease and publication deadlines, and agree which delivery dispositions are safe to acknowledge. Define commit and rollback evidence and what the system reports while the outcome is uncertain.
3. 🔳 Record the approved transition table and state diagram with an acceptance case for each material race and missing-evidence path.

## Phase F2 — Enforce transitions and expiry rules

1. 🔳 Enforce guarded transitions in the existing store and make lifecycle reads observational. Verify claim versus expiry, expiry after a started attempt, concurrent claims, and reconciliation versus late completion or force-close.
2. 🔳 Verify guarded handover, the audited release override and retry eligibility, including the safe-replay opt-in and launch warning.

## Phase F3 — Verify q2 duplicate and final delivery

1. 🔳 Verify that active duplicates cannot disturb the live attempt and that known-final deliveries can be acknowledged after result visibility ends or publication fails. Exercise acknowledgements through a separate q2 worker.
2. 🔳 Exercise and document operator recovery for unclassifiable receipts that cannot be acknowledged safely.

## Phase F4 — Approve access and verify transaction boundaries

1. 🔳 Approve polling and stop access, safe responses and task-level authorisation. Verify the bulk update and delete transaction boundaries on the actual write alias, including rollback on a routed alias.

## Phase F5 — Verify authorised Request stop

1. 🔳 Verify attempt-scoped stop requests, execution-wide retry suppression, rollback confirmation and safe release, with commit precedence and uncertainty preserved.
2. 🔳 Verify queued cancellation and the first-claim race. In DaisyUI and Bootstrap verify stop, including a pending request that resolves to **Completed** when commit wins. Cover authorised progress and POST handling and denial cases in the PowerCRUD suite.

## Phase F6 — Document the lifecycle and storage handoff

1. 🔳 Identify the guarantees each cache mechanism provides and the publication, callback, retention and cleanup obligations that survive the move to transactions.
2. 🔳 Reconcile the diagram, transition specification and test evidence from F2–F5. Record the Phase G proof requirements and remaining design decisions.
