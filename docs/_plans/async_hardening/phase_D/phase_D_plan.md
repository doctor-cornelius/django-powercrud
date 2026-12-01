# Phase D — Verify separation and document the contract

## Status

- ✅ Discussion draft prepared using the [C7 handoff](../phase_C/phase_C_notes.md#c7-consumer-alignment-and-handoff-evidence--2026-11-30).
- ✅ D1 implementation and verification complete. See the [D1 results](phase_D_notes.md#d1-implementation-and-verification) and [shared issue register](../0_async_hardening-notes.md#key-async-hardening-issues).
- ✅ D2 live browser verification and user dashboard review complete. See the [D2 results](phase_D_notes.md#d2-implementation-and-verification).

## Next

- 🔳 Verify examples and close out the Phase D evidence in [D3](#phase-d3--verify-the-examples-and-close-out-the-evidence).

## Mapping to the overall Phase D checklist

| [Overall Phase D item](../0_async_hardening-plan.md#phase-d-verify-separation-and-document-the-contract) | Work chunk |
| --- | --- |
| 1. Independent coordinator lifecycle and synchronous PowerCRUD | [D1](#phase-d1--verify-both-sides-independently) covers both sides. |
| 2. Bulk workers, failure reporting, conflict presentation, and both template packs | [D2](#phase-d2--verify-the-sample-in-both-packs-and-review-the-dashboard) uses C7's worker evidence and verifies what users see in both packs. |
| 3. Focused regressions, full Compose checks, and verified issue updates | D1 and D2 run focused checks alongside the work. [D3](#phase-d3--verify-the-examples-and-close-out-the-evidence) runs the agreed full Compose checks, records the results, and reviews the register issue by issue. |
| 4. Examples, documentation, release notes, and extraction readiness | D3 verifies the examples, updates the docs, and records the extraction handoff. |
| 5. Sample outcomes in DaisyUI and Bootstrap, with automated settings and dependency checks | D2 verifies sample presentation and user-visible outcomes. D1 covers the settings and dependency permutations. |
| 6. User review of the task list and progress detail | D2 includes the dashboard decision and any agreed follow-up before sample acceptance closes. |

## Phase D1 — Verify both sides independently

1. ✅ Verify a coordinator job through q2 delivery, progress polling, tracking, terminal result, cleanup, and reservation reuse with the PowerCRUD consumer and sample apps absent. Record the remaining source couplings for extraction.
2. ✅ Verify a normal synchronous edit and save under minimal settings with django-q2 absent. Verify that explicit launch reports the missing dependency and leaves no task state.
3. ✅ Verify configuration errors and launch enablement, including polling, completion and cleanup of an accepted job after launches are disabled (shared issues 1–4 and 13, sample D7).

## ✅ Phase D2 — Verify the sample in both packs and review the dashboard

1. ✅ Verify queue acknowledgement, live progress, a readable success result, conflict feedback and recovery, and validation failure in both packs. See the [live browser walkthrough](phase_D_notes.md#d21-live-browser-walkthrough).
2. ✅ Save a human-readable title for new jobs through optional task tracking. Show the title in the sample queue acknowledgement, task list and progress detail. Review representative successful and failed jobs with the user and record any remaining presentation decisions before closing sample acceptance.

## ✅ Phase D3 — Verify the examples and close out the evidence

1. ✅ Run the corrected examples and follow the sample instructions. Update the README, async guides and reference, testing instructions, and release notes to match the observed behavior (shared issue 5).
2. ✅ Keep focused checks with the work they cover. Run the agreed full Compose checks and record results, skips, and environment limits. Review issues 1–13 individually, update the shared register only where acceptance is supported, and record the handoff for extraction.
