# Phase H3 documentation outline

The accepted [audit](phase_H_h3_audit.md) supplies the IDs below. Only the Overview is ready for prose review. The other entries define the writing scope after Michael approves the sample.

## Task Coordinator

Place the Task Coordinator tab between Advanced Guides and Reference. Start from a Django project that already understands jobs and queues. Introduce the coordinator as a standalone package and link back from PowerCRUD where the subject is shared.

| Page | Reader and questions in order | Audit coverage | Target |
| --- | --- | --- | --- |
| Overview | Django developer deciding whether to use it. What problem does it solve? What does a launch look like? Is q2 alone enough? Which databases work? What are the limits? Where do I start? | B01, B02, B08, B10, B11, P01–P06, P10 | 500–700 words |
| Quick start | Developer trying a real job. What do I install and add to Django settings? Which database and alias do I use? How do I migrate and run a separate worker? How do I launch, observe progress and check the result? How do I enable recurring recovery? | S01, S08, S10, B01, B02, B16, I01, I02, I06, P01–P03, P06 | 900–1,200 words |
| Running jobs | Application developer writing or extending jobs. How do I launch importable work? What belongs in the reservation list? How can ordinary writes cooperate? What status and result values can I compare? How do permissions, Stop limits, and managed deletes work? Which worker hooks are supported? | A03, A07, A10–A12, B02, B03, B07, B11, B12, B16–B18, P02–P05, P07–P10 | 1,300–1,700 words |
| When things go wrong | Developer or operator handling an interrupted job. What can I tell from progress, results and the queue? Which jobs can retry? Why might a reservation remain? How do I schedule and run recovery, list unresolved jobs and verify whether audited release is appropriate? | A10, A15, C02, C05, B03, B08–B14, B16, P06 | 1,200–1,600 words |
| Settings | Developer configuring an installation. Which options belong to Django, q2 and the coordinator? How do aliases, relationship declarations, timing, cache selection and namespaces work? What do the checks mean? | S01–S03, S05–S08, S10, C05, B01, B02, B08, B14, I02, P01, P10 | 900–1,200 words |

### Across the coordinator pages

- Use `Model._meta.label` and actual primary keys in every reservation example. Explain lowercasing, string conversion and the lack of label validation.
- In Running jobs list `pending`, `in_progress`, `success`, `failed` and `unknown`. Distinguish these status values from lifecycle labels and business outcomes. Keep the `STATUSES` class internal. Teach `get_current_task().manager` in worker examples.
- Put the killed-worker reservation warning in Overview, Quick start and recovery guidance. Explain when `safe_replay` permits an eligible ORM retry and why it cannot undo partial effects. Cover the lack of standalone Stop alongside the job states.
- Use the audit's Supported, Legacy and Internal classifications. Describe supported extension points where they answer a reader question. Keep internals in the maintainer inventory and mention legacy names briefly where readers need replacements.

## Existing PowerCRUD documentation

