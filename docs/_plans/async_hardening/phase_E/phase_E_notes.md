# Phase E — Planning notes

The [Phase E plan](phase_E_plan.md) follows the [overall checklist](../0_async_hardening-plan.md#phase-e--extract-and-verify-the-coordinator-package). Review 3.3 settled the package boundary and acceptance criteria. E1 records the extraction decisions and pre-move checks. Package and behaviour verification follow in E2–E4. [Review decisions](../review_post_D/review_decisions.md)

## Plan Phases

### Phase E1 — Confirm identity and compatibility

#### Package and support decisions

- Build the independent Hatchling project at `packages/django-task-coordinator/`, with distribution name `django-task-coordinator`, first local candidate `0.1.0` and standalone API `from task_coordinator import TaskCoordinator`. Use `task_coordinator` as the main Django app name and label.
- Keep WriteGuard opt-in through the separate app `task_coordinator.write_guard`, with label `task_coordinator_write_guard`, initial migration `0001_initial` and table `task_coordinator_write_guard_writeguard`. Use a fresh guard schema in disposable verification environments. The unreleased model, migration identity and API carry no public compatibility commitment.
- PowerCRUD's `async` extra depends on `django-task-coordinator>=0.1.0,<0.2`. Resolve it from the locally built artifacts in E3. Base PowerCRUD supports synchronous use with both optional distributions absent.
- Start with Python `>=3.12`, Django `>=5.2,<7` and django-q2 `>=1.11.1,<2`. Use the Python 3.12–3.14 and Django 5.2/6.1 selections in the existing CI matrix as compatibility targets, subject to dependency resolution. E3 also checks the newest resolvable q2 1.x. E4 repeats the Review 2 baseline on Python 3.15.2, Django 6.1.2 and q2 1.11.1. Record declared bounds and tested combinations separately. [PowerCRUD metadata](../../../../pyproject.toml) · [CI matrix](../../../../.github/workflows/run_tests.yml) · [Review 2 baseline](../review_post_D/review_2_baseline_results.md)

#### Pre-move checks

On 2 December 2026, the agent checked the source, configured app lists and app definitions, dependency declarations and checked-in lockfiles at `161aecc3`. No conflicting distribution entry, import package or Django label was found. The existing standalone test configuration registers `powercrud._coordinator.apps.CoordinatorConfig` with label `powercrud_coordinator`. The old opt-in guard app is `powercrud.contrib.async_write_protection`, with module-derived label `async_write_protection`, migration `0001_initial` and default table `async_write_protection_writeguard`.

The agent used automated read-only probes for Python import resolution (`importlib.util.find_spec`) and normalized installed distribution names (`importlib.metadata`).

| Local environment | Django / django-q2 | `task_coordinator` and `task_coordinator_write_guard` import origins | `django-task-coordinator` metadata |
| --- | --- | --- | --- |
| Repository `.venv`, Python 3.15.2 | Django 6.1.2 / absent | Both absent | Absent |
| uv-managed Python 3.12.12 | Both absent | Both absent | Absent |
| uv-managed Python 3.14.8 | Both absent | Both absent | Absent |
| uv-managed Python 3.15.2 | Both absent | Both absent | Absent |

The repo-local `src/tests/test.sqlite3` was empty and had no guard table or migration history. CI and Compose runtime environments, other databases, deployed settings, queues and cache contents were outside this inspection. The inventory below uses source and repository fixtures for those formats. E3 checks the installed module origins and app labels. Phase H checks deployment-specific schedules and state before the drained cutover.

#### Persisted identifiers and compatibility

| Area | Writer and reader today | Disposition and verification |
| --- | --- | --- |
| Queue and result paths | Managed submissions write `powercrud._coordinator.q2.task_completion_hook` into q2 options. Direct submissions default to `powercrud.async_hooks.task_completion_hook`. q2 delivers callables under `powercrud.tasks` and resolves hooks. | Keep the public paths. Forward the old internal hook to the extracted implementation. New managed submissions use the extracted hook. E3 exercises real delivery. E4 resolves the old callable and hook strings using installed PowerCRUD. |
| Schedules and commands | q2 schedules can refer to `powercrud.schedules.cleanup_async_artifacts`. Operators can invoke `pcrud_cleanup_async`. Both use the PowerCRUD manager. | Keep both entry points. E4 exercises the existing schedule and command checks. Pause and resume schedules that launch coordinated jobs as part of the Phase H rehearsal. |
| Manager identity and configuration | The manager records its dotted class path and Python config in the version-1 identity. Reconstruction reads the snapshot or uses the fallback `powercrud._coordinator.manager.AsyncManager`. Qualified names can also occur in pickled config or payloads. | Keep public manager and user-defined class paths. Provide a PowerCRUD shim for the stored private manager path and keep the fallback inside the standalone package. Preserve other old qualified names where repository fixtures or retained-state inspection establish a reader. E4 loads a representative pre-move identity and checks compatibility with installed packages. An unknown persisted path with no reader blocks the affected move until mapped. |
| Coordination state | Configuration supplies aliases, namespaces and prefixes. State, reservations and progress code read the same keys they write, including `powercrud:async:task:<task_key>`, `powercrud:async:task-index:v1`, active registry `:v2`, conflicts and progress. Retained state includes terminal, dispatch, unresolved, submission, started and retired records. | Keep PowerCRUD's default `powercrud` namespace, configured aliases and prefixes, key layout, version-1 snapshots and record formats. Preserve task keys, execution and attempt IDs, and resource identities. Default fresh standalone configuration to `task_coordinator`. E2 compares snapshot and key behaviour. E4 exercises representative retained reads and repeats the backend baseline. |
| Application and guard records | PowerCRUD tracking writes and reads the application's task record by task name. Reservations and WriteGuard use model labels and primary keys as resource inputs. Guard rows record the owning attempt. | Keep consumer tables, tracked task keys and model/resource identity rules. Move the opt-in guard schema to its new identity. E3 checks fresh migrations in disposable settings. E4 repeats guard rollback and handover. |
| Settings and routes | PowerCRUD translates `POWERCRUD_SETTINGS` and exposes `AsyncManager`, `powercrud:async_progress` and the bare name `powercrud_async_progress`. The progress view uses HTTP 286 to stop HTMX polling. | Keep public imports, hooks, settings, route names, paths and polling responses. E3 exercises the consumer flow and E4 asserts the legacy entry points against the installed artifacts. |
| Worker startup | The existing coordinator test app and PowerCRUD each register q2 signals through Django app startup. | Keep both startup routes effective. E2 verifies that loading both apps still gives one effective receiver per q2 signal. |

Preserve public compatibility through the first PowerCRUD release using the extracted package and at least one subsequent PowerCRUD minor release. Announce removals in a breaking release. Paths used only by drained jobs can transition after the drain. Phase H rehearses that cutover and owns publication. The user approved the E1 compatibility rules before extraction. [Review decisions](../review_post_D/review_decisions.md#phase-e-acceptance) · [Q9 compatibility decision](../phase_A/phase_A_notes.md#questions-to-settle-together)

### Phase E2 — Move the coordinator and preserve behaviour

The coordinator now owns reusable configuration, q2 transport, task context and reconstruction, reservation and lease behaviour, guarded writes, lifecycle, progress data and reconciliation. The opt-in guard migration owns its new app and table identity. PowerCRUD keeps its CRUD workers, dashboard integration, settings translation, cleanup entry points and HTTP/HTMX progress response.

PowerCRUD owns `POWERCRUD_SETTINGS` validation and its public `CoordinatorConfig` retains legacy namespace defaults. The standalone package uses explicit configuration, its own completion hook and Python progress observations. PowerCRUD keeps forwarding modules for the old hook and manager paths and for serialized configuration, tracking and outcome types. The old `BusinessOutcome` type is relevant to q2 result deserialization because PowerCRUD workers returned it. PowerCRUD's progress response retains the same routes and status codes. [Technical audit](../review_post_D/review_1_audit_results.md#progress-authorisation-and-package-boundary)

Keep the existing cache-era mechanisms, enablement and recovery semantics. Preserve the in-transaction ownership check and rollback when ownership is lost, plus the optional guard's serialization of cooperating writers through commit. Retain the single database alias requirement for guarded descendants. Review 1 observed culling and rollback before the final check. The Phase C handover test covers the later interval between that check and commit. Carry both forms of protection forward. [Audit results](../review_post_D/review_1_audit_results.md#review-12--cache-culling-and-guarded-writes) · [C5 evidence](../phase_C/phase_C_notes.md#c5-protect-shared-registries-and-resource-ownership)

#### Test relocation

| Before E2 | After E2 and assertion changes |
| --- | --- |
| Reusable tests, settings, fixtures and workers under `src/coordinator_tests/` | Same filenames and selectors under `packages/django-task-coordinator/tests/coordinator_tests/`, except as listed below. Keep the `coordinator_tests` module name for child workers. |
| `test_lifecycle.py::TestProgressPolling` and `test_factories.py::TestCoordinationFactories::test_progress_endpoint_factory_selects_cache_and_namespace` | `src/tests/test_async_polling.py`, with `TestProgressPolling` selectors unchanged and `TestProgressFactory` owning the factory case. Terminal polling uses a synchronous q2 execution. The relocated child-worker lifecycle test checks the same pending, running and terminal observations via Python. |
| Standalone configuration assertions mentioning `POWERCRUD_SETTINGS` or the default `powercrud` namespace | Standalone validation verifies that absent or malformed PowerCRUD settings have no effect and uses the new namespace and error guidance. `src/tests/test_async_compatibility.py` checks the consumer's malformed-settings error, retained identity and cache namespace. |
| `test_runtests.py` and `test_coverage_artifacts.py` in the coordinator test tree | Same filenames in `src/tests/`, with focused runner paths and coverage expectations updated for the move. |
| PowerCRUD guard and lifecycle tests in `src/tests/test_c5_bulk_reservations.py` | Selectors stay in place and use the extracted guard model, transaction helpers and coordinator. |

The shared `uv.lock` was regenerated in Compose. `uv lock --check` passes from both the root and the coordinator directory. The container dependency layer and the CI Django 6.1 local-project install both resolved in uv dry runs. Renovate's enabled `pep621` manager already matches both manifests. Its upstream uv processor skips workspace-sourced dependencies and locates a parent lockfile for member updates. This was checked against upstream source. GitHub Actions and the hosted Renovate bot were outside the local verification. [Renovate uv processor](https://github.com/renovatebot/renovate/blob/main/lib/modules/manager/pep621/processors/uv.ts)

#### Source verification

The implementing agent ran the suites sequentially in dev Compose with Python 3.15.2, Django 6.1.2, django-q2 1.11.1 and django-redis 7.0.0. `./runtests --pytest --suite all` completed all server selections and combined coverage.

| Automated check | Result |
| --- | --- |
| PowerCRUD normal server selection | 1,193 passed, 24 skipped, 115 deselected, 12 warnings. |
| PowerCRUD minimal settings | 5 passed, 2 skipped. The dependency-absence cases require the explicit environments below. |
| PowerCRUD Bootstrap server selection | 32 passed. |
| Coordinator suite | 160 passed, including the isolated q2 worker scenarios and the independent Python progress observations. |
| PowerCRUD minimal settings with `POWERCRUD_TEST_BLOCK_ASYNC_IMPORTS=1` | 6 passed, 1 skipped. The routed synchronous save succeeded and explicit async use reported the missing coordinator. The missing-q2 metadata case was reserved for its own environment. |
| PowerCRUD minimal settings in an isolated interpreter without django-q2 | 6 passed, 1 skipped. The tests proved that `django_q` was unimportable and that its distribution metadata was absent. The coordinator remained available from source. Synchronous save succeeded and explicit launch reported the missing q2 dependency before creating task state. |
| Focused compatibility and configuration reruns | 41 PowerCRUD compatibility and polling tests passed. All 10 standalone configuration tests passed, including the final settings-boundary assertions. |
| Focused `src/tests/test_c5_bulk_reservations.py` | 8 passed with zero skips, including PostgreSQL guarded rollback and handover, default and routed write databases, and the DatabaseCache and Redis cases. |
| Optional WriteGuard migration | The standalone app applied and recorded `0001_initial` and created `task_coordinator_write_guard_writeguard` in a disposable database on the Compose PostgreSQL server. The disposable database was removed after the check. An earlier in-memory SQLite smoke check also created the table. |

These runs exercised source and workspace wiring. Clean artifact installation, the standalone runnable example, installed consumer walkthrough and recorded Review 2 replay remain E3–E4 acceptance. Issue 13 stays open.

### Phase E3 — Verify the installed products

The agent verified both archive formats through non-editable installations and ran all scenarios sequentially on disposable PostgreSQL databases in dev Compose. The isolated harness copied sample and test fixtures from the build revision. Product code and assets resolved from the installed archives.

#### Artifact build and install evidence

Generated assets were verified against the Vite manifest and committed at `4b88ee99`. The first clean PowerCRUD sdist install with uv failed during workspace discovery. The archive retained an explicit coordinator workspace member and included its README through a recursive Hatch include pattern, while omitting its project manifest. Commit `f247163a` limits the README match to the archive root and uses a workspace member glob, which can match zero projects when uv opens the sdist independently. `uv lock --check` confirmed the workspace dependency resolution was unchanged.

The agent built from `git archive f247163a` in the dev Compose container using `uv build --no-sources --all-packages --out-dir <artifact-dir>` with uv 0.13.8. Python was 3.15.2, Django 6.1.2 and django-q2 1.11.1. The agent inspected ZIP and tar inventories and distribution metadata, including the optional dependency markers, the migration, the PowerCRUD templates and every Vite manifest reference.

| Artifact | SHA-256 |
| --- | --- |
| `django_powercrud-0.9.18-py3-none-any.whl` | `3fb5d4660424f00864295df6d04694499387f21608ca116c2257b5af22b644fa` |
| `django_powercrud-0.9.18.tar.gz` | `6a97887c3010def9b83f2fb53933fca714b8ff4146aa0af420141b8d305a6f3c` |
| `django_task_coordinator-0.1.0-py3-none-any.whl` | `0a796905dc2b502b94d03a38838bbf903cd40e89e3798d335a0bcfb83c42234c` |
| `django_task_coordinator-0.1.0.tar.gz` | `285e07ab50159055aa5326f2a5b4ba3f028fce86be8db374d49a0c3bc1323b67` |

The agent exported fixture dependencies with `uv export --locked --no-default-groups --no-emit-workspace`, omitting django-q2 from the synchronous export. Six fresh environments were made with `uv venv`. The agent installed with `uv pip install --python <venv-python>` using archive paths. Async consumer installs used `django-powercrud[async] @ file://<powercrud-archive>` with the coordinator archive supplied explicitly. All six environments passed `uv pip check`. Their launchers and child processes ran from temporary directories with `PYTHONPATH` unset and resolved the products from `<venv>/lib/python3.15/site-packages/{powercrud,task_coordinator}/__init__.py` as applicable. Each installed product's `direct_url.json` pointed to its corresponding local archive with no editable install. The refreshed q2 resolver probe found no upgrade within `>=1.11.1,<2` under the test environment.

#### Runtime results

| Check | Wheel | Source distribution | Observed outcome |
| --- | --- | --- | --- |
| Standalone coordinator | Passed | Passed | PowerCRUD metadata and import absent. The WriteGuard migration created its table on PostgreSQL. A separate `qcluster` delivered the job submitted through `TaskCoordinator`. The launcher observed pending status, live progress, terminal success, cleanup and reservation reuse. |
| PowerCRUD with `async`, DaisyUI | Passed | Passed | Chromium loaded packaged CSS and submitted the actual Books form. The ORM queue carried the public PowerCRUD completion hook. A separate `qcluster` processed the job. The browser saw live progress and HTTP 286, PostgreSQL showed four persisted updates, the dashboard showed four processed records, and reservations were released. |
| PowerCRUD with `async`, Bootstrap 5 | Passed | Passed | The same browser walkthrough and worker checks passed using the Bootstrap settings and packaged Bootstrap CSS. |
| Base PowerCRUD | Passed | Passed | Coordinator and django-q2 metadata and imports absent. The routed edit returned GET 200 and POST 302 and persisted the new author name. Explicit async use reported the installation hint with no retained task identity. |

The runtime harness used the existing standalone checkpoint worker and the minimal routed edit pattern. For the consumer flow it started Django's `runserver --noreload` and a separate `qcluster` from the same virtual environment. Playwright drove the form submission and polling. The agent verified that the disposable databases and test processes were removed after the runs. The run directories, launcher output and worker logs are under `/tmp/powercrud-e3-Y8eamB/` in the dev Django container. To replay there, run `bash /tmp/powercrud-e3-Y8eamB/run.sh /tmp/powercrud-e3-Y8eamB <wheel|sdist> <standalone|async|sync> [daisyui|bootstrap5]`. E4 owns the reusable standalone example and issue 13 closure.

### Phase E4 — Repeat the baseline and close issue 13

The agent replayed the [Review 2 baseline](../review_post_D/review_2_baseline_results.md#review-22--commands-to-repeat-after-extraction) in dev Compose at `c8a781b7`. The five PowerCRUD cases ran first through `./runtests --pytest --suite powercrud` using the three original test nodes in `src/tests/test_c5_bulk_reservations.py`. The coordinator case ran second through `./runtests --pytest --suite coordinator`, using the same test name at its new path under `packages/django-task-coordinator/tests/coordinator_tests/`. Both selections used `PYTEST_ADDOPTS="--no-cov -v -rs --tb=short"` and left `C5_REDIS_URL` unset.

| Test selector | Application database | Coordination and observed result |
| --- | --- | --- |
| `test_sustained_lease_renewal_failure_prevents_stale_bulk_writes[database]` | PostgreSQL | DatabaseCache on the test database. Stale write rolled back after injected renewal failure. Passed. |
| Same selector `[redis]` | PostgreSQL | Redis. Stale write rolled back after injected renewal failure. Passed. |
| `test_force_close_and_terminal_admission_are_ordered_on_supported_backends[database]` | PostgreSQL | DatabaseCache on the test database. Force-close, terminal admission and expiry ordering held. Passed. |
| Same selector `[redis]` | PostgreSQL | Redis. Force-close, terminal admission and expiry ordering held. Passed. |
| `test_optional_guard_and_bulk_write_share_transaction` | PostgreSQL | WriteGuard on the application database. Rollback and cooperating-writer handover between connections held under controlled lease checks. Passed. |
| `test_c5_processes.py::test_competing_launches_preserve_unrelated_membership[redis]` | Coordinator suite SQLite | Redis. Competing processes preserved unrelated active registry membership. Passed. |

**Six passed, zero skips.** PowerCRUD passed five in 13.24 seconds and the coordinator passed one in 2.89 seconds. Python 3.15.2, Django 6.1.2, django-q2 1.11.1 and django-redis 7.0.0 matched Review 2. The database services were PostgreSQL 16.15 and Redis 7.4.11. The Redis cases used port 6379, logical DB 15 and isolated namespaces. The observed behaviour matched Review 2. Live worker evidence is recorded in the E3 runtime results and the example run below.

#### Installed compatibility

The agent created a fresh virtual environment outside the checkout, installed the verified E3 wheels and copied the fixture apps and test modules. Both product imports resolved under the environment's `site-packages`. A temporary settings module kept the test database separate and resolved assets from installed PowerCRUD. The agent ran the copied `runtests --pytest --suite powercrud` with `test_async_compatibility.py`, `test_async_polling.py` and `test_powercrud_tasks_and_utils.py`. **57 passed, zero skips**, with four expected trailing-UUID deprecation warnings.

The run covered the legacy public imports, PowerCRUD settings and default cache namespace, custom manager reconstruction, completion hook, scheduled cleanup, URLs and HTTP 286. It reconstructed a version-1 identity under its original cache key, resolved the old manager, hook and pickled `BusinessOutcome` paths, and verified that the legacy launch wrapper still accepts a trailing UUID.

#### Standalone example and handoff

The [single-script example](../../../../packages/django-task-coordinator/examples/standalone_q2.py) and [quickstart](../../../../packages/django-task-coordinator/README.md#run-the-standalone-example) were committed at `b15df30a`. The agent built both coordinator archives through `uv build --no-sources`. The wheel SHA-256 was `2073a3734863afc29a7da13ce841882351d768f52b41cb6ea0f0eeb73eabe814`. The sdist SHA-256 was `7bdf04899a399d881ea54ded587b63af43914a553ff4e7da95a5cdfeb80fa37d`.

The agent installed the updated wheel in a fresh environment with PowerCRUD metadata and imports absent. From the extracted sdist example directory, `python standalone_q2.py migrate`, a separate `python standalone_q2.py qcluster` and `python standalone_q2.py run-example` completed successfully. The worker log confirmed a real q2 delivery. The launcher observed pending and active progress, verified the worker returned the literal UUID supplied to `TaskCoordinator`, and reacquired the same reservation after completion. The quickstart used SQLite 3.40.1 and the shared file cache.

Issue 13 is closed in the [shared hardening register](../0_async_hardening-notes.md#key-async-hardening-issues). Phase F takes lifecycle formalisation, including the previously started then stopped expiry case and the request-stop contract. Phase G takes authoritative database storage and protocol design. Phase H takes upgrade and rollback rehearsal and production publication. [Roadmap](../master.md)
