# Phase H3 compatibility and documentation audit

Baseline `0.9.19` (`b1b1dfdf`), candidate `185f9bb4`. Source and documentation inspection only. See the register reconciliation and stale-text inventory below. Scope includes both packages and the bundled sample.

**Inventory.** 74 entries: 10 settings, 16 Python API, 6 templates and browser hooks, 6 commands and messages, 20 behaviour, 6 installation, and 10 standalone surface. All 25 deferred register rows are mapped.

**Breaking changes.** Async deployments must install and configure the coordinator on a supported writer database, drain legacy work, and migrate. Manual cache reservation and active-task methods are removed. Coordinated background bulk writes reject custom persistence, route many-to-many changes to the writer, and require declared delete cascades. Progress now requires task-level access and uses a JSON polling contract. Subclasses and template overrides need review against the changed hooks below.

**Review decisions.** The maintainer note classifies 209 names (59 Supported, three Legacy, 147 Internal). Confirm the explicit standalone RelationshipGuard integration and the proposed extension boundary during review. The progress URL is settled. The schedule-command and warning-ID fixes have a separate product brief.

Key: **Sync** PowerCRUD synchronous users, **Async** PowerCRUD async users, **Coordinator** standalone users, **Sample** sample app only. Compatibility uses **break**, **change**, or **add**. Dispositions identify existing pages by path relative to `docs/mkdocs`; coordinator destinations are within Task Coordinator. Refer to [stale text](#stale-text-inventory) for current file and line locations by subject.

## 1. Settings

| ID | Change | Source | Audience / compatibility | Disposition |
| --- | --- | --- | --- | --- |
| S01 | New Django setting `TASK_COORDINATOR_DATABASE_ALIAS` selects the coordinator database and must match the protected writer. | `powercrud/apps.py:check_async_database_alias`, `task_coordinator/manager.py:validate_async_configuration` | Async / break; Coordinator / add | `reference/config_options.md`, coordinator Settings, upgrade note |
| S02 | `CACHE_NAME` selects progress display storage and no longer selects the reservation store. | `task_coordinator/manager.py:get_cache, check_conflict` | Async / change | `reference/config_options.md`, `reference/async.md` |
| S03 | `CONFLICT_TTL` is a deprecated queue-wait alias, subject to explicit `QUEUE_WAIT` overriding it. | `task_coordinator/config.py:database_timing`, `checks.py:check_database_coordination` | Async / break | `reference/config_options.md`, upgrade note |
| S04 | `CLEANUP_GRACE_PERIOD`, `MAX_TASK_DURATION`, and `CLEANUP_SCHEDULE_INTERVAL` no longer govern database recovery. | `powercrud/conf.py`, `schedules.py:recovery_schedule_defaults`, `task_coordinator/checks.py` | Async / break | `reference/config_options.md`, upgrade note |
| S05 | `PROGRESS_TTL` governs transient progress, while terminal display uses `TERMINAL_RESULT_TTL` (86400) and `TERMINAL_RESULT_MAX_BYTES` (16384 minimum 1024). | `powercrud/conf.py`, `task_coordinator/config.py:CoordinatorConfig`, `manager.py:validate_async_configuration` | Async, Coordinator / add | `reference/config_options.md`, coordinator Settings |
| S06 | `TASK_COORDINATOR_TIMING` sets queue wait 3600, delivery window 7200, lease 120, retries 2, retry window 900, unresolved limit 900, recovery interval 300 and resource-init wait 2. | `task_coordinator/config.py:DATABASE_TIMING_DEFAULTS, database_timing` | Async, Coordinator / add | Coordinator Settings, `reference/config_options.md` cross-link |
| S07 | `TASK_COORDINATOR_PROTECTED_RELATIONSHIPS` declares cascades per scope, including paths reaching unprotected dependent tables. | `task_coordinator/relationships.py`, `write_protection.py` | Async, Coordinator / break | Coordinator Settings, `guides/bulk_edit_async.md`, upgrade note |
| S08 | ORM q2 timeout must be positive and below retry, q2 `max_attempts` must be zero and effective named cluster settings matter. | `task_coordinator/config.py:validate_orm_timing, q2_cluster_for_queue` | Async, Coordinator / break | Coordinator Settings, `guides/bulk_edit_async.md` |
| S09 | The full 1,000-record form needs Django field-count headroom, such as 1,100 before additional values, while the sample permits 10,000. | `powercrud/conf.py`, bulk form templates, `src/config/settings.py:DATA_UPLOAD_MAX_NUMBER_FIELDS` | Sync, Async / change | `reference/config_options.md`, existing bulk guides already cover this |
| S10 | Coordinator-specific namespace, cache alias, key prefixes and result limits come from explicit `CoordinatorConfig`. | `task_coordinator/config.py:CoordinatorConfig` | Coordinator / add | Coordinator Settings |

## 2. Python API

| ID | Change | Source | Audience / compatibility | Disposition |
| --- | --- | --- | --- | --- |
| A01 | `AsyncManager` subclasses `TaskCoordinator` and accepts keyword-only `coordination_config` and `executor`. | `powercrud/async_manager.py:AsyncManager` | Async / add | `guides/async_manager.md` |
| A02 | Manual `add_conflict_ids`, `remove_conflict_ids`, `add_active_task`, `remove_active_task`, `get_active_tasks`, `is_active_task` and `clear_expired_progress_keys` are removed. | Tagged `powercrud/async_manager.py`; candidate `task_coordinator/manager.py` | Async / break | `guides/async_manager.md`, upgrade note |
| A03 | `check_conflict` reads owned rows on the coordination alias and requires that alias. | `task_coordinator/manager.py:check_conflict` | Async, Coordinator / break | `guides/async_manager.md`, coordinator Running jobs |
| A04 | Legacy launch, completion, dashboard and outcome imports have compatibility forwarding, while the core implementation lives in the coordinator. | `powercrud/async_hooks.py`, `async_dashboard.py`, `async_outcomes.py`, `_coordinator/` | Async / change | `guides/async_manager.md`, upgrade note |
| A05 | `launch_async_task` remains the PowerCRUD wrapper and forwards explicit identity, worker and q2 options through coordinator launch. | `powercrud/async_manager.py:launch_async_task`, `task_coordinator/manager.py:launch` | Async / change | `guides/async_manager.md` |
| A06 | Task status and the legacy cache-only observation helpers now use database identity and execution evidence; unknown has an explicit status. | `task_coordinator/manager.py:get_task_status*, is_task_complete*, get_task_observation` | Async / break for callers relying on cache-only reads or old sentinel | `guides/async_manager.md`, upgrade note |
| A07 | `get_progress` accepts an execution ID and progress is scoped to matching execution identity. | `task_coordinator/manager.py:get_progress, update_progress` | Async, Coordinator / change | `guides/async_manager.md`, coordinator Running jobs |
| A08 | `grant_async_task_access` and `get_async_progress_details` let an application grant task/action access and control visible details. | `powercrud/async_manager.py:AsyncManager`, `async_progress.py:can_access_task, progress_view` | Async / add | `reference/hooks.md`, `guides/async_manager.md` |
| A09 | `get_bulk_task_title` supplies a readable title and `async_queue_waiting_for_commit` renders a pending submission. | `powercrud/mixins/bulk_mixin/view_mixin.py` | Async / add | `reference/hooks.md`, `guides/bulk_edit_async.md` |
| A10 | Completion and cleanup callbacks now execute under durable claims, and cleanup must tolerate repeats. | `task_coordinator/manager.py:complete, cleanup_dashboard_data, handle_task_completion`, `q2.py` | Async, Coordinator / change | `guides/async_dashboard.md`, coordinator When things go wrong |
| A11 | The tracking mixin can forward a display title and stores lifecycle updates on the configured record model. | `powercrud/async_dashboard.py`, `task_coordinator/tracking.py:ModelTrackingMixin, AsyncDashboardConfig` | Async / add | `guides/async_dashboard.md` |
| A12 | Async context exposes the current task and ownership checkpoint; descendant registration must fit the admitted write boundary. | `powercrud/async_context.py`, `task_coordinator/context.py` | Async, Coordinator / change | `reference/async.md`, coordinator Running jobs |
| A13 | Guarded bulk callable validation applies at launch and worker admission, so overriding the persistence backend no longer enables custom coordinated background saves. | `powercrud/async_manager.py:validate_guarded_callable`, `tasks.py:bulk_update_task` | Async / break | `guides/bulk_edit_async.md`, upgrade note |
| A14 | Coordinated form and inline writes route lookup and validation to the writer and enforce resource and relationship guards inside the transaction; bulk and delete use their guarded operation paths. | `powercrud/mixins/{core,form,inline_editing,delete}_mixin.py`, `bulk_mixin/operation_mixin.py` | Sync, Async / change | `reference/hooks.md`, upgrade note |
| A15 | `force_cleanup_task` operates on retained identity with a reason and can require a separately audited actor override. | `task_coordinator/manager.py:force_cleanup_task` | Async, Coordinator / add | Coordinator When things go wrong, `reference/mgmt_commands.md` |
| A16 | `AsyncManager.validate_cache_backend` is removed; `validate_async_cache` probes display caching and `validate_async_configuration` checks coordination. | Tagged `powercrud/async_manager.py`; candidate `task_coordinator/manager.py` | Async / break | `guides/async_manager.md`, upgrade note |

## 3. Templates, CSS and JavaScript

| ID | Change | Source | Audience / compatibility | Disposition |
| --- | --- | --- | --- | --- |
| T01 | Both pack `bulk_edit_form.html` files remain; old inline async polling code is removed and shared progress handling takes over. The legacy DaisyUI path also remains. | `powercrud/templates/powercrud/packs/daisyui/bulk_edit_form.html`, Bootstrap equivalent, `powercrud/daisyUI/bulk_edit_form.html` | Async / break for copies relying on old inline handlers | `reference/mgmt_commands.md`, upgrade note |
| T02 | Queued outcome markup uses `data-powercrud-async-progress="bulk"`, `data-powercrud-pack`, `data-powercrud-queued-note`, self-targeted polls without HTMX swap, and a bounded request timeout. | Both pack `partial/bulk_outcomes.html` files | Async / break for overridden progress fragments | `guides/bulk_edit_async.md`, upgrade note |
| T03 | Shared `async_progress_handler.html` consumes JSON, renders Stop and Refresh controls, and sends Stop with the CSRF token in `data-powercrud-stop-csrf`. | `powercrud/templates/powercrud/async_progress_handler.html` | Async / break for custom polling JS | `reference/async.md`, upgrade note |
| T04 | The queued outcome accepts a pending submission message and keeps success visible until closed. | `bulk_mixin/view_mixin.py:_render_async_queue_progress`, both `bulk_outcomes.html`, shared handler | Async / change | `guides/bulk_edit_async.md` |
| T05 | The sample dashboard has shared task summary markup and pack-specific details that show the title, status and Stop controls. | `sample/templates/sample/async_task_summary.html`, sample pack detail templates | Sample / change | `reference/sample_app.md` |
| T06 | Manifest and hashed JS/CSS filenames change with the shipped bundles. | `powercrud/assets/manifest.json`, `assets/django_assets/` | Sync, Async / change if pinned manually | Internal for generated names; document only stable hooks and manifest-based lookup |

## 4. Commands, scheduled tasks and messages

| ID | Change | Source | Audience / compatibility | Disposition |
| --- | --- | --- | --- | --- |
| C01 | `pcrud_cleanup_async` reports cleaned, uncertain and failed work and supports `--force-task`, `--reason`, `--release-despite-unknown-effects` and `--actor`. | `powercrud/management/commands/pcrud_cleanup_async.py` | Async / change | `reference/mgmt_commands.md`, upgrade note |
| C02 | `list_unresolved_executions` reports unresolved executions and retained resources with their identity. | `task_coordinator/management/commands/list_unresolved_executions.py` | Async, Coordinator / add | Coordinator When things go wrong, `reference/mgmt_commands.md` |
| C03 | Scheduled recovery checks exactly one enabled, configured row on the q2 schedule alias, using the configured interval in whole minutes. | `powercrud/schedules.py:RECOVERY_FUNCTION, recovery_schedule_defaults, check_recovery_schedule` | Async / break if configured using removed interval | `reference/mgmt_commands.md`, upgrade note |
| C04 | `powercrud.W001` reports missing or invalid recovery scheduling and PowerCRUD checks async alias wiring on startup. | `powercrud/schedules.py:check_recovery_schedule`, `apps.py:check_async_database_alias` | Async / change | `reference/mgmt_commands.md`, `reference/config_options.md` |
| C05 | Coordinator checks report invalid aliases and backend/isolation issues, unverified backends, and deprecated or obsolete timing settings. | `task_coordinator/checks.py` (E001, E002 and W-series) | Async, Coordinator / add | Coordinator Settings |
| C06 | The polling UI reports unknown, failed, partially completed, stopped and completed outcomes separately and shows an explicit refresh action after polling stops. | `powercrud/async_progress.py`, shared progress handler | Async / change | `reference/async.md` |

## 5. Behaviour

| ID | Change | Source | Audience / compatibility | Disposition |
| --- | --- | --- | --- | --- |
| B01 | PostgreSQL and SQL Server are verified for database coordination; supported MySQL/MariaDB and Oracle are unverified, and SQLite is limited to paths without background coordination. | `task_coordinator/checks.py:validate_database_settings`, candidate SQL Server harness | Async, Coordinator / break | Coordinator Quick start and Settings, `guides/bulk_edit_async.md`, upgrade note |
| B02 | Protected rows and covered writes share the writer database, require NOWAIT and explicit Read Committed, and reject overlap with an ordinary writer holding the guard. | `task_coordinator/database_resources.py`, `database_execution.py`, `write_protection.py` | Sync with coordination enabled, Async, Coordinator / break | Coordinator Running jobs, `reference/async.md` |
| B03 | Guarded deletion verifies the exact Collector-selected records and preserves original predicates in bounded batches, including through-table deletes and deferred field updates. | `task_coordinator/write_protection.py` | Async, Coordinator / change | Coordinator When things go wrong for cascade requirements; internal for bind batching because it has no supported tuning interface |
| B04 | Coordinated many-to-many edits use the writer alias for both primary and related writes. | `powercrud/mixins/bulk_mixin/operation_mixin.py`, `tasks.py` | Async / break for cross-database assumptions | `guides/bulk_edit_async.md`, upgrade note |
| B05 | Launch inside an application transaction defers queue submission until commit and releases pending access on rollback. | `powercrud/mixins/bulk_mixin/view_mixin.py`, `task_coordinator/database_execution.py` | Async / change | `reference/async.md` |
| B06 | Progress and Stop require matching task identity and action-specific authorization, including for delegates and legacy identities. | `powercrud/async_progress.py:requester, can_access_task, read_pending_task, progress_view` | Async / break for permissive custom polling | `reference/async.md`, upgrade note |
| B07 | Stop supports covered PowerCRUD update and delete jobs and requires POST, CSRF and a matching execution and attempt; rollback can yield Stopped, a winning commit remains Completed, and unrelated failure remains Failed. | `powercrud/async_progress.py:progress_view`, `task_coordinator/manager.py:_supports_stop, request_task_stop, _observe_database_task` | Async / add | `guides/bulk_edit_async.md`, coordinator Running jobs for the standalone limitation in P05 |
| B08 | Queue wait, running leases, retry eligibility, unresolved review and result visibility have separate deadlines. | `task_coordinator/config.py:database_timing`, `lease.py`, `database_execution.py` | Async, Coordinator / break for old TTL assumptions | Coordinator Settings and When things go wrong |
| B09 | Runtime identity and receipts distinguish an unsettled publisher from a delayed delivery or a worker lost after admission; queue absence alone is insufficient. | `task_coordinator/q2.py:Q2Adapter`, `database_execution.py`, `retirement.py` | Async, Coordinator / change | Coordinator When things go wrong |
| B10 | Normal recovery can settle a covered rollback or confirmed commit after fencing; uncovered effects and a late rollback without matching attempt-end evidence can retain reservations. | `task_coordinator/database_execution.py`, `manager.py:cleanup_completed_tasks, force_cleanup_task` | Async, Coordinator / change | Coordinator When things go wrong |
| B11 | Automatic retry is ORM-only and depends on the write or replay contract; late matching deliveries are settled without repeating a completed write. | `task_coordinator/q2.py:Q2Adapter, _finish_database_attempt`, `retirement.py` | Async, Coordinator / change | Coordinator Running jobs and When things go wrong |
| B12 | ORM and Redis retention depend on verified broker-specific receipt evidence, other brokers retain identity indefinitely, and retirement leaves a permanent key marker per namespace. | `task_coordinator/retirement.py`, `q2.py`, `models.py` | Async, Coordinator / break for reused keys | Coordinator Running jobs, upgrade note |
| B13 | Completion recovery can release reservations and defer publication or cleanup independently; cleanup hooks may run again, but a claimed callback is single-attempt. | `task_coordinator/q2.py`, `manager.py:_reconcile_database_tasks` | Async, Coordinator / change | Coordinator When things go wrong, `guides/async_dashboard.md` |
| B14 | Cache-client delay still stalls progress, worker or recovery work even though cache entries no longer hold database reservations. | `task_coordinator/manager.py:update_progress, remove_progress_key`, `q2.py` | Async, Coordinator / change | Coordinator Settings, `reference/async.md` |
| B15 | Both background Books demos use built-in saves and show row counts; the synchronous Books route demonstrates a handled custom bestseller refusal. | `sample/views.py:BookCRUDView, PowerFieldBookCRUDView, SyncBookCRUDView`, `sample/services.py:BookBulkUpdateService`, `powercrud/tasks.py` | Sample / change | `reference/sample_app.md`; carry the 0.9.18 custom async compatibility change to the upgrade note |
| B16 | A task can have a confirmed commit before its result details are published. | `task_coordinator/manager.py:_observe_database_task`, `examples/standalone_q2.py:run_job` | Async, Coordinator / change | Coordinator Running jobs, `reference/async.md` |
| B17 | Guarded deletion of a root with a custom model `delete()` requires `before_protected_delete()`; the Collector uses the hook and bypasses the custom `delete()` body. | `task_coordinator/relationships.py:RelationshipGuard.delete`; `powercrud/mixins/delete_mixin.py`, `bulk_mixin/operation_mixin.py`, `tasks.py:bulk_delete_task` | Sync with coordination, Async / break for guarded single or bulk delete | `guides/bulk_edit_sync.md`, `guides/bulk_edit_async.md`, upgrade note |
| B18 | Guarded single and bulk deletion rejects any `on_delete` action other than CASCADE, SET_NULL, PROTECT, RESTRICT and DO_NOTHING, including SET_DEFAULT and SET(callable), when traversing the protected graph. | `task_coordinator/relationships.py:RelationshipGuard.delete`; same synchronous and background paths as B17 | Sync with coordination, Async, Coordinator / break | Existing bulk guides, coordinator Running jobs, upgrade note |
| B19 | A coordinated synchronous view with overridden `persist_bulk_update` must set `database_cooperating_bulk_persistence = True`, promising to write on the coordinator alias under the applicable resource and relationship guards, for example by delegating to the built-in guarded writer; the flag itself acquires no locks. | `powercrud/mixins/bulk_mixin/view_mixin.py`, `bulk_mixin/operation_mixin.py:_database_bulk_manager, _perform_bulk_update`, `sample/views.py:SyncBookCRUDView` | Sync with `TASK_COORDINATOR_DATABASE_ALIAS` and a coordinator-capable view / break | `guides/advanced/persistence_hooks_sync.md`, upgrade note |
| B20 | A positive query-string page beyond the end renders the last page and corrects the URL with a redirect or `HX-Replace-Url`; path-based and invalid parameters retain their existing handling. | `powercrud/mixins/paginate_mixin.py:paginate_queryset`, `core_mixin.py` | Sync, Async / change | `guides/setup_core_crud.md` |

## 6. Installation and integration

| ID | Change | Source | Audience / compatibility | Disposition |
| --- | --- | --- | --- | --- |
| I01 | PowerCRUD's `async` extra pulls the new coordinator, which depends on Django and django-q2, while synchronous PowerCRUD can run without either optional distribution. | Both `pyproject.toml` files, `powercrud/_async_dependency.py` | Sync, Async, Coordinator / break for older install instructions | `guides/getting_started.md`, `guides/bulk_edit_async.md`, coordinator Quick start, upgrade note |
| I02 | Async Django settings add `task_coordinator` next to `django_q` and apply coordinator migrations to the configured coordination database. | `task_coordinator/apps.py`, `migrations/0001_initial.py` through `0004_attempt_unresolved_deadline.py`, `src/config/settings.py` | Async, Coordinator / break | Coordinator Quick start, `guides/bulk_edit_async.md`, upgrade note |
| I03 | Include `powercrud.urls` under the host prefix and reverse `powercrud:async_progress`; prefix composition is unchanged, and the route now requires an importable coordinator as well as `django_q` in installed apps. | Both revisions of `powercrud/urls.py` and `async_manager.py:get_url` | Async / dependency change | `guides/async_manager.md`, `reference/async.md` |
| I04 | Sample migrations add a non-null display title and Stopped choice; downgrade to the old sample reverses to 0006 before uninstalling the candidate and drops candidate titles. | `sample/migrations/0007_asynctaskrecord_display_title.py`, `0008_alter_asynctaskrecord_status.py`; H2 downgrade evidence | Sample / break | Upgrade note, `reference/sample_app.md` |
| I05 | Legacy delivery must be drained before switching workers; PowerCRUD package migration files are unchanged, coordinator tables may remain on downgrade, and coordinator history does not carry back. | Tagged and candidate migration trees and job identity paths; H2 evidence | Async / break | Upgrade note |
| I06 | The coordinator example ships in the sdist and needs a PostgreSQL driver, explicit Read Committed, shared progress cache and separate ORM q2 worker. | Coordinator `pyproject.toml`, `examples/standalone_q2.py`, `README.md` | Coordinator / add | Coordinator Quick start |

## 7. Standalone coordinator surface

| ID | Surface | Source | Audience / compatibility | Disposition |
| --- | --- | --- | --- | --- |
| P01 | Instantiate `TaskCoordinator` with a keyword-only `coordination_config` and set `TASK_COORDINATOR_DATABASE_ALIAS` to match `CoordinatorConfig.database_alias`; the config also selects the namespace and progress settings. | `task_coordinator/__init__.py`, `config.py`, `manager.py:TaskCoordinator` | Coordinator / add | Coordinator Overview, Quick start, Settings |
| P02 | `launch(func, *args, worker_kwargs=…, task_key=…, conflict_ids=…, user=…, affected_objects=…, display_title=…, execution_options=…, safe_replay=…)` submits importable work; the worker must accept the coordinator-supplied metadata. | `task_coordinator/manager.py:launch`, `q2.py` | Coordinator / add | Coordinator Running jobs |
| P03 | Workers use `get_current_task` and `update_progress`; observers use `get_task_observation` and wait for published details where required. | `task_coordinator/context.py`, `manager.py`, standalone example | Coordinator / add | Coordinator Quick start and Running jobs |
| P04 | Callers can use `check_conflict` to observe reservations and supply conflict IDs at launch; reservation lifetime is tied to admission and completion. | `task_coordinator/manager.py:launch, check_conflict` | Coordinator / add | Coordinator Running jobs |
| P05 | The standalone host owns observation authorization and presentation; ordinary standalone `launch()` supplies neither covered rollback metadata nor the trusted PowerCRUD update/delete subject, so no Stop target is advertised and `request_task_stop` returns `stale`. | `task_coordinator/manager.py:launch, _supports_stop, request_task_stop, get_task_observation` | Coordinator / limitation | Coordinator Running jobs |
| P06 | Schedule an importable application callable that instantiates or reconstructs the configured coordinator and periodically calls `cleanup_completed_tasks()` for each namespace; without it, normal completions can settle but interrupted submissions, expired attempts, deferred completion and retirement can remain unresolved, retaining protection until manual reconciliation. | `task_coordinator/manager.py:cleanup_completed_tasks, _reconcile_database_tasks`, `config.py:database_timing`; PowerCRUD wrapper `powercrud/schedules.py:cleanup_async_artifacts` | Coordinator / operational requirement | Coordinator Quick start and When things go wrong; include the recovery interval, `list_unresolved_executions` and `force_cleanup_task` |
| P07 | Applications can subclass the coordinator for lifecycle, completion and dashboard cleanup, and reconstruct the same manager/config in a worker. | `task_coordinator/manager.py:prepare_manager_config, export_manager_config, get_manager_spec, async_task_lifecycle, handle_task_completion, cleanup_dashboard_data`, `reconstruction.py` | Coordinator / add | Coordinator Running jobs; support boundary needs confirmation |
| P08 | Typed worker outcomes and configuration, submission and conflict exceptions give callers structured results and failures. | `task_coordinator/types.py:BusinessOutcome`, `exceptions.py` | Coordinator / add | Coordinator Running jobs and When things go wrong |
| P09 | A task key remains single-use within a namespace after retirement; use a unique suffix for repeated work. | `task_coordinator/database_execution.py`, `retirement.py` | Coordinator / add | Coordinator Running jobs |
| P10 | Standalone ordinary writes can cooperate by acquiring `RelationshipGuard(coordinator).lock(model, ids)` and applicable relationship protection inside `transaction.atomic(using=alias)` on the same alias and namespace as job launch, before mutating; plain ORM writes acquire no coordinator guard and outside a managed job `bulk_write_transaction` only opens a transaction. | `task_coordinator/relationships.py:RelationshipGuard.lock, protect_changes, delete`, `write_protection.py:bulk_write_transaction` | Coordinator / add | Coordinator Running jobs and Settings |

## Accidental public names and decisions

- Keep result snapshot/reconstruction helpers, q2 adapter internals, database models, fencing and retirement helpers, and the PowerCRUD `_coordinator` shim internals out of user-facing API documentation. Their names are importable but encode durable protocol details.
- The maintainer inventory below proposes a group for every candidate-defined importable public name. The Supported group is the documentation scope Michael selected.
- Treat `get_task_status_cache_only`, `is_task_complete_cache_only`, and `cleanup_active_tasks` as compatibility names. Decide whether to document them as legacy or deprecate them explicitly.
- **Possible misleading warning.** `powercrud/schedules.py:check_recovery_schedule` tells users to run `install_recovery_schedule`; the command exists under `sample/management/commands/install_recovery_schedule.py` and the PowerCRUD distribution excludes the sample. Installed consumers need a usable scheduling instruction.
- **Closed URL question.** Both revisions use the same prefix composition. Document inclusion of `powercrud.urls` and reversal of `powercrud:async_progress`.
- **Compatibility hazard.** Published success can precede available details (B16). Consumers that assume any terminal observation includes a result must wait for publication.

## Separate product work agreed by Michael

Ship a `pcrud_` recovery-schedule command in PowerCRUD, keep the sample command working and update the hint. Give the recovery check a fresh ID because favourites already uses `powercrud.W001`. This work will supersede the H2 candidate when implemented. Run focused command, sample entry-point, hint and unique-ID tests, and repeat affected installed command and system-check verification at the H4 rebuild. This audit revision changes no product code.

## Deferred documentation register reconciliation

| Deferred row | Disposition |
| --- | --- |
| F4 delegation | A08, B06 |
| F5 Request stop | B07, T03 |
| Cache design | S02, B02, B14 |
| Async settings | S01–S08 |
| Setup and settings | S01, S05, S08, I01–I03 |
| Cache client timeout | B14 |
| F3 cache-capacity guidance | S02, B14 |
| Managed submission under ordinary-write contention | B02 |
| Receipt recovery procedure | B09–B12 |
| Hard-killed jobs without covered rollback evidence | B10, A15, P06; retain protection pending exact execution, attempt, writer exit or fence, ownership and audited release evidence |
| G3.4 submissions stuck at in flight | B09 |
| G3.4 retirement investigation | B09, B12, C02 |
| G3 broker retry and retention | B11, B12, P09 |
| G3 timing, scheduling and operator recovery | S06, C02–C05, B08, I02; `0003_execution_closed_at` is additive and supplies no historical closure timestamp |
| G3 completion recovery | A10, B13, C03 |
| G3 settings migration | S03–S06, I05 |
| PowerCRUD unresolved outcome message | C06, B10; compare administrator-assistance wording with the shared handler before drafting |
| Late rollback without attempt-end evidence | B10, A15 |
| Database-backed handover configuration | B02, B08–B10 |
| Books custom persistence and background bulk updates | A13, B15 |
| Database coordination backend support and startup checks | B01, B02, C04, C05 |
| G4 statement size and contention timing | B02, B03; individual diagnostic bind counts belong in H1 evidence |
| Protected delete cascade declarations | S07, B03 |
| PowerCRUD configuration and examples | S01–S09, A01–A14, I01–I03 |
| Bulk form field-count headroom | S09; existing documentation already covers it |

## Stale text inventory

Sweeps cover `docs/mkdocs`, root `README.md` and the coordinator README. SQLite references about synchronous tests and the development stack are not evidence of an unsupported async recommendation. The candidate coordinator README already uses PostgreSQL.

| Audit IDs | Current text location | Stale claim or omission |
| --- | --- | --- |
| I01–I03, S01 | `README.md:138`; `docs/mkdocs/guides/async_manager.md:13`; `docs/mkdocs/guides/bulk_edit_async.md:17–32,109`; `docs/mkdocs/reference/async.md:11` | Async prerequisites omit the coordinator app, migration and writer database requirements, and treat shared cache as mandatory coordination. |
| A02 | `docs/mkdocs/guides/async_manager.md:129,136`; `docs/mkdocs/reference/async.md:60` | Manual reserve/release and active-task operations are described as available. |
| B05, B09, B13 | `docs/mkdocs/reference/async.md:60–63` | The launch/cleanup example relies on direct q2 submission, active entries and indexed cache state rather than durable identity and settlement. |
| S02–S04, B14 | `docs/mkdocs/reference/async.md:127–137,171–178,297`; `docs/mkdocs/reference/config_options.md:125–133`; `docs/mkdocs/guides/bulk_edit_async.md:18,53–54,193–197` | Cache stores coordination, old TTLs and cleanup intervals are effective, and eviction/culling threaten ownership. Preserve valid progress cache and terminal-result descriptions. |
| C03 | `docs/mkdocs/reference/async.md:266`; `docs/mkdocs/reference/config_options.md:133` | Scheduling is described using the retired cleanup interval. |
| B11 | `docs/mkdocs/reference/async.md:253` | Automatic business retries are said to be unavailable in all cases. |
| C06 | `docs/mkdocs/guides/bulk_edit_async.md:154` | Indefinite polling troubleshooting overlooks the uncertainty timer and manual refresh. |
| B06, B07, T02–T03 | `docs/mkdocs/guides/async_manager.md:80–123`; `docs/mkdocs/reference/mgmt_commands.md:380–382` | Custom polling and copied outcome examples need the identity/access and shared handler contract. The legacy fragments themselves remain addressable. |
| A10, B13 | `docs/mkdocs/guides/async_dashboard.md:127` | The custom cleanup hook omits its idempotency and retry obligations. |

| S01–S02, B02 | `README.md:22,37`; `docs/mkdocs/index.md:51`; `docs/mkdocs/guides/async_manager.md:3,28` | Descriptions and the local example omit the database coordination and progress-cache distinction. |
| B02 | `docs/mkdocs/reference/config_options.md:18`; `docs/mkdocs/guides/bulk_edit_async.md:185` | The toggle governs optional preflight checking, while database admission enforces reservations independently. |
| C01, B10, B13 | `docs/mkdocs/reference/mgmt_commands.md:555–569` | Cleanup semantics and example counters are stale; distinguish normal reconciliation from an audited override. |
| B19 | `docs/mkdocs/guides/advanced/persistence_hooks_sync.md` | The custom bulk hook guidance omits the cooperating-view flag and its guard contract. |
| A16 | `docs/mkdocs/guides/bulk_edit_async.md:32` | The cache probe remains optional validation and does not establish database coordination readiness. |

Source review used the tag/candidate file inventories and targeted per-surface diffs. Documentation searches included complete matches for cache ownership and retired settings, method and import names, polling, q2 installation, recovery and SQLite. No tests were run.

## Maintainer note — coordinator API classification

Scope covers candidate-defined public names, including top-level constants and public methods on coordinator classes. The canonical root re-export is listed explicitly. Imported third-party names, private names, and generated Django migration classes do not define coordinator API. Django-discovered command and check identifiers are documented at the CLI and settings surfaces; Python registration helpers remain internal.

Recommended boundary: support read-side TaskIdentity and ExecutionRef, not identity serialization as an application contract. Keep executor, TaskCall, ManagerSpec, complete and direct progress-key mutation internal. Keep explicit manager reconstruction hooks supported so custom coordinator subclasses can survive worker reconstruction. RelationshipGuard is supported for cooperating ordinary writes on the agreed alias/namespace; batch collection and lower-level reservation helpers remain internal.

### Supported

- `config.CoordinatorConfig` — Declare the database alias, namespace, and progress settings.
- `context.TaskContext` — Read current worker context from get_current_task.
- `context.check_task_ownership` — Check retained ownership before cooperative worker effects.
- `context.get_current_task` — Retrieve the context supplied to the worker.
- `context.register_descendant_conflicts` — Register permitted related resources within the managed boundary.
- `context.skip_nested_async` — Detect existing worker context to avoid recursively queueing work.
- `database_resources.ResourceContention` — Catch a reservation or locking refusal from a cooperating ordinary write.
- `exceptions.AsyncConfigurationError` — Catch or diagnose a configuration, reservation, or submission failure at the application boundary.
- `exceptions.AsyncDisabledError` — Catch or diagnose a configuration, reservation, or submission failure at the application boundary.
- `exceptions.DescendantConflictError` — Catch or diagnose a configuration, reservation, or submission failure at the application boundary.
- `exceptions.ReservationError` — Catch or diagnose a configuration, reservation, or submission failure at the application boundary.
- `exceptions.SubmissionError` — Catch or diagnose a configuration, reservation, or submission failure at the application boundary.
- `exceptions.SubmissionRejected` — Catch or diagnose a configuration, reservation, or submission failure at the application boundary.
- `exceptions.SubmissionUncertain` — Catch or diagnose a configuration, reservation, or submission failure at the application boundary.
- `management.commands.list_unresolved_executions.Command` — Inspect retained unresolved execution identities and resources through the Django command.
- `manager.TaskCoordinator` — Construct a namespace-specific coordinator; use the package-root import.
- `manager.TaskCoordinator.async_task_lifecycle` — Implement application-owned lifecycle processing.
- `manager.TaskCoordinator.check_conflict` — Inspect reservations without acquiring them.
- `manager.TaskCoordinator.cleanup_completed_tasks` — Run periodic or manual recovery for the manager namespace.
- `manager.TaskCoordinator.cleanup_dashboard_data` — Implement idempotent application-owned cleanup.
- `manager.TaskCoordinator.export_manager_config` — Export application constructor configuration for worker reconstruction.
- `manager.TaskCoordinator.force_cleanup_task` — Request audited recovery intervention.
- `manager.TaskCoordinator.generate_task_name` — Generate a fresh task key.
- `manager.TaskCoordinator.get_coordination_config` — Inspect effective namespace and coordination settings.
- `manager.TaskCoordinator.get_progress` — Read live progress for the matching job.
- `manager.TaskCoordinator.get_task_identity` — Resolve identity for host access decisions.
- `manager.TaskCoordinator.get_task_observation` — Read status, live progress and published result details.
- `manager.TaskCoordinator.get_task_status` — Read the public status projection.
- `manager.TaskCoordinator.get_task_status_nowait` — Read task status without waiting for completion.
- `manager.TaskCoordinator.handle_task_completion` — Extend application completion reporting.
- `manager.TaskCoordinator.is_task_complete` — Check whether an observation is terminal.
- `manager.TaskCoordinator.launch` — Launch an importable task with explicit reservations and replay policy.
- `manager.TaskCoordinator.prepare_manager_config` — Adapt application configuration for a reconstructed manager.
- `manager.TaskCoordinator.reconstruct_task_manager` — Recover the originating manager when a host handles a retained execution.
- `manager.TaskCoordinator.request_task_stop` — Request Stop for a supported PowerCRUD identity; ordinary standalone launch cannot use it.
- `manager.TaskCoordinator.update_progress` — Publish live worker progress.
- `manager.TaskCoordinator.validate_async_cache` — Explicitly probe the live progress cache.
- `manager.TaskCoordinator.validate_async_configuration` — Validate the effective launch setup.
- `manager.TaskCoordinator.validate_async_qcluster` — Explicitly probe q2 connectivity.
- `manager.TaskCoordinator.validate_async_system` — Check whether the asynchronous system is ready.
- `relationships.RelationshipGuard` — Make ordinary writes cooperate with the coordinator inside atomic.
- `relationships.RelationshipGuard.delete` — Delete through the verified guarded Collector.
- `relationships.RelationshipGuard.lock` — Acquire matching resource guards before ordinary writes in the selected transaction.
- `relationships.RelationshipGuard.protect_changes` — Guard changed foreign keys and many-to-many targets before ordinary writes.
- `task_coordinator.TaskCoordinator` — Use this root import for standalone setup, launch and recovery.
- `tracking.AsyncDashboardConfig` — Configure the optional model-backed history integration.
- `tracking.ModelTrackingAsyncManager` — Use the ready-made model-backed manager with an application record model.
- `tracking.ModelTrackingMixin` — Extend a manager with application-owned history.
- `tracking.ModelTrackingMixin.async_task_lifecycle` — Extend tracked lifecycle handling.
- `tracking.ModelTrackingMixin.export_manager_config` — Preserve history configuration across worker reconstruction.
- `tracking.ModelTrackingMixin.format_affected` — Adapt affected objects for history storage.
- `tracking.ModelTrackingMixin.format_payload` — Adapt the lifecycle payload for history storage.
- `tracking.ModelTrackingMixin.format_user` — Adapt the requesting-user value for history storage.
- `tracking.ModelTrackingMixin.get_record_model_path` — Select the application history model.
- `tracking.ModelTrackingMixin.prepare_manager_config` — Reconstruct history configuration.
- `types.BusinessOutcome` — Return a structured business result.
- `types.ExecutionRef` — Read the execution reference exposed by TaskIdentity.
- `types.TaskIdentity` — Inspect the identity supplied to host authorization and observation hooks.
- `write_protection.check_write_checkpoint` — Check ownership at safe points inside a managed write.

### Legacy

- `manager.TaskCoordinator.cleanup_active_tasks` — Use cleanup_completed_tasks for the recovery summary.
- `manager.TaskCoordinator.get_task_status_cache_only` — Use get_task_status or get_task_observation; neither promises cache-only reads.
- `manager.TaskCoordinator.is_task_complete_cache_only` — Use is_task_complete or get_task_observation.

### Internal

- `apps.CoordinatorConfig` — Register coordinator q2 signals without loading PowerCRUD integration. Part of Django app initialization, with no application call required.
- `apps.CoordinatorConfig.ready` — Register configuration checks and connect signals when q2 is installed. Part of Django app initialization, with no application call required.
- `checks.check_coordinator_database` — Report invalid or unverified opt-in database settings without querying the schema. Part of Django check registration or validation, with no application call required.
- `checks.validate_database_capabilities` — Require fail-fast row locking and the backend's Read Committed configuration. Part of Django check registration or validation, with no application call required.
- `checks.validate_database_features` — Check row locks on the live backend. Part of Django check registration or validation, with no application call required.
- `checks.validate_database_settings` — Validate isolation without accessing the database. Part of Django check registration or validation, with no application call required.
- `config.CoordinatorConfig.from_snapshot` — Recreate configuration from a version-1 snapshot. Part of configuration normalization, with no application call required.
- `config.CoordinatorConfig.resolved_key_prefixes` — Return the effective resource and progress key prefixes. Part of configuration normalization, with no application call required.
- `config.CoordinatorConfig.to_snapshot` — Return a versioned primitive mapping for worker reconstruction. Part of configuration normalization, with no application call required.
- `config.DATABASE_TIMING_DEFAULTS` — Module constant used by this implementation. Part of configuration normalization, with no application call required.
- `config.DEFAULT_COORDINATOR_CONFIG` — Module constant used by this implementation. Part of configuration normalization, with no application call required.
- `config.database_timing` — Resolve database timing overrides and validate the resulting policy. Part of configuration normalization, with no application call required.
- `config.is_orm_route` — Recognize q2's built-in ORM route in broker precedence order. Part of configuration normalization, with no application call required.
- `config.q2_cluster_for_queue` — Resolve the effective worker settings for a named q2 queue. Part of configuration normalization, with no application call required.
- `config.validate_orm_timing` — Keep q2 redelivery and attempt limits compatible with coordinator claims. Part of configuration normalization, with no application call required.
- `context.bind_task_context` — Set task context and return its reset token for signal-managed scopes. Part of worker context wiring, with no application call required.
- `context.reset_task_context` — Restore the context that was active before task execution. Part of worker context wiring, with no application call required.
- `context.task_context` — Context manager to set the current async task metadata. Part of worker context wiring, with no application call required.
- `database_execution.CompletionLockBusy` — Another transaction is holding the completion execution row. Part of execution and attempt protocol, with no application call required.
- `database_execution.DatabaseLeaseReservations` — Connect the existing renewal loop to exact database ownership. Part of execution and attempt protocol, with no application call required.
- `database_execution.DatabaseLeaseReservations.owns` — Read exact current attempt and ownership without acquiring locks. Part of execution and attempt protocol, with no application call required.
- `database_execution.DatabaseLeaseReservations.renew` — Renew the matching execution and attempt. Part of execution and attempt protocol, with no application call required.
- `database_execution.StopRequested` — An exact Stop request interrupted the guarded operation. Part of execution and attempt protocol, with no application call required.
- `database_execution.admit_outcome` — Admit one outcome, including matching proof after unresolved closure. Part of execution and attempt protocol, with no application call required.
- `database_execution.attempt_outcome_settled` — Accept worker end evidence or equivalent durable recovery proof. Part of execution and attempt protocol, with no application call required.
- `database_execution.check_attempt` — Verify admission, ownership and Stop on the writer's own connection. Part of execution and attempt protocol, with no application call required.
- `database_execution.claim_execution` — Admit one attempt against current state, deadlines and ownership. Part of execution and attempt protocol, with no application call required.
- `database_execution.close_execution_admission` — Close admission while retaining ownership of any claimed execution. Part of execution and attempt protocol, with no application call required.
- `database_execution.create_attempt` — Create an attempt and gate while the caller holds the execution lock. Part of execution and attempt protocol, with no application call required.
- `database_execution.expire_queued_execution` — Close only an expired zero-claim execution and release exact ownership. Part of execution and attempt protocol, with no application call required.
- `database_execution.guarded_attempt` — Apply the full entry and final checks around covered mutations. Part of execution and attempt protocol, with no application call required.
- `database_execution.guarded_write` — Commit covered mutations and the attempt marker in the same transaction. Part of execution and attempt protocol, with no application call required.
- `database_execution.lock_completion_execution` — Distinguish a NOWAIT collision from other database failures. Part of execution and attempt protocol, with no application call required.
- `database_execution.observe_retry` — Open the retry window only for a monitor-observed, fenced failure. Part of execution and attempt protocol, with no application call required.
- `database_execution.prepare_execution` — Persist identity and ownership before making a delivery visible. Part of execution and attempt protocol, with no application call required.
- `database_execution.read_execution_evidence` — Read the current execution and attempt for display without mutating either. Part of execution and attempt protocol, with no application call required.
- `database_execution.read_execution_identity` — Load trusted identity without observing a replica or changing state. Part of execution and attempt protocol, with no application call required.
- `database_execution.reconcile_gate` — Fence the attempt and persist the caller's decision in one transaction. Part of execution and attempt protocol, with no application call required.
- `database_execution.record_attempt_end` — Record that the matching callable returned or completed exception handling. Part of execution and attempt protocol, with no application call required.
- `database_execution.record_submission_issue` — Settle only the exact pending submission or still-unclaimed execution. Part of execution and attempt protocol, with no application call required.
- `database_execution.recover_expired_attempt` — Record covered effects after fencing an expired current attempt. Part of execution and attempt protocol, with no application call required.
- `database_execution.recovery_settled_at` — Return the verified recovery timestamp for a covered, fenced attempt. Part of execution and attempt protocol, with no application call required.
- `database_execution.release_fenced_execution` — Release exact ownership after covered commit or an audited guarded override. Part of execution and attempt protocol, with no application call required.
- `database_execution.renew_attempt` — Renew an unexpired lease only for the current exact owner. Part of execution and attempt protocol, with no application call required.
- `database_execution.request_stop` — Order an exact-target Stop against first claim and retry admission. Part of execution and attempt protocol, with no application call required.
- `database_execution.reserve_pending_access` — Serialize preparation against other submissions for the same scoped key. Part of execution and attempt protocol, with no application call required.
- `database_execution.settle_submission` — Record the publisher's disposition independently of worker admission. Part of execution and attempt protocol, with no application call required.
- `database_execution.track_unresolved_attempt` — Start or close recovery for a matching attempt without taking its write gate. Part of execution and attempt protocol, with no application call required.
- `database_execution.update_outcome_obligation` — Change one obligation without overwriting another or touching a newer attempt. Part of execution and attempt protocol, with no application call required.
- `database_execution.validate_database_alias` — Check the deployment's single writable alias and installed schema. Part of execution and attempt protocol, with no application call required.
- `database_resources.RESOURCE_STATEMENT_BINDS` — Module constant used by this implementation. Part of reservation persistence, with no application call required.
- `database_resources.initialize_for_write` — Initialize missing rows independently of an already open application transaction. Part of reservation persistence, with no application call required.
- `database_resources.initialize_resources` — Create stable unowned rows in an independent outer transaction. Part of reservation persistence, with no application call required.
- `database_resources.lock_resources` — Lock existing resource rows for the remainder of the caller's transaction. Part of reservation persistence, with no application call required.
- `database_resources.ordinary_write` — Hold the shared resource locks from before loading through mutation. Part of reservation persistence, with no application call required.
- `database_resources.release_resources` — Clear ownership only when every row matches the expected generation. Part of reservation persistence, with no application call required.
- `database_resources.reserve_resources` — Assign a common ownership generation after checking the full set. Part of reservation persistence, with no application call required.
- `database_resources.resource_key` — Encode the scoped model and primary key without delimiter ambiguity. Part of reservation persistence, with no application call required.
- `database_resources.resource_key_batches` — Yield resource keys in lock order within the statement bind budget. Part of reservation persistence, with no application call required.
- `lease.WorkerLease` — Renew a reservation while the callable holds the current attempt token. Part of worker lease enforcement, with no application call required.
- `lease.WorkerLease.check` — Pause through uncertain renewal and fail when ownership cannot be verified. Part of worker lease enforcement, with no application call required.
- `lease.WorkerLease.close` — Ask the renewal thread to stop before the attempt is marked stopped. Part of worker lease enforcement, with no application call required.
- `lease.WorkerLease.reject_ownership` — Mark definitive loss using the normal lease failure classification. Part of worker lease enforcement, with no application call required.
- `lease.WorkerLease.wait_for_checkpoint` — Wait for local lease confirmation before the writer checks the database. Part of worker lease enforcement, with no application call required.
- `lifecycle.request_stop` — Decide stop acceptance on the same revision used for admission. Part of internal lifecycle decisions, with no application call required.
- `lifecycle.retry_admission_open` — A stop or confirmed commit closes replay regardless of executor policy. Part of internal lifecycle decisions, with no application call required.
- `lifecycle.retry_permitted` — Admit replay only with rollback evidence or explicit replay coverage. Part of internal lifecycle decisions, with no application call required.
- `lifecycle.rollback_reason` — Describe rollback without claiming anything about effects outside the guard. Part of internal lifecycle decisions, with no application call required.
- `lifecycle.safely_ended` — Read matching, positive evidence that the current attempt has ended. Part of internal lifecycle decisions, with no application call required.
- `lifecycle.stop_status` — Read stop-related display state from lifecycle and transaction evidence. Part of internal lifecycle decisions, with no application call required.
- `lifecycle.stop_target` — Return an actionable target, with an empty attempt for first claim. Part of internal lifecycle decisions, with no application call required.
- `lifecycle.unclaimed` — Require a matching zero-claim record before reporting never started. Part of internal lifecycle decisions, with no application call required.
- `management.commands.list_unresolved_executions.Command.add_arguments` — Allow an optional coordinator namespace filter. Part of management command implementation, with no application call required.
- `management.commands.list_unresolved_executions.Command.handle` — Read recovery evidence without changing admission or ownership. Part of management command implementation, with no application call required.
- `manager.TaskCoordinator.STATUSES` — Choices for async task statuses. Part of manager implementation plumbing, with no application call required.
- `manager.TaskCoordinator.complete` — Consumes the internal completion transport; extend handle_task_completion or async_task_lifecycle instead.
- `manager.TaskCoordinator.create_progress_key` — Initializes internal execution-scoped cache state; workers call update_progress.
- `manager.TaskCoordinator.executor` — Injects a transport adapter for implementation/testing; application code uses launch and q2 settings.
- `manager.TaskCoordinator.get_cache` — Return the configured Django cache instance. Part of manager implementation plumbing, with no application call required.
- `manager.TaskCoordinator.get_cache_name` — Return the cache alias to use for async features. Part of manager implementation plumbing, with no application call required.
- `manager.TaskCoordinator.get_manager_spec` — Builds the internal ManagerSpec used by reconstruction.
- `manager.TaskCoordinator.qcluster_settings` — Preserve legacy assignment while keeping the adapter authoritative. Part of manager implementation plumbing, with no application call required.
- `manager.TaskCoordinator.remove_progress_key` — Clears internal cache state during settlement; operators call cleanup_completed_tasks.
- `manager.TaskCoordinator.resolve_manager` — Resolve explicit manager metadata strictly; default only when absent. Part of manager implementation plumbing, with no application call required.
- `manager.TaskCoordinator.validate_guarded_callable` — Reject callables without an enforced database write path in this namespace. Part of manager implementation plumbing, with no application call required.
- `manager.log` — Module constant used by this implementation. Part of manager implementation plumbing, with no application call required.
- `models.Attempt` — Short-transaction controls and evidence for one successful claim. Part of database schema and persistence, with no application call required.
- `models.AttemptGate` — Long-transaction lock, commit marker and durable re-entry fence. Part of database schema and persistence, with no application call required.
- `models.CoordinationLock` — Seeded lock used to serialize first creation of resource rows. Part of database schema and persistence, with no application call required.
- `models.Execution` — Retained identity, admission and canonical outcome of a submission. Part of database schema and persistence, with no application call required.
- `models.Execution.Meta` — Keep the task handle unique within the coordinator scope. Part of database schema and persistence, with no application call required.
- `models.PendingAccess` — Trusted progress access while submission waits for request commit. Part of database schema and persistence, with no application call required.
- `models.PendingAccess.Meta` — Bind exactly one deferred launch to the scoped task key. Part of database schema and persistence, with no application call required.
- `models.Resource` — Stable resource lock and its current exact owner. Part of database schema and persistence, with no application call required.
- `q2.Q2Adapter` — Own q2 imports, option handling, result access, hooks, and probes. Part of q2 transport and receipt handling, with no application call required.
- `q2.Q2Adapter.cluster_settings` — Keep a legacy-assigned cluster mapping without changing Django settings. Part of q2 transport and receipt handling, with no application call required.
- `q2.Q2Adapter.completion_from_mapping` — Normalize a q2 worker mapping against its retained identity. Part of q2 transport and receipt handling, with no application call required.
- `q2.Q2Adapter.delete_database_progress_on_commit` — Delete optional progress after durable cleanup has committed. Part of q2 transport and receipt handling, with no application call required.
- `q2.Q2Adapter.dispatch_completion` — Dispatch completion only for the exact durable execution and attempt. Part of q2 transport and receipt handling, with no application call required.
- `q2.Q2Adapter.finalize_completion` — Apply only q2-backed finality evidence to normalized completion. Part of q2 transport and receipt handling, with no application call required.
- `q2.Q2Adapter.is_available` — Return false quietly when Django or q2 is unavailable or unready. Part of q2 transport and receipt handling, with no application call required.
- `q2.Q2Adapter.lookup` — Look up an execution by its q2 ID and recorded result route. Part of q2 transport and receipt handling, with no application call required.
- `q2.Q2Adapter.parse_task_kwargs` — Parse q2's dict or serialized kwargs using legacy parser order. Part of q2 transport and receipt handling, with no application call required.
- `q2.Q2Adapter.probe` — Run a q2 task/result probe; synchronous mode may execute it inline. Part of q2 transport and receipt handling, with no application call required.
- `q2.Q2Adapter.resume_database_completion` — Resume completion using the admitted outcome and retained manager. Part of q2 transport and receipt handling, with no application call required.
- `q2.Q2Adapter.run_database_cleanup_hooks` — Run required external cleanup and return the manager for cache deletion. Part of q2 transport and receipt handling, with no application call required.
- `q2.Q2Adapter.submit` — Submit the original callable and arguments directly to q2. Part of q2 transport and receipt handling, with no application call required.
- `q2.Q2Adapter.to_completion` — Translate a raw q2 task into plain completion data. Part of q2 transport and receipt handling, with no application call required.
- `q2.Q2Adapter.validate_configuration` — Validate q2 configuration and selected dependencies without probing. Part of q2 transport and receipt handling, with no application call required.
- `q2.async_task` — Call q2 submission through a narrow patchable lazy seam. Part of q2 transport and receipt handling, with no application call required.
- `q2.delete_cached` — Delete a q2 cached result through a narrow lazy seam. Part of q2 transport and receipt handling, with no application call required.
- `q2.fetch` — Call q2 fetch through a narrow patchable lazy seam. Part of q2 transport and receipt handling, with no application call required.
- `q2.fetch_cached` — Call q2 cached fetch through a narrow patchable lazy seam. Part of q2 transport and receipt handling, with no application call required.
- `q2.log` — Module constant used by this implementation. Part of q2 transport and receipt handling, with no application call required.
- `q2.register_signals` — Connect the q2 identity/context receivers once in each process. Part of q2 transport and receipt handling, with no application call required.
- `q2.replace_completion` — Return an immutable completion with selected normalized evidence. Part of q2 transport and receipt handling, with no application call required.
- `q2.task_completion_hook` — Internal q2 hook for jobs submitted through the coordinator API. Part of q2 transport and receipt handling, with no application call required.
- `q2.task_model` — Return the q2 Task model through a narrow lazy seam. Part of q2 transport and receipt handling, with no application call required.
- `reconstruction.bind_construction` — Bind explicit coordinator dependencies for a normal ``super()`` chain. Part of manager reconstruction machinery, with no application call required.
- `reconstruction.construct_manager` — Construct a configured manager under a scoped coordinator binding. Part of manager reconstruction machinery, with no application call required.
- `reconstruction.construction_scope` — Expose configuration to an existing application manager resolver. Part of manager reconstruction machinery, with no application call required.
- `reconstruction.current_binding` — Return the active construction scope, if any. Part of manager reconstruction machinery, with no application call required.
- `reconstruction.import_string` — Import and return a class from a dotted path. Part of manager reconstruction machinery, with no application call required.
- `reconstruction.reset_construction` — Restore the preceding construction scope. Part of manager reconstruction machinery, with no application call required.
- `relationships.RelationshipGuard.check_route` — Reject a write routed away from the guarded transaction. Part of relationship graph enforcement, with no application call required.
- `relationships.RelationshipGuard.protect_foreign_keys_batch` — Protect declared FK changes after the caller has locked all source resources. Part of relationship graph enforcement, with no application call required.
- `relationships.RelationshipGuard.protect_many_to_many_batch` — Protect shared forward M2M changes after the caller has locked all source rows. Part of relationship graph enforcement, with no application call required.
- `relationships.RelationshipGuard.rows` — Lock business rows without waiting and preserve the caller's transaction. Part of relationship graph enforcement, with no application call required.
- `retirement.marker` — Read the minimum permanent terminal observation for a scoped key. Part of receipt verification and retirement, with no application call required.
- `retirement.orm_queue` — Use the original writable ORM alias, independent of the recovery cluster. Part of receipt verification and retirement, with no application call required.
- `retirement.package_matches` — Check a broker package against the immutable scoped delivery identity. Part of receipt verification and retirement, with no application call required.
- `retirement.retire_execution` — Compact one exact execution atomically or return its deferral reason. Part of receipt verification and retirement, with no application call required.
- `state.attach_execution` — Build the complete identity after q2 assigns its execution reference. Part of retained identity and snapshots, with no application call required.
- `state.get_cleanup_identity` — Read an unretired identity even after its public result expires. Part of retained identity and snapshots, with no application call required.
- `state.get_identity` — Read identity retained by the coordinator database. Part of retained identity and snapshots, with no application call required.
- `state.terminal_snapshot` — Construct the bounded terminal observation without changing retained state. Part of retained identity and snapshots, with no application call required.
- `tracking.AsyncDashboardConfig.resolve_field` — Return configured field name or provided default. Part of history implementation, with no application call required.
- `tracking.FieldFormatter` — Module constant used by this implementation. Part of history implementation, with no application call required.
- `tracking.log` — Module constant used by this implementation. Part of history implementation, with no application call required.
- `types.Completion` — Internal delivery/completion payload consumed by complete.
- `types.ManagerSpec` — Internal reconstruction record; extensions use prepare_manager_config and export_manager_config.
- `types.ResultLookup` — Represent a successful result lookup, absence, or lookup failure. Part of transport and persistence representation, with no application call required.
- `types.TaskCall` — Internal launch envelope; callers supply arguments to launch instead.
- `types.TaskIdentity.from_mapping` — Validate and reconstruct a stored version-1 identity mapping. Part of transport and persistence representation, with no application call required.
- `types.TaskIdentity.to_mapping` — Return the versioned mapping stored in the selected cache. Part of transport and persistence representation, with no application call required.
- `types.bounded_business_payload` — Return bounded JSON display data, preserving classification and counts. Part of transport and persistence representation, with no application call required.
- `write_protection.bulk_write_transaction` — Internal managed transaction bridge used by built-in writers; ordinary apps use atomic with RelationshipGuard.
