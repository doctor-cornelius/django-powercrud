# Async hardening and coordinator extraction

## Status

- ✅ Phases A–E complete for their recorded scope. Issue 13 closed after [installed-package and compatibility verification](phase_E/phase_E_notes.md#phase-e4--repeat-the-baseline-and-close-issue-13).
- ✅ Post-D technical audit and pre-extraction baseline complete. [Audit](review_post_D/review_1_audit_results.md) · [Baseline](review_post_D/review_2_baseline_results.md)
- ✅ Review 3.3 approved the revised roadmap and Phase E acceptance. [Review decisions](review_post_D/review_decisions.md)
- ✅ F1 lifecycle contract approved on 2 December 2026. [Lifecycle contract](phase_F/phase_F_lifecycle_contract.md)
- ✅ F2 and F3 implementation and verification complete. The F2 reviewer cleared the handover blocker.
- ✅ F4 complete. The external reviewer confirmed both follow-up fixes at `9a36f6ce`. [Phase F plan](phase_F/phase_F_plan.md)
- ✅ F5 complete. The external reviewer cleared `dcdb1c29` with no blockers. [F5 review](phase_F/phase_F_notes.md#f5-external-review)
- ✅ F6 complete. The external reviewer cleared `33adefac` with no blockers. [F6 review](phase_F/phase_F_notes.md#f6-external-review) · [Phase G acceptance](phase_F/phase_F_notes.md#phase-g-acceptance)
- ✅ G1 guarded-write design approved on 5 December 2026. [Design review and approval](phase_G/phase_G_notes.md#g1-external-review-and-approval)
- ✅ G2 implementation and independent review complete. The reviewer cleared `849eb0ff` on 7 December 2026. [G2 review closure](phase_G/phase_G_notes.md#independent-g2-review-closure)
- ✅ Phase G implementation, verification and external review are complete. The reviewer accepted the paired G4/G5 benchmark and both G5.4 recovery follow-ups. [Paired benchmark](phase_G/phase_G_g5_3_3_results.md#paired-g4-and-g5-benchmark) · [G5.4.1](phase_G/phase_G_g5_4_1_results.md) · [G5.4.2](phase_G/phase_G_g5_4_2_results.md)

## Next

- 🔳 H1, H2, H3.1, H3.2 and H4.A–B are accepted. Michael’s reading of the coordinator Overview remains open. [Phase H plan](phase_H/phase_H_plan.md)

## ✅ Phase A: Define ownership and behavior

Detailed work: [Phase A plan](phase_A/phase_A_plan.md) and [notes](phase_A/phase_A_notes.md).

1. ✅ Record the coordinator, q2 adapter, and PowerCRUD responsibilities and their public integration contract ([issue 13](0_async_hardening-notes.md#key-async-hardening-issues)).
2. ✅ Establish expected enablement, fallback, status, failure, lock ownership, and reconciliation behavior; identify compatibility implications ([issues 2–3 and 6–12](0_async_hardening-notes.md#key-async-hardening-issues)).
3. ✅ Qualify the review findings, identify focused regressions, and map existing test ownership ([issues 1–13](0_async_hardening-notes.md#key-async-hardening-issues); [A2 results](phase_A/phase_A_a2_results.md)).
4. ✅ Before Phase B, separate coordinator/q2 tests from PowerCRUD integration tests using the [ownership inventory](0_async_hardening-notes.md#test-ownership-review); give the coordinator suite independent fixtures, settings, URLs, test models, and importable workers ([A3 results](phase_A/phase_A_a3_results.md); issues 4 and 13).
5. ✅ Run both suites separately, verify discovery and migration coverage, and distinguish mocked execution from real q2/concurrency evidence; keep all subsequent tests in their owning suite ([A4 results](phase_A/phase_A_a4_results.md); issues 4 and 6–13).
6. ✅ Audit sample background-task demonstrations and record current evidence, ownership, gaps, and acceptance criteria in the [coverage matrix](0_async_hardening-notes.md#sample-demonstration-coverage-matrix).

## ✅ Phase B: Establish the internal boundary

Detailed work: [Phase B plan](phase_B/phase_B_plan.md) and [notes](phase_B/phase_B_notes.md).

1. ✅ Isolate q2 imports, enqueueing, result access, completion translation, and execution options behind an internal adapter ([issues 1–2 and 13](0_async_hardening-notes.md#key-async-hardening-issues)).
2. ✅ Give coordination explicit configuration and dependencies without importing PowerCRUD views, mixins, templates, or configuration helpers ([issues 2–3 and 13](0_async_hardening-notes.md#key-async-hardening-issues)).
3. ✅ Keep CRUD decisions, workers, persistence, and presentation in PowerCRUD, with existing public imports preserved where practical ([issue 13](0_async_hardening-notes.md#key-async-hardening-issues)).
4. ✅ Verify the structural change preserves established behavior before applying intentional fixes, keeping coordinator and PowerCRUD test dependencies separate ([issues 4 and 13](0_async_hardening-notes.md#key-async-hardening-issues)).

## Phase C: Harden configuration and lifecycle

Detailed work: [Phase C plan](phase_C/phase_C_plan.md) and [notes](phase_C/phase_C_notes.md).

1. ✅ Keep dormant imports safe, make explicit background-task use produce targeted configuration errors, and preserve existing task operations after launches are disabled ([issues 1–4](0_async_hardening-notes.md#key-async-hardening-issues)).
2. ✅ Preserve manager identity/configuration through launch, worker context, completion, and descendant conflict registration ([issue 12](0_async_hardening-notes.md#key-async-hardening-issues)).
3. ✅ Preserve truthful terminal status and operation results across queue execution, progress polling, lifecycle events, and dashboard persistence ([issues 6–7](0_async_hardening-notes.md#key-async-hardening-issues)).
4. ✅ Make launch registration and lifecycle ordering safe for fast workers and synchronous execution without resetting newer progress ([issue 8](0_async_hardening-notes.md#key-async-hardening-issues)).
5. ✅ Prevent concurrent registry updates from losing active tasks and make lock acquisition, release, expiration, and cache failure handling safe within the verified C5 scope ([issues 9–10](0_async_hardening-notes.md#key-async-hardening-issues)).
6. ✅ Reconcile queued, running, unknown, and abandoned work without inferring abandonment from a missing result row or success from missing progress; see [C6 evidence](phase_C/phase_C_notes.md#c6-reconcile-conservatively-and-expose-force-cleanup) ([issues 6 and 11](0_async_hardening-notes.md#key-async-hardening-issues)).
7. ✅ Keep sample demonstrations aligned with the corrected launch, progress, failure, and cleanup contracts ([D1–D6 evidence](phase_C/phase_C_notes.md#c7-consumer-alignment-and-handoff-evidence--2026-11-30)).

## ✅ Phase D: Verify separation and document the contract

1. ✅ Demonstrate coordinator launch, progress, completion, tracking, and cleanup without CRUD components, and synchronous PowerCRUD use without the background-task stack ([D1 evidence](phase_D/phase_D_notes.md#d1-implementation-and-verification), [issues 1–4 and 13](0_async_hardening-notes.md#key-async-hardening-issues)).
2. ✅ Verify PowerCRUD bulk workers, failure reporting, conflict presentation, and both maintained template packs against the coordinator contract ([D2 walkthrough](phase_D/phase_D_notes.md#d21-live-browser-walkthrough), [issues 6–8 and 10–12](0_async_hardening-notes.md#key-async-hardening-issues)).
3. ✅ Pass focused regressions and appropriate integration checks in the full Compose environment; record results and update the hardening register only for verified outcomes ([issues 1–13](0_async_hardening-notes.md#key-async-hardening-issues)).
4. ✅ Correct reusable examples, document enablement and minimal-settings tests, update README, async guides/reference and release notes, and record extraction readiness ([issue 5](0_async_hardening-notes.md#key-async-hardening-issues)).
5. ✅ Verify async sample presentation and observed outcomes under DaisyUI and Bootstrap; keep settings/dependency permutations in automated tests ([D2 walkthrough](phase_D/phase_D_notes.md#d21-live-browser-walkthrough), [D1–D7](0_async_hardening-notes.md#sample-demonstration-coverage-matrix)).
6. ✅ Review the sample dashboard with the user and record the accepted list and progress detail refinements ([D2 review evidence](phase_D/phase_D_notes.md#d2-implementation-and-verification)).

## Phase E — Extract and verify the coordinator package

1. ✅ Confirm `task_coordinator` is available in the supported environments. Settle Django app identity, Python/Django/q2 support, versioning and persisted identifiers before moving code.
2. ✅ Move the coordinator, current guarded-write protection, q2 adapter and reusable tests into an independently packaged monorepo subproject. Preserve cache-era behaviour. Expose `TaskCoordinator` for standalone users and keep `AsyncManager`, settings translation, existing public entry points and HTMX responses in PowerCRUD.
3. ✅ Verify the wheel and sdist and exercise the installed coordinator independently. Verify PowerCRUD as an optional consumer of the installed artifact and exercise synchronous PowerCRUD with both optional distributions absent.
4. ✅ Re-run the [pre-extraction baseline](review_post_D/review_2_baseline_results.md) after separation, map moved test cases and review any behavioural change explicitly. Verify old compatibility paths, prepare one runnable standalone example, and record issue 13 acceptance evidence. Any standalone HTTP progress endpoint requires explicit task-level authorisation.

<a name="phase-f--formalise-and-enforce-the-lifecycle"></a>

## ✅ Phase F — Formalise and enforce the lifecycle

1. ✅ **F1 — Agree the lifecycle contract.** Define transition guards, start and outcome evidence, deadline meanings, acknowledgement rules and permitted status changes.
2. ✅ **F2 — Enforce transitions and expiry rules.** Correct expiry after start, make lifecycle reads observational, and verify claim and reconciliation races.
3. ✅ **F3 — Verify q2 duplicate and final delivery.** Prove live suppression, final acknowledgement and operator recovery through a separate q2 worker.
4. ✅ **F4 — Approve access and verify transaction boundaries.** Complete external review of task delegation and rollback on the actual write alias.
5. ✅ **F5 — Verify authorised Request stop.** Block retries after an accepted stop and prove rollback, commit precedence and safe release on supported bulk writes. [Stop-request acceptance](0_async_hardening-notes.md#stop-request-acceptance)
6. ✅ **F6 — Document the lifecycle and storage handoff.** Map cache recovery and external obligations, reconcile the specification and diagram with test evidence, and record the Phase G proof requirements.

## ✅ Phase G — Replace authoritative cache storage

1. ✅ Review and approve the portable guarded-write design before implementation. Specify commit and rollback evidence, safe writer handover, and the write alias and isolation boundaries. [Approved G1 design](phase_G/phase_G_g1_design_draft.md)
2. ✅ Replace authoritative cache records with coordinator-owned database tables. Define and test atomic acquisition, renewal, replacement, release, reconciliation and stale-worker rollback under the same lifecycle contract.
3. ✅ Set timeout, delivery identity retention and key reuse policies. Verify publication and cleanup recovery. G3.5 records the proven replacement and Michael's approval. G5.3 removed WriteGuard and the cache-backed fallback.
4. ✅ G4 measured resource and query costs and completed the approved tuning. [Results and review closeout](phase_G/phase_G_g4_results.md#reviewer-acceptance-and-bind-diagnostics)
5. ✅ G5 removed the cache-backed coordination store and verified database capability and startup checks, the F6 comparison, and PostgreSQL hard-timeout recovery. The manual SQL Server gate carries forward to H1. [Final verification](phase_G/phase_G_g5_3_3_results.md) · [Hard-timeout evidence](phase_G/phase_G_g5_4_2_results.md)

## Phase H — Validate and release

Detailed work in the [Phase H plan](phase_H/phase_H_plan.md) and [notes](phase_H/phase_H_notes.md).

1. ✅ Pass PostgreSQL concurrency, rollback and timeout acceptance and the manual SQL Server matrix. Meet the paired benchmark thresholds against the cache-based baseline. [Database verification scope](0_async_hardening-notes.md#database-verification-scope) · [Paired benchmark](phase_H/phase_H_h1_4_results.md)
    1. ✅ After external review, complete the reusable manual SQL Server race, recovery, retirement and deletion checks. The opt-in command and verified configuration are recorded in the [Phase H notes](phase_H/phase_H_notes.md#phase-h1--verify-concurrency-recovery-and-performance). MySQL/MariaDB and Oracle remain supported and unverified.
2. ✅ Verify built artifacts, real q2 delivery, the standalone example and PowerCRUD integrations, including authorised progress and stop, synchronous dependency-free use and both template packs.
    1. ✅ Both background Books views use built-in persistence. The synchronous Books view demonstrates custom validation, and the sample reference describes both paths.
    2. ✅ Verify all Books paths against the release artifacts, including the mixed 1,000-Book update. Audit dependent tests, benchmarks and docs. Record the 0.9.18 compatibility change for the H3 upgrade note. Retain the refusal of custom persistence for coordinated background updates. [Scope and evidence](0_async_hardening-notes.md#books-custom-backend-and-background-bulk-updates)
    3. ✅ Verify the upgrade from released 0.9.19, including migrations, intact application data and one completed background job. Follow the documented downgrade to 0.9.19, verify the app runs and data is intact, and record the exact schema steps for H3.
3. 🔳 Verify the coordinator and PowerCRUD documentation and the single PowerCRUD release draft with upgrade instructions. Michael reviews the coordinator Overview before release. [H3 scope and acceptance](0_async_hardening-notes.md#h3--update-stable-documentation-before-publication)
4. 🔳 Bundle Task Coordinator in PowerCRUD 0.10.0 and verify the branch and trial artifacts. Michael merges to main and releases. Verify the published package only on Michael's request. [H4 checklist](phase_H/phase_H_plan.md#h4--bundle-task-coordinator-in-powercrud-0100)