| Page | Change, remove or move | Audit coverage |
| --- | --- | --- |
| Root README and site home | Distinguish database reservations from live progress caching; state what the async extra enables and link to the PowerCRUD setup. | S01, S02, I01–I03 |
| Getting Started; Setup & Core CRUD basics | Preserve the synchronous installation path. Document last-page URL correction in the CRUD guide. | I01, B20 |
| Bulk Editing (Synchronous); synchronous persistence hooks | Explain guarded deletes and the cooperating bulk persistence flag, including what the hook must do; retain the form-field limit guidance. Link over for shared database requirements. | S07, S09, A14, B17–B19 |
| Bulk Editing (Async) | Give the PowerCRUD app, alias, migrations, worker and Stop requirements. Remove cache-lock settings, obsolete timeout advice and custom background persistence examples. Move the database and worker recovery explanations to coordinator pages. | S01–S09, A09, A13, T01–T04, C06, B01, B04–B08, B15, B17, B18, I01–I03 |
| Async Manager; Hooks | Document the PowerCRUD view, launch wrapper, registration and access hooks. Replace `AsyncManager.resolve_manager` in worker examples with `get_current_task().manager`; list the legacy method without removing it. Remove retired manual methods and cache-only assumptions. Move shared worker and recovery contracts. | A01–A09, A11–A16, B05, B06, B16, I03 |
| Async dashboard; sample app reference | Explain job titles, durable history, optional details, cleanup hook obligations and the Books split. Use the sample-only downgrade link for its history schema. | A10, A11, T05, B13, B15, I04 |
| Async architecture reference | Keep PowerCRUD request, polling and outcome behavior. Remove the cache-lock lifecycle and outdated retry or recovery claims. Move generic retention, broker and recovery mechanics to coordinator pages. | S02–S08, A03, A06–A10, T02–T04, C06, B02, B05–B14, B16 |
| Management commands; configuration reference | Explain `pcrud_install_recovery_schedule` and recovery warning `powercrud.W002`, and keep the PowerCRUD cleanup options. Remove old summary counters and retired timing settings. Link the coordinator command, shared settings and operator guidance. Preserve copied template override guidance and update its polling contract. | S01–S09, A15, T01–T04, C01–C05, B08, B10 |
| Complete example; customisation tips | Bring the sample configuration and template copies into line with the supported setup, route reversal, CSRF and shared polling hooks. No changes to existing page locations. | S01, S02, T01–T04, I01–I03 |
| Part 1 — Deprecations; async bulk persistence | Map retired settings and legacy methods to their replacements. Describe the built-in background save path and link to synchronous hooks. Keep version history for the upgrade note. | S03, S04, A02, A04–A06, A13, A16, B15 |
| Part 2 — Inline editing | Check that locked-row guidance describes what the editor does and shows when a protected row cannot be edited. | A14, B02 |
| Part 2 — Template pack Customising and Authoring and Publishing | Update examples of override markup, progress data attributes, and Stop and CSRF behavior in DaisyUI and Bootstrap. | T01–T04 |
| Part 2 — Testing, Concepts, and Dockerised Development | Verify the test environments, background jobs overview, and container or queue setup. Edit only stale material. | S01, S02, B01, I01–I03 |

## Upgrade note and internal disposition

