# Phase E — Extract and verify the coordinator package

## Status

- ✅ Discussion draft prepared against the [approved roadmap](../master.md), [Phase E acceptance](../review_post_D/review_decisions.md#phase-e-acceptance) and [pre-extraction baseline](../review_post_D/review_2_baseline_results.md).
- ✅ E1 pre-move checks and decisions recorded in the [Phase E notes](phase_E_notes.md#phase-e1--confirm-identity-and-compatibility).
- ✅ E2 extraction and source verification complete. [Verification evidence](phase_E_notes.md#source-verification)
- ✅ E3 installed-artifact acceptance complete. [Build and install evidence](phase_E_notes.md#artifact-build-and-install-evidence) · [Runtime results](phase_E_notes.md#runtime-results)
- ✅ E4 baseline replay, installed compatibility and standalone example complete. Issue 13 is closed. [Closeout evidence](phase_E_notes.md#phase-e4--repeat-the-baseline-and-close-issue-13)

## Next

- 🔳 Plan Phase F lifecycle formalisation. [Overall checklist](../0_async_hardening-plan.md#phase-f--formalise-and-enforce-the-lifecycle)

## Proposed work chunks

| Chunk | [Overall checklist](../0_async_hardening-plan.md#phase-e--extract-and-verify-the-coordinator-package) | Independent review and completion evidence |
| --- | --- | --- |
| 1. Confirm package identity and compatibility | E1 | Review before any code moves. Close with collision results, agreed metadata and app labels, and a keep, shim or transition decision for each persisted identifier. |
| 2. Extract the code, tests and PowerCRUD adapters | E2 | Review the ownership and compatibility diffs as one working change. Close with the file and assertion mapping, separate suite results, and a record of intentional boundary changes. |
| 3. Build and verify the standalone install | Standalone portion of E3 and runnable example from E4 | Review artifact contents and the standalone evidence independently of PowerCRUD. Close with clean wheel and sdist install results and a recorded q2 worker run of the example. |
| 4. Verify both PowerCRUD install modes | Consumer portion of E3 and legacy compatibility from E4 | Review the async and synchronous installations independently once artifacts exist. Close with installed import paths, a completed PowerCRUD async operation with polling, legacy assertions and a persisted synchronous edit with both optional distributions absent. |
| 5. Repeat the backend baseline and close out | Remaining E4 | Review the six baseline results independently of the install walkthroughs. Close Phase E with the full evidence linked from issue 13. |

## ✅ Phase E1 — Confirm identity and compatibility

1. ✅ Check for import and distribution collisions in the available local environments. Record the Django app names, labels, migration identities and remaining installed-artifact checks.
2. ✅ Record the initial artifact and version policy, Python, Django and django-q2 dependency bounds, and the target verification matrix.
3. ✅ Record which queued paths, schedules, stored identifiers and cache keys need legacy shims or unchanged values, and which can transition at the agreed drained cutover.
4. ✅ Review the E1 record before moving code.

## ✅ Phase E2 — Move the coordinator and preserve behaviour

1. ✅ Move reusable coordination, the q2 adapter, guarded-write protection and their reusable tests into `packages/django-task-coordinator/` with independent package metadata. Expose `from task_coordinator import TaskCoordinator`.
2. ✅ Keep the optional dependency and compatibility layer in PowerCRUD. Preserve `AsyncManager`, public imports, settings, hooks, URL names and HTMX polling, plus CRUD and dashboard ownership.
3. ✅ Pass both existing suites separately with the moved assertions accounted for. Verify that cache-era behaviour, guarded rollback and cooperating-writer handover survive the move.

## ✅ Phase E3 — Verify the installed products

1. ✅ Build and inspect wheel and sdist artifacts. Install from each in clean environments independent of the checkout and record package metadata and installed module paths.
2. ✅ Run a standalone q2 job with PowerCRUD absent. Observe launch, progress, completion, cleanup and reservation reuse through a real worker.
3. ✅ Run a PowerCRUD async bulk operation using the installed coordinator. Verify persisted changes, progress and the terminal result through the legacy integration.
4. ✅ Install base PowerCRUD with neither the coordinator nor django-q2 present and verify an ordinary synchronous edit saves successfully.

## ✅ Phase E4 — Repeat the baseline and close issue 13

1. ✅ Match the six Review 2 cases to their post-move selectors and repeat all six against the same backend arrangements with zero skips. Record any behaviour changes for explicit review.
2. ✅ Verify legacy entry points and retained identifiers against the E1 decisions. Deliver the runnable standalone example using the installed public API.
3. ✅ Record install, worker, baseline and compatibility evidence for issue 13 in the shared register once acceptance is met. Hand off remaining lifecycle, storage and publication work to Phases F–H.
