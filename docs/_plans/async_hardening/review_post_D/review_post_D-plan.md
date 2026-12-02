# Post-D review and replanning

## Status

- ✅ Scope agreed for review of `async_hardening/final` and preparation for Phase E.
- ✅ Planning files set up on `async_hardening/review`.
- ✅ Review 1 technical audit complete.
- ✅ Review 2 pre-extraction baseline complete.
- ✅ Review 3.3 approved the revised roadmap and Phase E scope. [Review decisions](../review_decisions.md)

## Next

- 🔳 Prepare the detailed Phase E plan and notes from the [approved checklist](../0_async_hardening-plan.md#phase-e--extract-and-verify-the-coordinator-package).

## ✅ Review 1 — Verify the findings that affect the roadmap

1. ✅ Record the reviewed revision and confirm which code and test tree will be used for verification. [Baseline](review_1_audit_results.md#review-11--verification-baseline)
2. ✅ Reproduce the reported cache culling on the documented DatabaseCache setup and record its effects on conflict checks, replacement acquisition and guarded writes. [Runtime evidence](review_1_audit_results.md#review-12--cache-culling-and-guarded-writes)
3. ✅ Check the lease and timeout semantics, cache-specific recovery state, progress authorisation and remaining package couplings. Identify any finding that changes the proposed sequence or requires an explicit decision. [Roadmap findings](review_1_audit_results.md#review-13--findings-that-affect-the-roadmap)

## ✅ Review 2 — Establish the pre-extraction baseline

1. ✅ Run the existing PostgreSQL race and ownership checks and focused Redis checks in Compose. Confirm that the selected cases actually exercised the intended backends. [Backend verification](review_2_baseline_results.md#review-21--backend-verification)
2. ✅ Record the revision, settings, repeatable commands, results and any skipped or unverified cases. Resolve or explicitly surface any gap in the baseline before using it to assess extraction. [Repeatable commands](review_2_baseline_results.md#review-22--commands-to-repeat-after-extraction)

## ✅ Review 3 — Draft the revised roadmap

1. ✅ Use the audit and baseline to identify which work from the previous overall checklist carries into Phase E and which work moves to later phases. [Review evaluation](../review_evaluation.md)
2. ✅ Prepare drafts of the roadmap, overall checklist, shared notes and decisions.
3. ✅ Review and approve the Phase E scope and acceptance criteria, then promote the drafts. [Roadmap](../master.md) · [Checklist](../0_async_hardening-plan.md) · [Shared notes](../0_async_hardening-notes.md) · [Review decisions](../review_decisions.md)