The finalized [release draft](phase_H_powercrud_0_10_0_release_notes.md) carries the upgrade steps, with compatibility details in the [breaking notes](phase_H_powercrud_0_10_0_breaking_notes.md). The [H2.5 acceptance record](phase_H_notes.md#phase-h2--verify-installed-products-and-real-delivery) retains the verified downgrade procedure. IDs S01, S03, S04, S07, S08, A02, A04, A06, A13, A14, A16, T01–T03, C01, C03, B01, B02, B04, B06, B08, B12, B17–B19, I01–I05.

T06's generated names, B03's per-statement batching mechanics and the audit's Internal API group stay in maintainer evidence. Stable template hooks and the guarded delete requirements are covered above.

The recovery fixes in `46b7e677` supersede the H2 candidate for release. The focused recovery and favourites selection passed three tests. At H4 verify the shipped command, sample alias where exercised, warning hint and ID in the rebuilt artifacts. Stop for Michael's review after this outline and the Overview.

While updating Hooks, repair its existing link to the missing `#5-lifecycle-hooks` anchor in Async Manager. This anchor is the single warning from the Overview's strict site build.

## Coordinator pages review evidence

- Ran Quick start in a fresh Python 3.15.3 virtual environment using the local coordinator 0.1.0 wheel and the example extracted from its matching sdist. Django 6.1.4, q2 1.11.1, psycopg 3.3.11 and disposable PostgreSQL 16.15 at Read Committed. Both real worker jobs published progress, returned the expected item ID and reused the reservation. Logs are in `/tmp/powercrud-h3-quickstart.UaSnlG` in the Django container.
- Executed the exact Overview order-total snippet, Running jobs ordinary-write guard and recovery callable extracted from the Markdown with a disposable Order and Line model. The duplicate launch was refused, the guarded edit was blocked while the reservation was held, the real q2 worker saved 12.75 on both runs, and the guarded edit succeeded after release. The recovery callable returned its summary. The database check passed and the unresolved listing ran. The operator descriptions of unresolved work, audited release and retry also refer to the named regression contracts `test_unresolved_deadline_and_read_only_operator_listing`, `test_force_cleanup_keeps_ownership_until_explicit_override` and `test_database_retry_requires_real_monitor`.
- Normal Zensical build passed. All 17 internal links in the coordinator pages, including the recovery fragment, resolved. Strict mode still reports the existing Hooks anchor above.

### Usability revision verification

- Quick start source download selected the matching local candidate sdist with the documented package-specific `--no-binary` option plus `--find-links`. The indexed install is for publication. The revised settings, migrations and `check --database default` ran against disposable PostgreSQL. The recovery example ran and the q2 schedule snippet created a five-minute recurring row.
- Executed the changed Markdown Python snippets in the clean installed coordinator environment against a disposable Orders app. The dotted-path launch supplied worker kwargs, a custom key and two models. The changed Overview logged the refusal for the overlapping launch. The observation showed pending then success, the total was saved, and the history manager wrote one record. The business result example returned partial, the foreign-key guard allowed a cooperating change, and the delete hook refused a paid order before the guarded cascade removed the open order and its line. The settings timing and relationship examples were used in that run. The examples exposed an omitted Django secret key and default history mappings for missing fields; both snippets were corrected before the passing run.
- The submission-uncertain example uses the contract covered by `test_uncertain_submission_can_claim_and_late_rejection_cannot_release`. Result publication after confirmed commit is also checked by the shipped standalone example. Recovery listing and the force examples reflect `test_unresolved_deadline_and_read_only_operator_listing` and `test_force_cleanup_keeps_ownership_until_explicit_override`. Sample listing and summary output on the page are abbreviated illustrations.
- Normal site build passed and all 18 coordinator links, including fragments, resolved. Strict mode still reports the single pre-existing Hooks anchor.

## H3.2 Part 1 review record — background jobs

| Destination | Audit IDs covered in this part |
| --- | --- |
| Bulk Editing (Async) | S01, S02, S07–S09, A09, A12, A13, B02, B04, B05, B07, B17, B18, I01–I03 |
| Async Manager and Hooks | A01, A03–A08, A12, A14, B06, B16, I03 |
| Async Dashboard | A10, A11, B13 |
| Async reference | S02, T02–T04, C06, B05, B06, B07, B16; links to coordinator coverage for shared recovery and timing |
| Configuration and management command references | S01, S02, S05–S09, C01, C03, C04; links to coordinator C02 and C05 |
| Deprecations and async bulk persistence guide | S03, S04, A02, A05, A06, A13, A16, B15; historical details stay queued for the H3.3 upgrade note |

The H3.1 correction uses the real recovery summary reason and uncertain message. Part 2 pages in the checklist were scoped and left for the next review gate. The remaining template, sample and synchronous dispositions stay in Part 2. No stable upgrade page or release notes were added.

- PostgreSQL and a separate q2 ORM worker executed the exact descendant `save()` example through the Books bulk POST, with a temporary pause after the writes to verify a competing writer was refused. Success saved both books and the related genre name. An injected failure restored both books and the genre. Both jobs settled and released their reservations. Logs: `/tmp/h3-doc-descendants.8dAqcH` inside the Django container.
- Focused Compose selection passed 23 tests. `test_database_coordinator_runs_builtin_bulk_update` covers the built-in background view and routed writer. `test_recovery_schedule_check_and_installation` covers the packaged schedule command. `test_routed_progress_permissions_and_csrf` and `test_stop_post_cancels_only_for_an_authorised_request_with_csrf` cover progress and Stop permissions. The H2 candidate's `test_request_stop_reports_the_transaction_result` exercises the browser's rollback and commit outcomes. The routing, tracking config and history contract use `test_get_url_returns_path`, `test_public_tracking_types_and_mro_remain_compatible`, and `test_public_tracking_config_mapping_is_coerced`. The synchronous Books refusal is covered by `test_book_bulk_update_service_returns_demo_validation_error_payload` and the H2 installed route check.
- The final descendant probe also confirmed ownership of the Genre resource inside the current execution before allowing the worker to finish. The exact Async Manager job example returned the expected page count, 123, through a separate q2 worker. Its logs are in `/tmp/h3-doc-manager.MkQXGA` inside the Django container.
- Strict Zensical build passed with no issues, including the repaired Hooks anchor. Checked all 234 internal link occurrences and fragments on the ten changed pages, including 24 unchanged destination pages. Part 2 content remains for a separate review.

## H3.2 follow-up A — restored background-job guidance

| Audit IDs | Page and heading checked against the actual text |
| --- | --- |
| S05, A01, A11 | Configuration Options → Settings Configuration. PowerCRUD result limits and default manager shape. |
| A10, A11, T05, B13 | Async dashboard → Choose the history model, Job titles, Show history and progress, Observe lifecycle events, Clean up related dashboard data. |
| A08, B06, I03 | Async Architecture & Reference → Access to task progress, Grant access using model permissions. |
| A03, A06, T02–T04, C06, B07, B16 | Async Architecture & Reference → JSON response and Stop outcomes, Health checks, Progress and Stop. The specific template override contract also belongs in B. |
| A09, B05 | Bulk Editing (Async) → Submit a job; Hooks Reference → Async hooks and extension points. Title and deferred submission hooks appear by name. |
| A12, A13, A14, B02, B04 | Bulk Editing (Async) → Update related records from the model's save method; Hooks Reference → persistence resolver. |
| S03, S04, A02, A16 | Deprecations → Async settings and manager methods. |

The revised descendant snippet ran on disposable PostgreSQL through the actual background Books bulk POST and separate ORM q2 worker, synchronous Books bulk POST, and a single PowerCRUD form POST. Each saved the new Pages value and related Genre name. A separate direct save without `using=` also updated both, and the worker failure injected after both writes left Pages and Genre unchanged and recorded failure. Harness: `/tmp/h32-followup.JFmjSl` in the Django container.

The focused async polling, compatibility and sample selection passed 22 tests. `test_delegation_and_approved_details` and `test_routed_progress_permissions_and_csrf` cover the access and response contract; `test_public_tracking_config_mapping_is_coerced`, `test_public_tracking_overrides_super_chain_and_falsey_config`, and `test_async_task_detail_view_renders` cover the manager/history examples; `test_accepted_update_finishes_and_releases_locks_after_launches_are_disabled` covers queued jobs after disablement. The dashboard model mirrors the sample model. Strict site build passed.

## H3.2 follow-up B — remaining PowerCRUD pages

| Audit IDs | Page and heading |
| --- | --- |
| I01–I03, S01, S02 | README → Async bulk; site home → Async in brief; Getting Started → introduction; Concepts → Async Operation; Dockerised Development → Async Development Features. |
| B20 | Setup & Core CRUD basics → filtering and pagination paragraph following the filter settings. |
| A14, S07, B17, B18 | Bulk Editing (Synchronous) → Guarded deletes; validation hook mirrors the sample Genre model. |
| B19, A13 | Synchronous Persistence Hooks → Wire a cooperating synchronous view; Customisation Tips → bulk persistence guidance. |
| A14, B02 | Inline Editing → Add locks and permissions when needed. |
| T01–T04, T06 | Template Pack Customising → Queued bulk progress; Authoring and Publishing → Queued bulk outcomes; Customisation Tips → focused bulk outcomes override. Generated filenames stay out of the user contract. |
| B15, T05, I04 | Sample App → Books examples and Async list. History downgrade ordering stays in H3.3. |
| B01, I01, I02 | Testing → browser and Compose guidance; Dockerised Development → Async support and Background job settings. |
| A06, A09, A13, A16, B06, B07 | Part A's PowerCRUD settings, background guide, Hooks, and Async Reference sections cited above. Legacy resolver guidance now points to the current worker context in both Hooks locations. |

The complete CRUD example was checked and left alone because it stays on the supported synchronous setup and does not teach any retired coordination APIs. The accepted coordinator guides also remain unchanged in this follow-up. Package switching, pre-change compatibility, and the exact 0.9.19 schema order remain H3.3 dispositions in the audit.

### Removal ledger

| Topic removed or replaced | Reason / destination |
| --- | --- |
| README cache/lock shorthand and q2-only installation paragraph; site home launch and cleanup steps | Incomplete PowerCRUD setup. Replaced with database reservations and the background setup and coordinator links. |
| Synchronous persistence service example building a default backend outside its PowerCRUD view | Kept the validation/service separation and replaced the write path with the actual cooperating writer example in Synchronous Persistence Hooks. |
| Books custom validation at an async selection threshold | Wrong path. Replaced with the actual standalone synchronous sample view and the async guide's built-in writer rule. |
| Docker Celery forecasts and Redis-as-message-broker recipe | Unsupported in this integration; kept Redis as live progress storage and described the sample's real ORM queue. |
| Testing reference to the Phase D walkthrough | Replaced historical evidence with the current procedure for checking worker delivery. |
| Old sync-only release caveats and vague external locking advice | Replaced with the cooperating write contract, guarded delete behavior and standalone ordinary-write guard link. |
| Old compatibility name as a preferred worker resolver in Hooks table | Replaced with `get_current_task().manager`; the legacy name and replacement remain in Deprecations. |

### Verification

- Focused Part B Compose selection passed 12 tests. `test_protected_ordinary_delete_cascades_through_and_set_null` and `test_protected_sample_genre_delete_keeps_modal_open_with_error` cover guarded deletion and the exact sample validation hook. `test_sync_books_backend_updates_without_queueing` covers the synchronous view and cooperating writer. `test_inline_guard_blocks_locked_state` covers the locked-row response, and `test_async_task_list_recovers_last_matching_page` covers normal and HTMX page correction. `test_bulk_outcomes_component_renders_shared_async_progress_handler` and `test_mktemplate_copies_focused_bulk_outcomes_component` cover the template contract.
- Strict Zensical build passed with no issues. Checked 364 internal links and fragments across the 19 changed documentation pages and README.

### Full retired-wording sweep

Searched all of `docs/mkdocs` and `README.md` without a line limit. Remaining matches below are the intentionally listed retired names and legacy resolver, the active packaged recovery command, the coordinator queue-wait option and its legacy-setting warning, accurate database/cache distinctions, and the explicit Celery support limit.

```text
docs/mkdocs/guides/bulk_edit_async.md:58:python manage.py pcrud_install_recovery_schedule
docs/mkdocs/reference/async.md:27:Install the [PowerCRUD recovery schedule](./mgmt_commands.md#pcrud_install_recovery_schedule) to check interrupted jobs. Run [manual cleanup](./mgmt_commands.md#pcrud_cleanup_async-cleanup-async-artifacts) when investigating a specific problem. For records that remain protected or a worker that did not finish, follow [When things go wrong](../task-coordinator/when-things-go-wrong.md).
docs/mkdocs/reference/deprecations.md:114:| `CONFLICT_TTL` | Set `TASK_COORDINATOR_TIMING["QUEUE_WAIT"]` for the queue wait. |
docs/mkdocs/reference/deprecations.md:115:| `CLEANUP_GRACE_PERIOD`, `MAX_TASK_DURATION` | Use the coordinator's separate queue, running and unresolved timing settings. |
docs/mkdocs/reference/deprecations.md:116:| `CLEANUP_SCHEDULE_INTERVAL` | Set `TASK_COORDINATOR_TIMING["RECOVERY_INTERVAL"]` and configure the recovery schedule. |
docs/mkdocs/reference/deprecations.md:117:| `add_conflict_ids`, `remove_conflict_ids` | Pass `conflict_ids` when launching and allow completion or recovery to release resources. |
docs/mkdocs/reference/deprecations.md:118:| `add_active_task`, `remove_active_task`, `get_active_tasks`, `is_active_task` | Launch through the manager, retain the task key and read `get_task_observation()`. |
docs/mkdocs/reference/deprecations.md:119:| `clear_expired_progress_keys`, `validate_cache_backend` | Let progress entries expire and use `validate_async_cache()` to check the display cache. |
docs/mkdocs/reference/deprecations.md:120:| `get_task_status_cache_only`, `is_task_complete_cache_only` | Use `get_task_observation()`; status depends on the database job record. |
docs/mkdocs/reference/deprecations.md:121:| `cleanup_active_tasks` | Use `cleanup_completed_tasks()` for the recovery summary. |
docs/mkdocs/reference/deprecations.md:122:| `AsyncManager.resolve_manager` | In worker code, use `get_current_task().manager`. |
docs/mkdocs/reference/hooks.md:45:    | `AsyncManager.resolve_manager()` | Legacy resolver. Inside a running worker use `get_current_task().manager`. |
docs/mkdocs/reference/mgmt_commands.md:534:## `pcrud_install_recovery_schedule` {#pcrud_install_recovery_schedule}
docs/mkdocs/reference/mgmt_commands.md:537:python manage.py pcrud_install_recovery_schedule
docs/mkdocs/task-coordinator/index.md:69:When you launch a job, the coordinator records it in your database and reserves the records you named. django-q2 puts the job on its queue and runs it in a worker. The coordinator records the outcome and releases the records when it has enough information to do so safely. A recovery job you schedule checks for work interrupted along the way. The cache is used for live progress messages. Reservations stay in the database.
docs/mkdocs/task-coordinator/index.md:71:The coordinator currently works only with django-q2. It is not a task queue and does not replace one. Celery and Django's built-in Tasks framework are not supported. The queue you choose within q2 affects recovery. Automatic coordinator retries need q2's ORM queue, which stores its messages in the database. See [When things go wrong](./when-things-go-wrong.md) for what can be retried.
docs/mkdocs/task-coordinator/settings.md:12:| `CACHES` | Django's cache configuration | Use a cache shared by the worker and web processes if you want to see live progress. A cache failure does not clear database reservations. Set a finite client socket timeout on network caches so an unresponsive cache does not stall a worker or a recovery run indefinitely. |
docs/mkdocs/task-coordinator/settings.md:49:| `conflict_ttl` | `3600` seconds | Default queue wait when no explicit `QUEUE_WAIT` is configured. |
docs/mkdocs/task-coordinator/settings.md:96:| `task_coordinator.W003` | For PowerCRUD projects with the old `CONFLICT_TTL` setting, migrate the queue-wait value to `TASK_COORDINATOR_TIMING["QUEUE_WAIT"]`. |
docs/mkdocs/task-coordinator/settings.md:97:| `powercrud.W002` | PowerCRUD only. Review duplicate or invalid schedule rows and enable the q2 scheduler. Run `pcrud_install_recovery_schedule` after q2 migrations. Standalone projects use their own [recovery callable](./quick-start.md#schedule-recovery). |
```

## H3.3 final documentation destinations

The [audit register reconciliation](phase_H_h3_audit.md#deferred-documentation-register-reconciliation) maps each of the 25 deferred rows to these IDs. The table below gives the final destination for each of the 74 entries. The upgrade checklist consolidates breaking changes for 0.9.19 users and links to the relevant guides.

| Audit IDs | Final page and heading or internal disposition |
| --- | --- |
| S01, S07, S10 | Task Coordinator Settings → Django settings and Coordinator options; upgrade guide → Before you upgrade. |
| S02, S05 | Configuration Options → Settings Configuration, including both PowerCRUD terminal-result settings. |
| S03, S04, A02, A06, A16 | Deprecations → Async settings and manager methods; upgrade guide → Before you upgrade. |
| S06, S08, B08 | Task Coordinator Settings → Coordinator options and django-q2 settings. |
| S09 | Bulk Editing (Async) → Configure the application; Bulk Editing (Synchronous) → Selection and update rules. |
| A01, A04, A05 | Async Manager → Launch and observe a custom job and Lifecycle hooks; upgrade guide → Before you upgrade for retained and removed interfaces. |
| A03, P04, P10 | Running jobs → Protect ordinary writes; the low-level resource representation stays internal. |
| A07, B16, P03, P08 | Running jobs → Read the job's status; Async Architecture & Reference → JSON response and Stop outcomes. |
| A08, B06, I03 | Async Architecture & Reference → Access to task progress and Grant access using model permissions. |
| A09, B05 | Bulk Editing (Async) → Submit a job; Hooks Reference → Async hooks and extension points; Async Architecture & Reference → From form submit to result. |
| A10, B13, P07 | Async dashboard → Observe lifecycle events and Clean up related dashboard data; Running jobs → Add history when users need it. |
| A11, T05 | Async dashboard → Choose the history model, Job titles, and Show history and progress. |
| A12, A13 | Bulk Editing (Async) → Update related records from the model's save method and Enable background work on the view. |
| A14 | Inline Editing → Add locks and permissions when needed; Synchronous Persistence Hooks → Wire a cooperating synchronous view. |
| A15, B10 | When things go wrong → Records stay reserved and Last resort: force cleanup. |
| T01, T02, T03, T04 | Customising → Queued bulk progress; upgrade guide → Before you upgrade. |
| T06 | Internal. Generated names are not presentation hooks. Keep the manifest-based contract in template pack guidance. |
| C01, C03, C04 | Management Commands → `pcrud_cleanup_async` and `pcrud_install_recovery_schedule`. The recovery check is now `powercrud.W002`. |
| C02, P06 | Quick start → Schedule recovery; When things go wrong → Records stay reserved. |
| C05 | Task Coordinator Settings → Read Django's configuration checks. |
| C06, B07, P05 | Async Architecture & Reference → JSON response and Stop outcomes; Running jobs → Read the job's status for the standalone limit. |
| B01, B02, B14, P01 | Task Coordinator Overview → Choose a database; Task Coordinator Settings → Django settings; Quick start → Configure your own Django project. |
| B03, B17, B18 | Bulk Editing (Synchronous) → Guarded deletes; Running jobs → Delete through the guard. Statement batching is internal. |
| B04 | Upgrade guide → Before you upgrade, keep writes together. |
| B09, B11, B12, P09 | When things go wrong → The launch was refused, The job never seems to start, and The job stopped partway; Running jobs → Launch work for two records and Decide whether a job can run again. |
| B15 | Sample App → Books persistence examples; Bulk Update Persistence → Try the synchronous Books example; upgrade guide → Before you upgrade for 0.9.18 compatibility. |
| B19 | Synchronous Persistence Hooks → Wire a cooperating synchronous view; upgrade guide → Before you upgrade. |
| B20 | Setup & Core CRUD basics → filter and pagination guidance; upgrade guide → Who needs to act? |
| I01, I02, I06, P02 | Quick start → Install the package and download the example, Configure your own Django project; Bulk Editing (Async) → Configure the application; Running jobs → Launch work for two records. |
| I04, I05 | Upgrade guide → Upgrade in order and Go back to 0.9.19. |

### Evidence and release handoff

The public synchronous persistence hook example in Synchronous Persistence Hooks was exercised with PostgreSQL through the ordinary bulk POST. With the alias unset and with the alias configured, validation refused five pages without changing the record, and a valid 130-page update saved. With coordination enabled, a competing reservation refused a second update and preserved the saved value. The tested example also explicitly enables HTMX and modals, as does the background view example.

The upgrade guide follows the verified H2.5 drain, installation and schema sequence. The recovery command and check ID are covered by the later focused command checks. No release commands, version bumps, or index publications were performed. There are no tracked literal references to 0.9.20. The release script requires an explicit bump level, and its illustrative patch invocation does not set the release version. H4 must choose a minor bump for 0.10.0. The coordinator 0.1.0 version is already declared; its separate release route remains H4 work.

The final strict Zensical build reported no issues. The link sweep checked 523 local/site link occurrences, including fragment targets and the draft release links resolved against the local build. Public docs and both READMEs have no remaining unlinked upgrade-note or phase-name references. The H3.3 guide is written against the recorded rehearsal; no new install or publish of the future version was attempted.
