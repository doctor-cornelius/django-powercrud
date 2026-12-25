# Async hardening discussion and decisions

## Direction after Phase D

The [roadmap](master.md) and [checklist](0_async_hardening-plan.md) set the sequence for independent packaging, lifecycle formalisation, database storage redesign, then a single production cutover. See the [review evaluation](review_post_D/review_evaluation.md) and [review decisions](review_post_D/review_decisions.md).

The coordinator owns reservations, attempts, leases, guarded writes, outcomes and reconciliation, with a narrow q2 adapter. PowerCRUD owns CRUD, application settings translation, legacy entry points and HTMX presentation. The authoritative store will use coordinator-owned database tables. Django cache remains available for non-authoritative progress, and Redis can still be used for caching and q2 delivery.

Released-version exposure and an interim patch are outside this review. DDMS does not use PowerCRUD async. Its separate q2 schedules are outside the coordinator cutover.

### Evidence carried forward

Phases A–E record the verified hardening and extraction work. Issues 1–12 retain their Phase D dispositions. Phase E closed issue 13 after installed-artifact verification and the backend replay. Future work follows the Phase F–H sections below. Reuse the applicable regressions once storage changes. [D3 closeout](phase_D/phase_D_notes.md#d3-example-and-issue-review) · [E4 closeout](phase_E/phase_E_notes.md#phase-e4--repeat-the-baseline-and-close-issue-13)

Review 1 reproduced the cache failure and the managed transaction rollback when loss was detected before commit. Review 2 established six passing pre-extraction backend cases with no skips. The Phase D walkthrough supplies existing normal-worker and template-pack evidence. These are separate proofs, with the limits recorded alongside each. [Audit](review_post_D/review_1_audit_results.md) · [Baseline](review_post_D/review_2_baseline_results.md) · [Phase D walkthrough](phase_D/phase_D_notes.md#d21-live-browser-walkthrough)

## Key Async Hardening Issues

[Issue #34](https://github.com/doctor-cornelius/django-powercrud/issues/34) covers lazy django-q imports, delayed queue settings access, graceful inactive behavior, targeted configuration errors, misconfiguration tests, and documentation. Its comment also proposes Django Tasks and presentation improvements; those are deferred here.

This table is the complete hardening register: it includes every requirement in the body of issue #34 plus the additional review findings. The Django Tasks and presentation proposals in the issue comment remain deferred. Numbers are stable references used by the plan; append new issues rather than renumbering existing entries. 🔳 means incomplete; change it to ✅ only when the outcome and relevant verification are complete, recording evidence in these notes. Phase completion alone does not close an issue that still needs later integration verification.

The additional findings originated in read-only inspection. [A2](phase_A/phase_A_a2_results.md#2-findings-113) records their qualifications and evidence limits, and [A1](phase_A/phase_A_notes.md#a1-draft-contracts-for-discussion) records the settled contracts. Inspection does not by itself establish a failing runtime reproduction or a completed production fix.

| No. | Done | Area / source | Current observation | Required investigation or outcome |
|---|---|---|---|---|
| 1 | ✅ | Optional dependencies (#34 §2.1) | B2–B4 isolate q2 runtime imports. D1 verifies synchronous editing with django-q2 absent and a targeted launch error before any task state is created. [D1 evidence](phase_D/phase_D_notes.md#d1-implementation-and-verification). | Load/cache q2 dependencies lazily through a helper; dormant imports stay safe and explicit use without q2 produces a friendly targeted error. |
| 2 | ✅ | Configuration (#34 §2.2, plus review) | C1 added early validation and D1 verified lazy imports and targeted errors for unconfigured Django, invalid settings, app registration, queue configuration and cache capabilities. [D1 evidence](phase_D/phase_D_notes.md#d1-implementation-and-verification). | Delay `Q_CLUSTER` access until settings are configured and async is explicitly used; validate settings shapes, installed apps, cache capabilities, and queue setup with targeted early-use errors. |
| 3 | ✅ | Enablement (#34 §2.3, plus review) | D1 verified accepted-job polling, completion and lock release after disablement. D3 reconciled enablement guidance and verified the disabled sample response. [D3 evidence](phase_D/phase_D_notes.md#d3-example-and-issue-review). | Define consistent manager/mixin behavior when disabled or dependencies are missing, explicit-launch versus view fallback rules, and clear inactivity logs; do not strand existing tasks by disabling cleanup. |
| 4 | ✅ | Misconfiguration coverage (#34 §2.4) | D1 verifies missing and malformed settings, absent and partial q2, unconfigured Django, invalid cache and queue configuration, and a normal synchronous save in the isolated environment. [D1 evidence](phase_D/phase_D_notes.md#d1-implementation-and-verification). | Verify missing/wrong `POWERCRUD_SETTINGS`, unconfigured settings, absent/partial q2 setup, and invalid cache/queue configuration yield clean local failures; cover dormant sync usage independently. |
| 5 | ✅ | Documentation and examples (#34 §2.5, plus review) | D3 ran the corrected sample worker through normal Compose delivery and verified conflict rejection, completion and reservation reuse. Stable setup, observation, cleanup and testing docs were reconciled. [D3 evidence](phase_D/phase_D_notes.md#d3-example-and-issue-review). | Clarify sync-by-default/async-opt-in behavior in README and guides, document minimal-settings test commands, add release notes, and fix examples to reserve once and pass required worker arguments consistently. |
| 6 | ✅ | Status (review) | C3 distinguishes unavailable status from retained outcomes. D1 and D2 verified progress, result retention and sample presentation. [D3 evidence](phase_D/phase_D_notes.md#d3-example-and-issue-review). | Keep missing/expired/unknown distinct from explicit terminal outcomes and preserve failure information for polling. |
| 7 | ✅ | Operation failure (review) | C3 separates execution and business outcomes. C7 and D2 verified the failed Books operation, saved validation reason and zero changes. [D3 evidence](phase_D/phase_D_notes.md#d3-example-and-issue-review). | Keep business-operation failure visible even when a function returned normally; retain useful result/error details. |
| 8 | ✅ | Launch ordering (review) | C4 verified launch ordering, rejection and uncertainty. C7 verified sample submission after commit. [D3 evidence](phase_D/phase_D_notes.md#d3-example-and-issue-review). | Fast or synchronous completion cannot be undone by late registration, progress reset, or lifecycle events. |
| 9 | ✅ | Concurrent registry (review) | C5 synchronized concurrent membership updates on Redis and DatabaseCache and verified unrelated entries survive. [D3 evidence](phase_D/phase_D_notes.md#d3-example-and-issue-review). | Concurrent launches and completions cannot lose unrelated entries. |
| 10 | ✅ | Lock lifecycle (review) | C5 verified reservation ownership, expiry and replacement, rollback and lease loss within the recorded backend limits. [D3 evidence](phase_D/phase_D_notes.md#d3-example-and-issue-review). | Cover expiration/reacquisition, ownership-safe release, partial failures, tracking updates, and repeated descendant registration. |
| 11 | ✅ | Reconciliation (review) | C6 verified evidence-based reconciliation and explicit force cleanup, including both force/result orderings. C7 verified the reporting integration. [D3 evidence](phase_D/phase_D_notes.md#d3-example-and-issue-review). | Establish safe reconciliation and explicit force-cleanup semantics; missing result rows alone do not prove abandonment. |
| 12 | ✅ | Manager identity (review) | C2 verified retained manager identity and strict configuration errors. C5 and C7 exercised the reconstructed manager and descendant context. [D3 evidence](phase_D/phase_D_notes.md#d3-example-and-issue-review). | Preserve identity/configuration across all paths and make invalid explicit configuration observable. |
| 13 | ✅ | API boundaries (review) | Standalone and PowerCRUD jobs ran against installed wheels and sdists through separate q2 workers. Synchronous PowerCRUD saved with both optional distributions absent. E4 verified legacy paths and retained state against installed wheels, ran the standalone example and replayed all six backend cases. [E3 runtime results](phase_E/phase_E_notes.md#runtime-results) · [E4 closeout](phase_E/phase_E_notes.md#phase-e4--repeat-the-baseline-and-close-issue-13) | Separate queue transport and app integration, and explicitly account for existing compatibility behavior. |

Relevant implementation: `src/powercrud/_coordinator/` owns configuration, reconstruction, manager algorithms, q2 access, context, tracking, and polling. PowerCRUD integration remains in `src/powercrud/async_manager.py`, `async_hooks.py`, `async_context.py`, `async_dashboard.py`, `tasks.py`, `schedules.py`, `conf.py`, `mixins/async_mixin.py`, and `management/commands/pcrud_cleanup_async.py`.

Existing coverage now lives in `src/coordinator_tests/` for reusable behavior, `src/tests/test_async_compatibility.py` for public compatibility, and the consumer async mixin, CRUD worker/persistence, command/schedule, minimal-settings, and sample tests. The historical A3 ledger and Phase B ownership addendum map the moves. Reuse and strengthen behavioral coverage rather than testing incidental helper structure.

## Sample demonstration coverage matrix

Read-only audit completed on 2026-11-04 across sample views/models/services/backends, async and CRUD tests, default/Bootstrap/minimal settings, Playwright coverage, and sample/async guides. “Evidence” records inspected coverage, not executed tests. The status means the scenario was audited; follow-up acceptance work remains open.

| ID | Intended demonstration | Existing implementation and user entry | Inspected evidence and limits | Owner / phase | Gap and follow-up acceptance | Hardening issues | Audit |
|---|---|---|---|---|---|---|---|
| D1 | Queue bulk update and delete only at the configured selection threshold; show progress and successful completion. | `BookCRUDView` and `PowerFieldBookCRUDView` enable async at 2 selected records; Book delete sleeps to make duration visible. `AsyncTaskRecordCRUDView` points users from task list to progress. | Async mixin unit tests cover thresholds and launch payload; Playwright covers bulk selection, but async template-pack test checks the queued fragment only. No browser flow launches update/delete, waits for worker completion, and observes the dashboard. The q2 end-to-end-named test mocks enqueue to invoke the worker inline. | PowerCRUD sample / D, with execution contract in package / F | Keep one clear sample path for update and delete, with repeatable setup/run instructions and observable queued → progress → success behavior. Add real worker/browser coverage only if the full stack can deterministically exercise it; label inline/mock tests accurately. | 4, 6–8, 13 | ✅ |
| D2 | Prevent overlapping work and show locked records/actions until safe release. | Book rows use lock-sensitive normal Edit action; inline lock metadata and CRUD conflict handling consume manager state. | Unit tests cover conflict primitives, mocked single-record conflicts, inline locked responses/metadata, and async delete short-circuit. No user flow visibly holds a real job open, attempts overlapping bulk/single edits, then verifies unlock after completion. | PowerCRUD sample / D; coordinator lock contract / C | Reuse delayed book operation to show lock-sensitive action and one conflicting edit while running, then verify the row becomes editable after completion. Cover stale/expired locks in coordinator tests, not a UI-only demo. | 8–11 | ✅ |
| D3 | Show the same business validation failure in synchronous and queued bulk update paths. | `Bulk Validation Sample Book` refuses bestseller promotion; `BookBulkUpdateService` is shared by sync hook and async backend. Page help explains below/at-threshold outcomes. | Sample tests cover service payload, backend propagation, mocked `bulk_update_task` failure/progress, and synchronous modal rerender. No browser test verifies async dashboard failure details; synchronous and async user feedback intentionally differ. | PowerCRUD sample / C,D | Keep the existing scenario; document steps and expected outcomes. Verify the synchronous modal retains validation detail and the queued path records a truthful failed outcome and useful error in dashboard/progress after lifecycle hardening. | 5–7 | ✅ |
| D4 | Show parent task context, descendant locks, and progress propagation without launching nested work. | `Book.save()` detects task context, registers related Genre IDs, and reports child progress; outside context it follows ordinary save behavior. | Sample tests mock `task_context`, conflict registration, manager, and sleep; they prove branching and calls but not lock visibility or actual nested execution behavior. | PowerCRUD sample / D; generic context API / package | Keep a concise sample explanation and focused sample test. Package tests own context isolation, manager reconstruction, and descendant registration semantics; add an end-to-end descendant lock demo only if users can meaningfully observe it. | 10, 12–13 | ✅ |
| D5 | Show dashboard lifecycle, custom manager, progress detail, success/failure, and cleanup metadata. | `SampleAsyncManager` tracks `AsyncTaskRecord`; async tasks list/detail and View Progress action expose state. | Tests cover create/progress/complete/fail/cleanup persistence, formatting, and detail rendering. Playwright test only checks async row-action icon layout using a pre-created successful row; it does not poll a live task. Filter/time tests exercise dashboard filters and display formatting. | PowerCRUD sample / D; reusable tracking contract / package | Retain dashboard as the PowerCRUD integration example. Add a user-driven launch/progress/terminal display path and verify DaisyUI plus Bootstrap rendering. Generic model tracking tests move to package suite; rendered CRUD dashboard remains consumer coverage. | 6–8, 12–13 | ✅ |
| D6 | Explain manual/scheduled cleanup and demonstrate stale task reconciliation safely. | `pcrud_cleanup_async`, `cleanup_async_artifacts`, and q2 schedule entry point call manager cleanup. | Tests cover disabled scheduling and command output; manager tests mock completed/running task rows and check artifact removal. No demonstrated abandoned-worker case establishes when locks may safely be reclaimed. | Cleanup CLI/integration ownership decided in A1; reusable behavior / package, wrapper / PowerCRUD | Do not create a user-facing cleanup demo claiming abandoned recovery until reconciliation semantics settle. Acceptance is truthful command report output and a test distinguishing running, completed, absent, and stale work; document manual command and scheduling. | 3, 5, 11, 13 | ✅ |
| D7 | Keep synchronous PowerCRUD usable under minimal settings; validate async setup differences automatically. | `tests.settings_minimal` removes django-q, `POWERCRUD_SETTINGS`, and async cache config while retaining PowerCRUD/sample. Bootstrap inherits async-enabled defaults and changes presentation settings. | Minimal-settings tests cover imports and sync form/bulk-delete paths. `tests.settings` configures q2 sync mode and file-based caches; it is not proof of separate worker execution. `tests.settings_bootstrap` inherits that config. | PowerCRUD configuration tests / C,D; package config tests / A,E | Use automated settings/process tests rather than sample screens for missing/wrong settings, package absent, q2 absent/in `INSTALLED_APPS` mismatch, cache variants, and import-before-settings. Verify Bootstrap only for presentation parity, not a distinct async backend/configuration. | 1–5, 13 | ✅ |
| D8 | Demonstrate ordinary background work using the extracted coordinator without PowerCRUD. | No standalone implementation or sample app currently exists. Async Manager guide contains a custom callable example, but imports PowerCRUD's manager. | Documentation example is not an independent runnable proof; current async tests import PowerCRUD/sample code. | Standalone package example / E,F | Deliver one small independently runnable Django example (recommended: a non-CRUD maintenance task with progress and lifecycle/tracking) using the installed package and q2. Include setup, launch, observe, and cleanup instructions; ensure its tests/settings do not install PowerCRUD/sample. | 1–4, 12–13 | ✅ |

The audit confirms a good sample foundation; additions should focus on observable successful execution and truthful terminal feedback. Do not add a screen for every settings permutation. Use isolated automated settings/process tests for configuration and dependency variants, and treat a real worker/cache as a separate integration proof.

## Work size and delivery

The full scope is substantial: it combines correctness work around shared state and worker timing, internal separation, an independently maintained distribution, and compatibility migration. Establishing the boundary is smaller than proving lifecycle and locking guarantees and verifying the extracted artifact. Treat Phases A–F as incremental reviewable changes, not one large refactor. No reliable calendar estimate is established; reproduction results, supported cache guarantees, compatibility decisions, and repository/release setup will determine the effort.

## Test Ownership Review

Reviewed existing test definitions, representative bodies, worker helpers, test settings, shared fixtures, and runner configuration on 2026-11-04. This was read-only inspection; no tests were executed. Coordinator test ownership must be separated early in Phase A, before the structural changes in Phase B, and maintained throughout hardening and extraction.

| Current location / coverage | Future owner | Required separation |
|---|---|---|
| `src/tests/async_tests/test_sys_functions.py`: `TestActiveTasks`, `TestConflictDetection`, `TestAtomicReservation`, `TestConcurrentAccess`, `TestTask3LaunchPattern`, `TestTask3ActiveTasksIntegration`, `TestTask3ProgressIntegration`, `TestTask3StatusMethods` | Coordinator core, with q2-specific assertions in its adapter tests | Split by behavior; replace sample model/manager dependencies and old module patch paths. Retain behavioral assertions while correcting intentionally changed contracts. |
| Same file: `TestSysFunctions`, `TestCleanupUtilities`, `TestTask3CompletionHooks`, `TestAsyncHookHelpers`, `TestTask3EndToEndIntegration` | Coordinator core and q2 adapter/integration suite | Separate generic state/lifecycle assertions from q2 result translation, dependency loading, and actual worker execution. Cleanup scenarios need realistic absent-result and running-task cases. |
| Same file: `TestProgressPolling`, `TestModelTrackingAsyncManager` | Coordinator's optional Django endpoint/model-tracking modules | Supply package-owned URL configuration and a minimal tracking test model instead of `sample.AsyncTaskRecord`; keep PowerCRUD-rendered pages in consumer coverage. |
| Same file: `DummyConflictView`, `TestSingleRecordConflicts`, `AsyncMixinManagerResolutionTests` | PowerCRUD integration | Keep CRUD conflict rendering and view/global configuration precedence here, testing the coordinator's public contract. |
| `src/tests/test_async_context.py` | Coordinator context/locking tests | Replace `sample.Book` model-resolution dependency with a minimal test model and verify configured manager propagation and descendant registration. |
| `src/tests/test_async_hooks.py` | Coordinator q2 hook/progress helper tests | Move with supporting helpers; consolidate overlap with `TestAsyncHookHelpers` after checking that distinct cases remain covered. |
| `src/tests/async_tests/workers.py` | Coordinator q2 integration support | Keep worker functions importable by child processes; remove PowerCRUD imports when the production boundary permits and avoid silently masking failures in tests intended to prove progress. |
| `src/tests/test_async_mixin_extended.py` | PowerCRUD integration | Keep threshold/queue decisions, manager configuration selection, queue failure responses, and bulk persistence metadata here. |
| `src/tests/test_powercrud_tasks_and_utils.py` | Split | Keep bulk update/delete workers, persistence delegation, help commands, and PowerCRUD URL wiring here. Move reusable scheduler behavior with coordinator tooling; retain PowerCRUD compatibility-wrapper tests if wrappers remain. Split its module-wide transaction monkeypatch away from unrelated tests. |
| Async cleanup cases in `src/tests/test_management_commands.py` | Split | Test package-owned cleanup command behavior in the coordinator suite; keep any legacy `pcrud_cleanup_async` wrapper/setting translation tests in PowerCRUD. Do not move unrelated command coverage. |
| `src/tests/test_minimal_settings_no_async.py`, `test_conf_logging_validators.py` | PowerCRUD, plus new independent coordinator configuration tests | Keep synchronous CRUD/template/default-setting assertions here. Add coordinator early-import and misconfiguration coverage using isolated settings/processes rather than copying PowerCRUD assertions. |
| `src/sample/tests/test_async_samples.py`: `SampleAsyncDashboardTests`, `SampleAsyncContextDemoTests` | PowerCRUD sample integration, with generic contracts covered independently in coordinator | Keep sample manager formatting, model-save integration, and rendered dashboard detail coverage here; use minimal package-owned models for reusable lifecycle tests. |
| Same sample file: form dependencies, tutorial services/backends, guards, bulk validation; `test_inline_editing_mixin.py` lock metadata; presentation/browser coverage | PowerCRUD/sample integration | Keep domain persistence, CRUD permissions/affordances, locked-row display, and DaisyUI/Bootstrap behavior here; these are consumers of coordination. |

### Test layout and independence

Initially keep future package tests in a dedicated repo-local tree such as `src/coordinator_tests/`, outside `src/tests/` so they do not inherit PowerCRUD's `conftest.py`. Keep consumer tests in `src/tests/` and `src/sample/tests/`. The coordinator tree should group core behavior, q2 adapter behavior, optional Django integrations, and actual worker/cache integration. This location is provisional; the ownership boundary is the requirement.

Give the coordinator suite its own settings, URLs, fixture scope, minimal test app/models, and top-level worker helpers. During the internal stage it necessarily imports the coordinator's current `powercrud` module paths, but it must not depend on CRUD/sample imports, sample models, or PowerCRUD app installation once Phase B establishes the boundary. At extraction, move this suite with the implementation and update its import/patch paths; keep PowerCRUD contract tests here against the installed distribution. Avoid a permanently duplicated coordinator suite.

The root `pytest.ini` selects `tests.settings` and `--cov=powercrud`; directory separation alone will not make the suite independent. Provide explicit suite configuration/runner selection and coverage targets, maintain discovery of both suites in `runtests` and CI, and verify they run separately. For missing-dependency and settings-not-configured cases, use genuinely isolated processes/environments; removing an app from `INSTALLED_APPS` does not prove a distribution is absent.

### Observed fixture and evidence limitations

These describe the pre-A3 baseline. The [A3 ledger and dependency record](phase_A/phase_A_a3_results.md#relocation-ledger) identify the current test locations, replaced fixtures, and remaining production dependencies.

- `test_sys_functions.py` imports `AsyncMixin`, sample models, and `SampleAsyncManager` at module scope, coupling otherwise reusable tests to CRUD and the sample app.
- `tests.settings` installs the full PowerCRUD/sample stack, configures file-based caches, and sets `Q_CLUSTER['sync'] = True`. `tests.settings_minimal` removes q2 from installed apps but still installs PowerCRUD/sample and does not prove q2 is uninstalled.
- `src/tests/conftest.py` clears shared caches before/after every test, while `AsyncManagerTestMixin` also clears its entire cache. Replace inherited cleanup with suite-owned isolated aliases/namespaces and explicit resource cleanup before introducing concurrent tests.
- `TestConcurrentAccess.test_concurrent_atomic_reservation` explicitly performs sequential attempts. It verifies conflict behavior, not simultaneous interleavings. The cache-add test is sequential too; neither proves cross-process atomicity of the configured backend.
- `TestTask3EndToEndIntegration.test_e2e_launch_execute_cleanup_cycle` starts from a cluster-enabled base but patches enqueueing to call the worker inline. Keep useful mocked coverage, label it accurately, and add actual worker/completion integration separately; qcluster probe coverage is not a full lifecycle proof.
- Some existing assertions encode behavior under review, including clearing all active tasks and current manager fallback/status semantics. Preserve baseline coverage during the structural split, then update expectations with explicit regression cases when contracts change.

Add genuine synchronized concurrency, ownership-expiry/reacquisition, fast/synchronous completion, missing-result reconciliation, failure preservation, and installed-artifact checks in the owning suite as their hardening work proceeds. File names or test counts alone do not establish those guarantees. These test changes support hardening issues 1–13, especially coverage issue 4 and boundary issue 13; they are not a separate feature expansion.

## Plan Phases

These are cross-phase summaries. Elaborate working detail in phase folders as they become active; [Phase A notes](phase_A/phase_A_notes.md) hold the current phase detail. The numbered hardening register above remains the single shared completion checklist.

### Phase A: Define ownership and behavior

**Complete on 2026-11-04.** Contracts are settled, findings and support claims are qualified, sample scenarios are audited, and the reusable suite has been separated and verified. See the completion record below; production hardening remains in later phases.

#### Phase A completion and handoff

Use this section as the cross-phase entry point. Keep detailed decisions/evidence in `phase_A/`, the numbered issue register and D1–D8 matrix in this file, and implemented testing instructions in the [stable testing guide](../../mkdocs/reference/testing.md). No additional master-level report is needed.

| Record | What later phases should take from it |
|---|---|
| [Agreed A1 clauses C1–C6 and resolved Q1–Q10](phase_A/phase_A_notes.md#a1-draft-contracts-for-discussion) | Authoritative behavioral requirements, compatibility commitments, scope exclusions, acceptance scenarios S1–S6, and owners. These are agreed requirements, not implemented guarantees. |
| [A2 results and review corrections](phase_A/phase_A_a2_results.md) | Qualifications for all 13 issues, supported-configuration claims, launch/context findings, missing proofs, and test ownership. The earlier [audit](phase_A/phase_A_audit.md) is historical supporting evidence. |
| [A3 relocation ledger](phase_A/phase_A_a3_results.md#relocation-ledger) | Every old/new node and helper replacement; 63 reusable cases moved, 11 consumers retained/accounted for. Use pre-A3 commit `6172d501` for historical test-source references. |
| [Non-coverage review](phase_A/phase_A_noncoverage_review.md) | Requirement-by-requirement assessment, selection repairs, and confirmation that all 74 original cases and 232 assertions remain accounted for. |
| [Final coverage/verification follow-up](phase_A/phase_A_coverage_results.md) | Final artifact layout, removed workaround, real artifact proofs, and fresh full server results: 114 coordinator passes; 1,055 consumer passes/23 skips; four minimal and 31 Bootstrap passes. |

Carry these requirements into subsequent plans:

- **Phase B:** isolate q2 and make coordinator configuration explicit while preserving established behavior. Current `powercrud` imports, configuration/logging helpers, `POWERCRUD_SETTINGS`, hook paths, and namespaces remain documented dependencies to remove/adapt. Keep compatibility consumers in PowerCRUD; move adapter patch targets when the implementation actually moves.
- **Phase C:** implement the agreed outcomes with intentional regression changes. Missing-progress success, invalid-manager fallback, and current cleanup/order expectations remain preserved baseline behavior. Do not treat their passing tests as contract compliance or silently change them during Phase B.
- **Backend guarantees:** follow the [C5 backend scope decision](phase_C/phase_C_notes.md#c5-protect-shared-registries-and-resource-ownership) for supported coordination caches and preserve the agreed q2 broker/result-storage combinations. File caches, synchronous probes, mocked hooks, and sequential reservations do not certify concurrency or real workers. q2 1.11.1 source inspection does not certify the entire allowed version range; return concrete feasibility limits for agreement.
- **Scope commitments:** new retry features, durable orchestration/replay, guaranteed notifications, and rolling in-flight upgrades remain excluded under Q6–Q10. Commit-safe submission, owner-safe locking/recovery, truthful outcomes, terminal retention, and compatibility/drained upgrades remain required. Keep the detailed contracts in A1 as the source of truth.
- **Phases D–F:** retain sample/domain/presentation assertions and follow the existing D1–D8 owners/acceptance. Prove actual worker/result modes, concurrency, absent dependencies, and installed-package use in their assigned phases. Move the coordinator suite with extraction rather than duplicating it.
- **Verification:** keep the two settings environments/processes separate and put new tests in their owning suite. Runner selections and coverage are now stable and documented. Phase A ran no browser tests or CI workflows and makes no claim that those passed.

Phase A completion closes the preparation/test-separation phase only. Hardening-register issues 1–13 stay open until their production outcomes and relevant later verification are complete. Phase B subsequently implemented and verified the [B1 technical specification](phase_B/phase_B_notes.md#b1-technical-specification--2026-11-07); its completion and handoff are recorded below. Package naming and publication decisions remain assigned to Phase E.

### Phase B: Establish the internal boundary

Detailed work: [Phase B plan](phase_B/phase_B_plan.md) and [notes](phase_B/phase_B_notes.md).

**Complete on 2026-11-07.** B1 specified the boundary; B2 isolated q2; B3 moved reusable coordination behind explicit configuration; B4 reviewed compatibility/assertion ownership, repaired refactor regressions, and verified both server suites. Detailed review, node mapping, commands, and limits are in the [B4 results](phase_B/phase_B_notes.md#b4-review-and-handoff--2026-11-07).

#### Phase B completion and handoff

The internal coordinator owns cache coordination, lifecycle/progress, context, reconstruction, optional model tracking, and a factory-bound progress endpoint. Its q2 adapter owns lazy runtime access and direct submission/results/completion translation. Public PowerCRUD wrappers retain settings translation, legacy constructors/launch/resolution/hooks/URLs; CRUD workers, persistence, sample dashboards, commands, schedules, and presentation stay with PowerCRUD. Both launch APIs share one submission sequence, and legacy workers receive no new metadata kwargs.

B4 corrected UUID spelling/empty-key handling, falsey enqueue-ID handling, subclass/config resolver behavior, default reconstruction preparation, and explicit executor selection. It also repaired suite helpers that masked snapshot bindings and made the suite worker reconstruct supplied metadata. The detailed ownership addendum supplements A3 without rewriting historical evidence; actual tracking ORM and sample/CRUD consumer assertions remain covered.

Final separate container runs passed **141 coordinator tests** and **1,081 consumer tests**, with **23 consumer skips, 110 deselections, and 8 existing deprecation warnings**; the runner also completed **4 minimal-settings** and **31 Bootstrap** passes. Python 3.14.6/Django 6.1.2 were reported. Coordinator coverage is 86%; these results establish the reviewed structural/compatibility behavior within the test limits below. Exact commands, timings, raw artifact boundaries, and prior B2/B3 evidence remain in the [phase verification record](phase_B/phase_B_notes.md#b4-verification-evidence).

Phase B completes the structural internal separation in roadmap step 2a. It does not close any of issues 1–13: each still needs intentional hardening or later integration/backend evidence. Existing missing-progress success, ordinary `False` result interpretation, post-enqueue ordering/progress reset, legacy identity/fallback rules, shared-set registry updates, ownership-blind release, and missing-row cleanup remain explicit Phase C work. Snapshot transport does not establish automatic context propagation or retained identity.

Next, prepare Phase C's detailed plan from A1 C1–C6, B1 D1–D7, the seven identity wrinkles, and this register; use the [detailed B4 handoff](phase_B/phase_B_notes.md#phase-c-handoff). Keep corrected samples aligned with D1–D6. Real worker delivery, cache concurrency/leases, result-storage modes, genuinely absent distributions, and installed-package behavior require their assigned C/D/F evidence. The implementation remains in the PowerCRUD distribution; package naming, migration/drained-upgrade decisions, standalone extraction, and publication remain later work.

### Phase C: Harden configuration and lifecycle

Fix confirmed behavior within the boundary, in focused changes with regression tests. Cover early/unconfigured imports, absent/partial q2 setup, wrong/missing settings, invalid cache configuration, enqueue/cache failures, manager reconstruction, application failures, fast completion, concurrent registry/lock updates, expiration, and reconciliation. Preserve terminal outcomes and make completion/cleanup safe to repeat. Consider transaction visibility at launch when defining the enqueue contract; do not promise atomic database-and-broker delivery without an implementation that provides it.

### Phase D: Verify separation and document the contract

Prove reusable behavior from an ordinary Django launch site without PowerCRUD views/mixins/templates and prove dormant PowerCRUD imports without the background-task stack. Verify integration through CRUD operations, model tracking, polling, and both DaisyUI and Bootstrap presentation. These checks prepare for extraction; they do not create the standalone package.

Implementation tests must run inside the Django container in the full Compose environment using `runtests`, as required by repository guidance. Phase A's executed baselines and limits are linked in its completion record; later verification must record its own runtime evidence.

Update the stable docs below, minimal-settings test instructions, and release notes to describe verified behavior. Preserve these planning notes until the user requests archival.

### Phase E — Extract and verify the coordinator package

- Install `django-task-coordinator` and import `TaskCoordinator` from `task_coordinator` for standalone use. PowerCRUD keeps `AsyncManager` as its public API. Check import-name conflicts and settle the Django app label before migrations or changes to persisted paths. Inventory import paths for queued callables, completion hooks, configured managers and scheduled cleanup, plus signal registration, namespaces, setting and route compatibility, Django app labels and tables. Determine which old paths must remain callable and which can transition at a drained cutover. Retain current guarded-write behaviour during extraction. The unreleased WriteGuard model, migration identity and API carry no public compatibility commitment.
- Package the existing logic with its own metadata, settings, models, migrations, tests, docs and versioning. Keep the existing q2 contract and cache-era protocol during the move. Prove isolation using installed artifacts in environments without a sibling source checkout. A minimal q2 example should show launch, progress, completion and reservation reuse. The coordinator provides progress data. A standalone HTTP route is optional and must let the host application authorise access to each task and keep internal errors out of client responses. PowerCRUD retains its HTMX presentation and route names. Agree any access-policy change to the existing PowerCRUD endpoint explicitly.
- Keep old public imports, hook paths, settings and URL names and routes working through the first PowerCRUD release that uses the extracted package and at least one subsequent PowerCRUD minor release. Announce any removal as a breaking change. Keep those paths in PowerCRUD's compatibility layer. Record any proposal to change assertions or compatibility separately from the move. [A1 compatibility decision](phase_A/phase_A_notes.md#questions-to-settle-together)

### Phase F — Formalise and enforce the lifecycle

The [lifecycle contract](phase_F/phase_F_lifecycle_contract.md) was approved on 2 December 2026. F2 proves enforced guard coverage for automatic release or uses the audited override for unresolved unguarded attempts. F3 verifies receipt recovery alongside cache-capacity guidance and validation and records how often operator recovery is needed.

- Use execution-scoped start evidence that survives transitions and attempt-scoped outcome evidence that distinguishes confirmed commit, confirmed rollback, known failure and uncertainty. Define queue-wait, running-lease and publication deadlines separately. Make lifecycle reads observational and require explicit guarded transitions for expiry and reclamation.
- Resolve races involving unconfirmed submission, duplicate or delayed delivery, retry, and late completion versus force-close. A known-final delivery is acknowledged independently of result visibility. Missing evidence must preserve uncertainty and prevent an old delivery from claiming work it no longer owns.
- Record the current cache mechanisms and guarantees before implementation. Identify what transactions can replace and which publication, callback and external-cleanup obligations survive. Use authoritative outcome evidence for status and progress data for the progress bar. [Phase F plan](phase_F/phase_F_plan.md) · [Phase F notes](phase_F/phase_F_notes.md)

#### Stop-request acceptance

- Agree who can poll task progress and what details they can see before implementing the control. Require task-level authorisation, POST and CSRF protection for stop. Return safe denial and error responses.
- Bind an accepted request to the active execution and attempt and prevent subsequent retries for that execution. The UI shows **Stop requested** while the worker is still running or the outcome is uncertain. Stale requests leave later attempts unaffected.
- Check for stop at safe checkpoints. Show **Stopped** only when acting on the stop caused rollback, the outcome is recorded, and its reservations have been released safely. An unrelated rollback error shows **Failed** with error details and retry stays blocked. If commit wins, preserve the committed result and show **Completed**. Verify the actual write alias for bulk update and delete, including unprotected operations on a routed alias.
- Automated tests cover access checks, rollback, both stop-versus-commit orderings, retries, stale requests and missing outcome evidence. A browser check follows the modal through both confirmed outcomes in each maintained template pack.

### Phase G — Replace authoritative cache storage

- Use portable Django database operations for authoritative ownership and lifecycle. Review the transaction and lock boundary with application writes. Prove that a cooperating writer which loses its claim cannot commit unsafely, including the handover window, before deciding whether the reservation tables can absorb WriteGuard. Remove the separate guard if a reservation-backed implementation can provide the same guarantees. Keep it while that proof is outstanding. Explicitly state supported alias and isolation arrangements and behaviour for unsupported configurations.
- Prove that any commit marker and the application writes commit together on the actual write alias. Before treating a missing marker as rollback, prove the old attempt can no longer commit. Verify aliases used by the guarded operation, including routed dependent writes, and reject unsupported combinations. Retain uncertainty wherever the proof is unavailable.
- Set timeout and retention values against the Phase F contract. Keep enough execution identity to dispose of late deliveries independently of result visibility. Establish the redelivery bound before setting retention and key reuse, and define safe handling where that bound is absent. Verify cleanup, interrupted attempts, safe replacement, mixed resource batches and overlapping descendants. Evaluate backend call time, batched queries, parameter limits and contention.
- Show how the finished design substantially reduces coordination complexity by recording which mechanisms were removed and where task ownership, lifecycle decisions and cleanup now live. Assess the complete flow and remaining obligations, including any retry work that spans the database and cache.

#### Database verification scope

The design supports any backend that provides `select_for_update`, NOWAIT row locks and explicit Read Committed isolation on the configured writer alias. `task_coordinator.E001` and `E002` reject invalid configurations. `W001` warns when a supported backend awaits behavioural verification. PostgreSQL is the only automated verification backend so far.

Use PostgreSQL for Phase G database verification and the automated Phase H release acceptance. Phase H also requires a documented, manual pre-release run of the existing race and recovery tests against containerized SQL Server with mssql-django. Record the commands, database and driver versions, isolation and observed acquisition, recovery and fencing behavior. A successful run moves SQL Server to verified and removes its warning. DDMS's separate q2 jobs supply no coordinator coverage. MySQL/MariaDB and Oracle remain supported and unverified. [G1 design draft](phase_G/phase_G_g1_design_draft.md)

Run performance comparisons between revisions back to back in one session with the same command and benchmark settings. Repeat measurements of the same revision on the same machine varied by about 10–13% across sessions in the G4/G5 comparison. The cause is unknown. [Paired benchmark evidence](phase_G/phase_G_g5_3_3_results.md#paired-g4-and-g5-benchmark)

On SQL Server, repeat the G5.4 pre-commit q2 hard-kill case and the two-connection attempt-gate check. Acquire the gate inside the savepoint, release the savepoint while the outer transaction remains open, and verify that NOWAIT on the second connection is refused. Verify that outer rollback and database session termination each free the gate. [G5.4 acceptance](phase_G/phase_G_notes.md#g543-verify-failure-ordering-and-hand-off-backend-checks)

Run the opt-in q2 pre-commit test with the Phase H SQL Server Django settings and an isolated ORM broker queue. Verify automatic rollback settlement, Failed history and zero retained resources. Inspect the stored `settled_at`, `barred_at` and `lease_expires_at` at database precision. If their comparison fails, recovery retains the locks. Record that as a failed acceptance check before marking the backend verified. [Opt-in command](phase_G/phase_G_g5_4_2_results.md#permanent-regression-coverage)

#### Interim stable documentation through Phase G

Update a stable page during F or G when its current text would actively
mislead someone using the branch. Add deferred corrections and affected pages
to this register as they are identified. H4 verifies each entry against the
release design.

| Deferred item | H4 disposition |
| --- | --- |
| F4 delegation in `reference/async.md` | Recheck task ownership, per-action grants, legacy tasks and host route responsibilities. |
| F5 Request stop in `reference/async.md` | Recheck the supported write boundary, permissions and reported outcomes against the released modal and endpoint. |
| Cache design in `reference/async.md` | Describe the verified database-backed lifecycle and the cache's role in progress display. |
| Async settings in `reference/config_options.md` | Replace obsolete cache-lock and TTL descriptions with current database coordination, retained timing compatibility and progress settings. |
| Setup and settings in `guides/bulk_edit_async.md` | Update the prerequisites, sample cache configuration and TTL examples for database-backed coordination and optional display caching. |
| Cache client timeout | Recommend a finite socket timeout for the cache client. Post-commit cache cleanup releases database row locks first, but a stalled client still delays the calling worker, monitor or recovery thread. |
| F3 cache-capacity guidance in `reference/async.md` | Remove capacity sizing and eviction advice for retired coordination keys, including `MAX_ENTRIES` and `CULL_FREQUENCY` tuning and Redis memory guidance for old records. Retain accurate progress-cache guidance. |
| Managed submission under ordinary-write contention | Document that when an ordinary writer holds a protected resource first, the managed submission is refused immediately under NOWAIT. |
| Receipt recovery procedure | Rewrite it against verified delivery identity retention and q2 recovery evidence. |
| Hard-killed jobs without covered rollback evidence | Explain that jobs without `supports_rollback_evidence=True` retain their existing attempt-end evidence requirements. Recovery may retain records and protection until an operator verifies the exact execution, attempt, writer exit or fencing, and resource ownership. Document the audited override and the remaining uncertainty about external effects. |
| G3.4 submissions stuck at `in_flight` | Document how to identify the exact execution and original broker route, account for the publisher process and transaction, inspect ready and locked ORM receipts or Redis delivery evidence, and preserve the full execution while settlement is unproved. Queue absence alone cannot settle submission. Escalate indeterminate cases with the evidence and retain the key reservation. |
| G3.4 retirement investigation | Use scheduled recovery diagnostics to identify the namespace, task key, and execution. Compare the retained submission disposition, current and earlier attempts and fences, reservation generation, resource rows and closure obligations. For ORM, inspect ready and locked receipts on the recorded alias and queue. A missing progress or q2 result cache entry supplies no proof of retirement eligibility. Keep full records when historical or interrupted submissions lack durable settlement proof. |
| G3 broker retry and retention | Document ORM-only automatic retry and the verified receipt and retention rules for each broker. Explain Redis dequeue and the difference between loss before first claim and worker loss after admission. List brokers with unverified delivery behavior and their indefinite identity retention. Explain the retirement evidence and permanent marker. State that task keys are single-use within a coordinator namespace, including after retirement. Advise standalone callers using meaningful keys to include a date when a job runs once per date, or a unique suffix when it can run more than once, for example `daily-import-2026-12-07` or `daily-import-2026-12-07-<unique-id>`. |
| G3 timing, scheduling and operator recovery | Document `TASK_COORDINATOR_TIMING` and its defaults, derived lease renewal and local cutoff, database capability warning `task_coordinator.W002`, and effective q2 timeout validation. Explain each expiry, the recovery schedule, unresolved-execution warnings, the command for listing held resources, and result visibility versus execution retention. Include the additive execution `closed_at` migration and explain why historical closure timestamps remain unknown. |
| G3 completion recovery | Explain that `cleanup_dashboard_data` and cleanup lifecycle hooks must be idempotent and should return promptly. Required cleanup runs while the execution row is locked and can repeat after failure. A completion callback exception is logged only. The durable claim consumes its single attempt, and callback failure does not prevent cleanup from settling. A pass that releases resources and then defers completion reports the release under `cleaned` and the pending completion under `uncertain`. The q2 schedule warning requires a database check on the q2 schedule alias, for example `check --database default`. Each recovery entry point covers its manager's namespace. Deployments with additional namespaces need a recovery entry point that selects each namespace. Duplicate rows for the sample's default entry point still use the same manager. |
| G3 settings migration | Document the `CONFLICT_TTL` queue-wait alias and deprecation warning, the removal warnings for `CLEANUP_GRACE_PERIOD` and `MAX_TASK_DURATION`, their replacement policies, and preservation of `PROGRESS_TTL` and `TERMINAL_RESULT_TTL`. Include the legacy drain and configuration changes in the upgrade guide and release notes. |
| PowerCRUD unresolved outcome message | Review the message shown when admission has closed and the task outcome is unknown. Use wording that directs the user to administrator assistance instead of reporting that status is unavailable. |
| Late rollback without attempt-end evidence | Explain that a fenced rollback after unresolved closure still requires matching attempt-end evidence for ordinary release. While that evidence is missing, release requires the existing audited operator override with an actor, reason, and exact attempt and ownership checks. |
| Database-backed handover configuration | Verify the coordinator and writer database aliases, write exclusion, attempt fencing and operator recovery against the Phase G design and Phase H evidence. |
| Books custom persistence and background bulk updates | Correct the Books sample and `reference/sample_app.md`, audit dependent tests, benchmarks and docs, and include the verified 0.9.18 compatibility change in the Phase H upgrade guide. [Scope and evidence](#books-custom-backend-and-background-bulk-updates) |
| Database coordination backend support and startup checks | Update coordinator installation and configuration, PowerCRUD configuration and its async guide, and the upgrade guide. List verified PostgreSQL and supported but unverified MySQL/MariaDB, Oracle and SQL Server, updating SQL Server if its manual H run passes. Explain that SQLite lacks the necessary row locks and that PowerCRUD runs synchronously with `POWERCRUD_SETTINGS['ASYNC_ENABLED'] = False` and the coordinator alias unset. Document the exact Read Committed setting for each backend and how to resolve each startup message, including how to silence warning `task_coordinator.W001`. |
| G4 statement size and contention timing | The manual SQL Server acceptance criterion is a successful run at the default cap of 1,000 selected records, including a high-link-density delete. PowerCRUD's supported size remains 1,000 selected records. Larger selections are untested. Run 2,500 selected rows as exploratory characterization. One or more [remaining unchunked statements](phase_G/phase_G_g4_results.md#launch-preflight-follow-up-and-remaining-selection-sized-sql) are expected to exceed 2,100 binds even with the launch preflight's 500-bind budget. Record the first failure, the actual initial-resource count and the largest observed statement. The unchanged Django collector through-table delete binds selected record IDs plus through-row IDs. Exceeding 2,100 binds at the default cap is a predicted, unverified risk that the high-link-density case will test. Observe lock waits and overlapping active jobs. G4 tests covered NOWAIT refusal and clean ResourceContention under contention. Contention timings were unmeasured. |
| Protected delete cascade declarations | Document in both packages' configuration and async guidance and the upgrade guide that every cascade on a protected delete path must be declared, including cascades to unprotected audit or history tables. |
| PowerCRUD configuration and examples | Review the complete example, configuration reference, async reference, Async Manager guide and related sample paths against the installed release artifacts. |

### Phase H — Validate, rehearse and release

#### Books custom backend and background bulk updates

- At `cbcdec1a`, the reviewer confirmed that database-backed launch and worker admission reject a configured custom persistence backend and that launch marks custom persistence as lacking rollback evidence. Keep the refusal. A future supported contract would need separate approval and proof of write locking, commit evidence in the write transaction, and safe Stop and Retry. This follow-up is outside G5.2.
- Source inspection of tag `0.9.18` confirmed that both Books views configured `sample.backends.BookBulkUpdateBackend`. The async view passed its path and config to `bulk_update_task`, which resolved it and called `persist_bulk_update` in async mode. The tagged PowerCRUD source has no guarded-callable check. No tagged build was run. Document in the upgrade guide that coordinated background bulk updates now require built-in saving and custom persistence can be used in a synchronous view.
- Correct `BookCRUDView`, `PowerFieldBookCRUDView` and `reference/sample_app.md`. Keep the custom backend demo on a Book view with background editing off. Use built-in saving on the Books views that demonstrate background edits. Audit tests, benchmarks and docs for assumptions that either Books view runs its custom backend asynchronously.
- **Manual 1,000-Book acceptance.** Use a view with built-in saving for the mixed author-and-genres edit. G4 used `/sample/bigbook/` with the custom backend disabled in test setup. Record the view and persistence configuration alongside the result. [G4 benchmark](../../../src/tests/bench_g4_bulk.py#L103)

- In the manual SQL Server run with mssql-django, hold a released execution's row lock on one connection and dispatch completion through q2 on another. Capture the actual pyodbc diagnostic and verify that its native `(1222)` code produces a deferral without consuming pending obligations. Release the lock and verify that recovery settles the obligations. Record the SQL Server, ODBC driver and mssql-django versions and the diagnostic before clearing the backend warning.
- On SQL Server with mssql-django, run recovery retirement discovery and a real ORM receipt scan. Verify the JSON route predicate, expiry comparison and lock behavior, a matching receipt blocking retirement, and compaction after receipt settlement. Inject discovery failure and record the returned summary. Record versions, aliases, SQL and observed outcomes.
- Run the portable suite and use a documented PostgreSQL race command as release evidence. On PostgreSQL, exercise large overlapping bulk writes, rollback and timeouts. Reverify guarded outcomes and handover, delayed q2 delivery, and authorised progress and stop in the installed products. Record verified PostgreSQL configurations and benchmark against the pre-extraction implementation. Keep installed-artifact and real-worker evidence distinct from tests with injected faults.
- Use a draft downstream upgrade guide for the H3 maintenance-window rehearsal. Block new coordinated submissions, pause only schedules that launch coordinated jobs, drain queued, running and retryable work including unacknowledged and suppressed deliveries, reconcile and verify the drain. Include database-backed identities issued before G3.1 that lack `database_timing`. Their leases still use the retained `CONFLICT_TTL`, one hour by default, so use the retained lease when checking that old attempts have settled. Stop old web and worker processes before starting their replacements. Rehearse the migrations, retained records and obsolete cache data handling, and the restart and re-enable sequence.
- Before removing a legacy reader, inventory every producer, namespace, broker route, worker and monitor. Check broker queues and locked or unacknowledged receipts, including copies already in worker or monitor queues. Wait for active and retryable attempts to settle and reconcile interrupted cleanup, including cleanup pending after resource release. Keep unexplained receipts and inconsistent closure evidence for investigation. For stranded protection, record the old writer's exit or durable fence and verify the exact attempt and ownership generation before release. On Redis, an empty queue also requires accounting for dequeued work and workers lost after admission. Capture the drain evidence before stopping the old processes and rehearsing removal.
- Rehearse rollback both before and after new tasks are accepted. Record whether migrations are additive, how to drain and reconcile the new store before restarting old processes, and how to preserve task outcomes and avoid duplicate delivery within q2's guarantees. Record any guide corrections and review the concurrency, compatibility, migration and simplification evidence before publication.
- Rehearse rollback after the first retirement window with an actual `state="retired"`, `identity={}` row. Exercise the previous version's identity, status, recovery and delivery readers and verify the key reservation. Record which combinations remain safe and the required rollback procedure if the old readers cannot interpret the marker.

#### H4 — Update stable documentation before publication

Start from the completed G design and reconcile claims with H1–H3 evidence.

1. **Coordinator documentation.** Add a dedicated `docs/mkdocs/task-coordinator/`
    section to the existing documentation site as the canonical guide. Keep the
    package README as a standalone quick start and link it to the matching
    release documentation. Explain the coordinator's responsibilities and
    django-q2's role in delivery, installation, migrations, settings, launch
    and observation APIs, and the runnable standalone example. Cover the
    lifecycle and reported statuses, guarded transactions and WriteGuard
    configuration, host access and delegation responsibilities for progress
    routes, stop and cancellation, operator override, receipt recovery, and
    retry and safe replay. State intended database portability and identify
    the backends verified in H. Document remaining limitations, including
    the q2 coupling.
2. **PowerCRUD documentation.** Review and update the root README,
    `guides/async_manager.md`, `guides/bulk_edit_async.md`,
    `guides/async_dashboard.md`, `reference/complete_example.md`,
    `reference/config_options.md`, `reference/async.md`,
    `reference/mgmt_commands.md`, `reference/deprecations.md` and
    `reference/testing.md`. Follow references into related pages and examples.
    Explain `AsyncManager` as PowerCRUD's integration and compatibility layer,
    document modal access and stop, and reconcile removed, renamed and new
    settings. Add a coordinator configuration section in the configuration
    reference that identifies which settings PowerCRUD owns and which belong
    to the coordinator. Link to the canonical coordinator settings reference
    for installation, migrations and shared settings. Keep the complete
    example runnable for the setup it presents and link it to the relevant
    async setup where appropriate. Document cache use for progress display.
    Use *task*, *execution*, *attempt*, *resources* and *coordinator*
    consistently across both documentation sets.
3. **Upgrade guide and release notes.** Finalise the guide used in H3 with
    rehearsal corrections. Cover queues, schedules, migrations, old processes,
    rollback, access to legacy tasks without a retained owner and the
    many-to-many routing change. Prepare coordinator 0.x release notes and
    PowerCRUD release notes that identify breaking changes.
4. **Acceptance and approval.** The implementer inventories every stable page
    that mentions async, coordination, WriteGuard, cache or q2 and records its
    review and disposition. Check settings tables against the release code.
    Run each example or link it to a covering test, and record the site build
    and link-check results. Link verified behaviour to its evidence and label
    intended behaviour where verification is pending. Use release notes for
    historical descriptions of the cache-backed coordination store. Demonstrate
    from a clean install that a Django user can install the coordinator, run
    the standalone example and understand its guarantees and limitations
    using the stable guide. Link the H3 rehearsal record, including any
    rerun needed for substantive guide corrections. The user reviews the
    coordinator introduction and the rehearsed upgrade guide before H5.

#### H5 — Publish the verified releases

Publish the coordinator after the design, upgrade evidence and H4 documentation
are reviewed. Release PowerCRUD against that verified coordinator artifact.

## Deferred execution options

The direct q2 adapter remains the execution path. Additional adapters, including Django Tasks, remain outside Phases E–H.

## Reference documents

- [Async architecture and reference](../../mkdocs/reference/async.md)
- [Async Manager guide](../../mkdocs/guides/async_manager.md)
- [Async dashboard guide](../../mkdocs/guides/async_dashboard.md)
- [Django Tasks documentation](https://docs.djangoproject.com/en/6.0/topics/tasks/)
- [django-q2 result persistence](https://github.com/django-q2/django-q2/blob/master/django_q/monitor.py)
