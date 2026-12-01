# Phase D discussion and starting evidence

## Starting point

- The checkout was clean on `async_hardening/phase_D` at `90941da4`, matching the local tracking ref `origin/async_hardening/phase_D` before these drafts were created.
- The [Phase D roadmap](../0_async_hardening-plan.md#phase-d-verify-separation-and-document-the-contract) has six items. This draft combines consumer verification, both template packs, and the dashboard checkpoint because the same sample flow supplies their evidence. Keep the dependency checks separate so the sample is free to run with async enabled. Close out the guides and shared evidence once the behavior and dashboard path are settled.
- [C7](../phase_C/phase_C_notes.md#c7-consumer-alignment-and-handoff-evidence--2026-11-30) verified sample D1–D6. The Books tests commit the actual request, then deliver the signed q2 ORM job through q2's worker and monitor inside the test process. They check pending and terminal polling, database changes, and saved history for the same job. Other C7 checks cover conflict and release, validation rollback, parent context and related Genre progress, and cleanup reporting. The final recorded server run passed 1,120 PowerCRUD, 218 coordinator, 32 Bootstrap, and 4 minimal-settings tests. PowerCRUD also reported 24 skipped and 112 deselected.
- The [C6 review corrections](../phase_C/phase_C_notes.md#c6-review-corrections--2026-11-30) record focused lifecycle checks and Redis and PostgreSQL `DatabaseCache` evidence for both force-cleanup/result orderings through public entry points. Recovery tests cover interrupted cleanup, expired or older task identities, and failures isolated to one task. Use that evidence when reviewing cleanup claims and keep its backend and scenario limits attached.
- [The hardening register and sample matrix](../0_async_hardening-notes.md#key-async-hardening-issues) remain the shared record. Here, Phase D1–D3 refer to the proposed work groups. Sample D1–D8 refer to the matrix. The standalone example (sample D8), packaging, and installed-package acceptance belong to Phases E and F.

## Plan Phases

### Phase D1 — Verify both sides independently

**Coordinator side.** The implementation agent runs the automated tests in Compose. The existing [coordinator settings](../../../../src/coordinator_tests/settings.py) install the coordinator subapp, `django_q`, and a small test app with its own URLs, models, and workers. The settings omit the PowerCRUD consumer app, sample, and `POWERCRUD_SETTINGS`. The test code acts as the Django caller and invokes the coordinator directly. The [existing delivery tests](../../../../src/coordinator_tests/test_launch_delivery.py) already put a signed job on a real q2 database queue and arrange for q2 to process it in a child process. The test controls delivery timing. Start there and with the lifecycle tests. Confirm that the assertions cover a queued job, an observable progress update, the outcome and tracking record for that job, and release of its reservation without losing the recorded result. Add a focused integration check wherever those observations are missing. Record which tests supplied each observation and review the imports and call path for dependencies on CRUD components. This proves the boundary inside the source checkout. Installed-package proof comes later.

**Synchronous side.** [The minimal settings](../../../../src/tests/settings_minimal.py) omit `django_q` from `INSTALLED_APPS` and omit `POWERCRUD_SETTINGS` and async cache configuration. The four existing tests cover importing the mixin, default pack selection, synchronous form handling, and synchronous bulk-delete handling. The standard test dependencies include django-q2, so the current run proves dormant behavior with this configuration. Use a separately provisioned Python environment with the ordinary synchronous dependencies, verify that the `django-q2` distribution and `django_q` module are absent, and exercise an actual synchronous screen and change through an ordinary entry point. In that same environment, check that attempting an explicit async launch with async enabled produces the targeted dependency error before reservation or queue work. Keep the current test environment available for the full suites. The source checkout still contains the internal coordinator. Proof with the extracted package absent belongs to Phase F.

**Configuration.** Inventory isolated tests for imports before Django settings are configured, missing and malformed `POWERCRUD_SETTINGS`, disabled launches, absent or partial q2 setup, and invalid cache or queue configuration. C1 already covers several targeted errors and pre-reservation failures. Check what remains for the PowerCRUD fallback and for polling, completion, and cleanup after `ASYNC_ENABLED` is turned off. Capture any gap as a focused regression in the owning suite. Sample D7 belongs here.

#### D1 implementation and verification

- D1.1 (`46cea8d7`). The [delivery test](../../../../src/coordinator_tests/test_launch_delivery.py) follows a single task key through the real ORM queue, progress polling while a spawned q2 worker waits, terminal polling and persisted history, cleanup and reuse of the same reservation. The parent and worker share the SQLite test database and file cache. The test controls receipt delivery and invokes the q2 monitor in the parent. Both processes check for consumer imports. The core still checks `POWERCRUD_SETTINGS` and direct adapter submission still defaults to the public completion hook. Managed coordinator launches supply the internal hook and the test runs without the PowerCRUD settings block. Carry both source couplings forward to extraction. Normal cluster dispatch and installation as a separate package have their own acceptance checks.
- D1.2 (`5ee0b7af`). The [minimal suite](../../../../src/tests/test_minimal_settings_no_async.py) renders a regular edit form and confirms its POST persists the changed field. In a temporary virtual environment the tests confirmed that both the `django_q` module and the `django-q2` distribution were absent. With async explicitly enabled and a valid file cache, launch raised the targeted error before submission and left no identity, progress, active entry, or reservation. The regular image runs the routed save and skips the case requiring the isolated interpreter.
- D1.3 (`228ee1bc`). The adapter regressions assert a typed error with Django unconfigured or a required q2 signal missing. The signal test verifies that no submission or retained identity follows. The sample regression queues an update while enabled, disables launches, observes pending state, and delivers the accepted message through q2's worker and monitor inside the test process. Both book changes persist and the same task key still reports the saved result and cleanup mark after both reservations are released. Existing tests cover disabled new launches, malformed settings, invalid queue and cache configurations, and command and schedule delegation.

Focused checks ran with `runtests` inside the Django Compose container.

| Selection | Result |
| --- | --- |
| Coordinator isolation, launch delivery, lifecycle, q2 adapter and configuration validation | 112 passed |
| PowerCRUD compatibility, async mixin, management commands, tasks and scheduler, and the Books lifecycle class | 129 passed, 4 warnings |
| Minimal settings in the regular Django container environment | 5 passed, 1 skipped |
| Minimal settings in the temporary virtual environment without django-q2 | 6 passed |

```sh
./runproj exec './runtests --pytest --suite coordinator src/coordinator_tests/test_suite_isolation.py src/coordinator_tests/test_launch_delivery.py src/coordinator_tests/test_lifecycle.py src/coordinator_tests/test_q2_adapter.py src/coordinator_tests/test_configuration_validation.py'
./runproj exec './runtests --pytest --suite powercrud src/sample/tests/test_async_samples.py::SampleBookBulkLifecycleTests src/tests/test_async_compatibility.py src/tests/test_async_mixin_extended.py src/tests/test_management_commands.py src/tests/test_powercrud_tasks_and_utils.py'
./runproj exec './runtests --pytest --suite powercrud src/tests/test_minimal_settings_no_async.py'
```

The isolated run used Python 3.15.2 and Django 6.1.2. The command installs the test dependencies from the existing lockfile into a virtual environment without system packages, then removes the environment on exit.

```sh
./runproj exec 'set -euo pipefail
d1_env=$(mktemp -d)
trap '\''rm -rf "$d1_env"'\'' EXIT
uv export --locked --extra tests-core --no-default-groups --no-emit-project --no-emit-package django-q2 --output-file "$d1_env/requirements.txt" >/dev/null
uv venv --python "$(command -v python)" "$d1_env/venv"
uv pip sync --python "$d1_env/venv/bin/python" "$d1_env/requirements.txt"
PATH="$d1_env/venv/bin:$PATH" POWERCRUD_TEST_REQUIRE_Q2_ABSENT=1 ./runtests --pytest --suite powercrud src/tests/test_minimal_settings_no_async.py'
```

The full D1 server verification, `./runproj exec './runtests --pytest --suite all'`, exited 0. PowerCRUD reported 1,121 passed, 24 skipped, 112 deselected, and 12 warnings. Minimal settings reported 5 passed and the expected 1 skip for the isolated interpreter case. Bootstrap reported 32 passed and the coordinator reported 220 passed. The isolated run above exercised the skipped case successfully.

D1 closes shared issues 1, 2, and 4. Issue 3 has runtime evidence for launch rejection and existing-job completion and cleanup. Track sample feedback and enablement guidance in D2–D3. Issue 13 still needs the extraction and installed integration checks.

### Phase D2 — Verify the sample in both packs and review the dashboard

The [D2 audit](phase_D_d2_audit.md) found that Bootstrap selects the async row-menu visibility check and omits both polling tests. The existing polling tests intercept responses and start with a saved record. Use targeted browser checks for repeatable interactions in both packs and the normal Compose `q2` service for the real Books workflow.

| Sample | Check to carry into Phase D |
|---|---|
| D1 and D5 | Follow a queued Books operation from acknowledgement to visible progress and a final result for the same task in the detail and history. Check the saved change. C7 covers both update and delete. A queued bulk update and the delayed delete may be used where each makes a distinct observation easier. |
| D2 | While a worker holds a reservation, check the locked action or conflict feedback for an overlapping edit and confirm that the row becomes editable after release. Plan a repeatable way to observe the lock before it clears. |
| D3 | Check the below-threshold validation message in the edit modal, then queue the two-book failure and confirm that the validation reason is visible in the final result and neither book changes. |
| D4 | Reuse C7's parent context, related Genre registration, and progress checks and the coordinator's lock tests. Explain the related work in the sample instructions. Add a visual observation only if the existing sample exposes it clearly. |
| D6 | Reuse the command, scheduler, and backend checks for cleanup, including the meaning of skipped, uncertain, and failed results. Document normal reconciliation and the explicit force operation with the verified behavior. |

**Walkthrough decision.** Propose that the implementation agent run and record a real-worker walkthrough under both packs when the sample environment can be controlled. It should capture the selected pack, worker and settings, job key, visible messages, saved outcome, and any step that could not be observed. Use repeatable browser checks for cases that need deterministic timing. Agree who runs the walkthrough and whether any real-worker flow should become a standing automated check. Keep any simulated polling evidence identified as such.

#### D2.2 job-title decision

- PowerCRUD will build a title at submission from the operation, the selected field labels, the selected count and the model's friendly singular or plural name. For example, “Bulk edit genres and pages on 1,000 books” or “Delete 1,000 books”. Individual record names are omitted, so the title works for large batches. Requested values can appear in the detail if useful.
- A new overridable hook on the PowerCRUD view will supply the title. `get_bulk_task_title()` is a proposed name. The default covers ordinary PowerCRUD bulk work and the app can provide its own wording. A caller launching directly through the coordinator can supply its own title.
- The coordinator will carry the supplied title as optional launch metadata through its existing `create` lifecycle event. The tracking manager will write it when the application-owned task model supports it. Models without a title field must continue to track jobs. The UUID remains the key used by execution, polling and history.
- The sample will add an optional `display_title` field through a schema migration. New records save the title at submission. Existing records need no backfill and can show a short fallback such as “Job #57”.

**User dashboard checkpoint.** Use the same title in the queue acknowledgement, the [PowerCRUD task list](../../../../src/sample/views.py#L1213) and the pack-specific progress detail. The screenshots reviewed during discussion show how hard it is to identify a job by UUID and how the live status panel can compete with a saved success. In the detailed plan, settle how users open the detail and how it presents the outcome, validation reason and diagnostics. With representative successful and failed jobs, give the user steps to find them and open the detail. Record their decision and any remaining follow-up before closing sample presentation acceptance.

#### D2 implementation and verification

PowerCRUD now supplies a job title through `get_bulk_task_title()`. Optional coordinator launch metadata carries the title through the existing create event. The sample schema stores new titles and older rows use their job number. The queue acknowledgement, linked task list and outcome-first detail use the same title in both packs.

Focused Compose verification passed 112 PowerCRUD server tests, 6 coordinator delivery tests, and 4 Playwright tests per pack. The browser suite uses controlled polling responses for the unknown and partial cases and a saved task fixture for the terminal detail case.

The live walkthrough used the dev stack's regular `q2` service and `config.settings`: four workers, a 250-second timeout, a 300-second retry, PostgreSQL ORM broker and Redis coordination cache. DaisyUI ran on port 8001 and Bootstrap on 8002. Browser requests submitted the real Books forms with the manager session. The browser opened the saved results from the task list in both packs.

| Pack | Successful update | Validation failure |
| --- | --- | --- |
| DaisyUI | Job 65, `d3141cf5-7c24-4713-ab03-1d0e426e1d47` | Job 66, `b5883526-15d3-4892-a828-f1d1a57a2117` |
| Bootstrap | Job 67, `e3c6642e-9299-446c-b70e-2952b92a1e8f` | Job 68, `fdcba5f5-60da-4c2e-8702-657561055ecf` |

In both packs the queue response named the pages update, the poll reported running progress, and the edit endpoint reported an overlapping bulk operation. The edit became available after release and all 12 books had 99 pages. The one-book validation response explained the refusal in the bulk modal response. The queued two-book failure carried the same reason into the saved detail, and neither book changed.

The jobs used for review were **Bulk edit Pages on 12 books** and **Bulk edit Bestseller on 2 books**, available from **Async** in both packs.

The user found the job titles helpful and requested three presentation changes. The list now has a column selector, with Requested by visible by default and Job number and Cleaned up available as optional columns. The detail places the outcome by the title, aligns labels beside values, and keeps diagnostic payloads collapsed. The sample validation message now explains the failed rule and known zero changes together. After these changes, 63 focused server tests and 3 browser tests per pack passed. The user approved the refinements on 1 December 2026 and asked to continue. The D2 review is complete.

#### D2.1 live browser walkthrough

Playwright clicked the account menu, Books selection controls, **Bulk Edit** and **Apply Changes** on both dev sites. Each successful job used 12 disposable books and the normal Compose worker with the PostgreSQL ORM broker, Redis coordination cache, four workers, 250-second timeout and 300-second retry. Browser polling was observed passively. A temporary connection from the container browser to the existing Vite service supplied the site's normal assets.

| Pack | Pages update | Bestseller failure |
| --- | --- | --- |
| DaisyUI | Job 69, `d0fd7541-bd96-4eb9-b314-58f0a2654ca9` | Job 70, `8c88f5cd-0363-4265-9f6c-bcd170fc9370` |
| Bootstrap | Job 72, `9719934a-6039-4c54-aec0-d868a998e517` | Job 73, `d941cba4-1f2b-48f2-a099-d997327ed120` |

Both packs displayed **Bulk Operation Queued**, the job title and real book-save progress. The success response wrote **Bulk Operation Completed** and **12 of 12 records processed** into the modal. In DaisyUI the text disappeared after about a third of a second when the modal closed. Bootstrap navigated back to the Books list as the job completed. Neither pack showed a persistent completion message afterward. Both saved results reopened by title, matched the polling task key, and all 12 selected books had 99 pages.

The one-book validation refusal was visible in the bulk form. The two-book job showed **Bulk Operation Failed** and the reason in the modal. The saved detail matched the failed job key and showed that no books changed. Both books retained their original values. The earlier live reservation and release evidence still applies.

**Success feedback recheck.** Commit `1c97c1be` keeps the success result in the modal and refreshes the list after dismissal. Five focused Playwright checks passed per pack, including synchronous bulk edit. The targeted success check passed again in both packs after the queued guidance was hidden on success.

The normal Compose worker ran two fresh 12-book updates through the actual browser controls. DaisyUI job 77 (`67780a53-7b44-4253-b4a5-c02a6b50ac10`) and Bootstrap job 78 (`f002c0f7-d8a9-4fc0-a3cd-47b84d6f319d`) both displayed queue acknowledgement, live progress, and **Update completed — 12 of 12 records processed**. The result was still visible after a 1.7-second observation and remained until the browser clicked **Close**. Closing triggered the list refresh, all 12 rows showed 99 pages, and each job reopened with the same result in **Async**. This closes D2.1 and overall Phase D items 2 and 5. The completed dashboard review satisfies item 6.

### Phase D3 — Verify the examples and close out the evidence

- **Examples.** The [manager guide](../../../mkdocs/guides/async_manager.md) and [async reference](../../../mkdocs/reference/async.md) reserve under `custom-task` before passing the same conflict IDs to launch, and the call omits the `project_id` required by the shown worker. Use one reservation through the launch API and pass the worker's arguments consistently. Check that the verified example can be followed with the stated setup.
- **Guides.** Reconcile the [README](../../../../README.md), bulk async and dashboard guides, async and configuration reference, testing instructions, and [release notes](../../../../CHANGELOG.md) as needed. Explain synchronous defaults, launch enablement and thresholds, settings and shared cache, worker startup, and how to observe success and validation failure. Explain what missing status means, how existing work can still be observed and cleaned up with launches disabled, and how manual and scheduled cleanup report their results. Include repeatable sample setup and the commands for minimal, coordinator, server, and browser checks.
- **Verification.** Run focused checks with D1 and D2 in the owning suites. For closeout, the existing server entry point is `./runproj exec './runtests --pytest --suite all'`, which includes the separate minimal-settings and focused Bootstrap server selections. Confirm the scope of the browser selections for both packs through `runtests` in Compose. Account for browser asset preparation and any separate environment provisioning when agreeing how to run verification. Record commands, configurations, results, skips, and limits alongside the walkthrough evidence.
- **Register.** Start the issue-by-issue review with C1–C7 and the new D findings. Check issues 1–4 against dormant use and explicit configuration errors, issue 5 against examples and guides, issues 6–8 against outcome and delivery evidence, issues 9–11 against concurrency, ownership and reconciliation evidence, and issues 12–13 against manager identity and the integration boundary. Record the applicable evidence and any remaining condition against each number. Keep open issues that still need acceptance, including any that depend on later installed-package checks. Record the resulting extraction readiness and handoff in the overall planning records.

#### D3 example and issue review

The manager guide now uses the sample Book model and a single call to the public launch API. The reference points to the same example. The documented worker was copied into a temporary module on the shared Compose mount. The Django shell created a disposable book with 113 pages and used the normal q2 cluster with the PostgreSQL ORM broker and Redis coordination cache. The first launch (`eec6a906-8050-4320-a88c-f3db0dddcbf0`) rejected an overlapping launch. It then reported success with book ID 1193 and 113 pages and released its reservation. The next launch for the same book (`93c76857-8556-455e-bcd3-d703b068ea28`) returned the same result and released its reservation. The temporary module and fixture were removed.

| Issue | D3 disposition and evidence |
|---|---|
| 1 | Retain closure. D1 verified a routed synchronous save with django-q2 absent and an explicit launch error before task state was created. |
| 2 | Retain closure. C1 and D1 covered deferred configuration access and targeted setup errors. |
| 3 | Close with the D3 routed disabled-launch regression and consistent enablement guidance. D1 also verified polling, completion and lock release after launch disablement. |
| 4 | Retain closure. D1 exercised the misconfiguration permutations and ran the minimal selection in the isolated no-q2 interpreter. |
| 5 | Close. D3 ran the corrected custom job with the normal worker, verified conflict handling and reservation reuse, and aligned the stable docs and release notes. |
| 6 | Close. C3 covered retained terminal and unknown status. D1 followed the same job key through progress and completion, and D2 observed saved results in both packs. |
| 7 | Close. C3 separated execution from business outcomes. C7 verified a failed bulk update with no changes and retained validation details. D2 observed that failure in both packs. |
| 8 | Close. C4 covered synchronous and fast-worker ordering, rejected and uncertain submissions, and transaction boundaries. C7 verified commit before sample job delivery. |
| 9 | Close. C5 synchronized competing membership changes on Redis and DatabaseCache and verified that unrelated active entries survive. |
| 10 | Close. C5 verified competing acquisition, renewal, partial claim rollback, replacement ownership and lease loss. Keep the recorded backend and injected-failure limits. |
| 11 | Close. C6 verified conservative reconciliation, interrupted cleanup, both force/result orderings and replacement ownership through the public paths on Redis and PostgreSQL DatabaseCache. C7 verified sample reporting. |
| 12 | Close. C2 covered reconstruction and explicit configuration errors, C5 exercised the live manager across descendant registration and ownership, and C7 verified sample parent context. Installed compatibility remains part of issue 13. |
| 13 | Open. D1 proves source-checkout separation. Phase E must carry forward the coordinator's PowerCRUD settings lookup and the adapter's default public completion hook. Extraction and installed consumer compatibility still require E/F verification. |

Phase C findings above refer to the [C1–C7 implementation and verification records](../phase_C/phase_C_notes.md#plan-phases). See also the [D1 evidence](#d1-implementation-and-verification) and [D2 live walkthrough](#d21-live-browser-walkthrough).

#### D3 Compose closeout

Verification used the dev Compose environment with Python 3.15.2 and Django 6.1.2. Run server and browser checks sequentially because both use the same PostgreSQL test database. The first overlapping attempt collided during database setup and teardown and is superseded by the serial runs. The focused checks passed.

```sh
./runproj exec './runtests --pytest --suite coordinator src/coordinator_tests/test_launch_delivery.py src/coordinator_tests/test_configuration_validation.py'
./runproj exec './runtests --pytest --suite powercrud src/sample/tests/test_async_samples.py::SampleBookBulkLifecycleTests src/tests/test_async_mixin_extended.py'
./runproj exec './runtests --pytest --suite all'
./runproj exec './runtests --playwright'
```

The focused coordinator selection passed 17 tests. The focused consumer selection passed 14 tests, including the Books-route check that disabled queueing shows an actionable error and creates neither a queued job nor a tracked record, with both books unchanged.

| Full server selection | Result |
|---|---|
| PowerCRUD | 1,123 passed, 24 skipped, 114 deselected, 12 warnings |
| Minimal settings | 5 passed, 1 skipped |
| Focused Bootstrap server | 32 passed |
| Coordinator | 220 passed |

The regular image's minimal-settings skip is the no-q2 interpreter check. D1 ran that test successfully in its isolated environment. The full server command exited zero and generated the combined coverage report.

The first serial browser run passed 106 DaisyUI tests and skipped 7, with one failure before Bootstrap ran. The favourites reset test timed out because its Reset filters link was hidden after opening the panel. The test now waits for the HTMX request, swap and settle lifecycle before reopening the panel and checks the link is visible before clicking. The exact callback that hid the link was not established. The focused rerun passed.

```sh
./runproj exec './runtests --playwright src/tests/playwright/test_filter_favourites.py::test_filter_reset_marks_selected_favourite_dirty'
```

The final browser command exited zero. DaisyUI reported 107 passed, 7 skipped and 1,153 deselected. The focused Bootstrap selection passed all 25 cases. The asset build emitted a direct-eval warning. The automated browser selections exercised presentation and polling. The D2 live walkthrough supplies the normal-worker Books success and validation evidence in both packs.

The D3 deliverables close overall Phase D items 3 and 4. Issues 1–12 have supporting evidence in the register. Issue 13 remains open for the extraction and installed-consumer checks in E/F.
