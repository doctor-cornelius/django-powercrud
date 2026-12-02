# Review: AsyncManager hardening and django-task-coordinator

Dec 2, 2026 · @Michael Foulds

Branch reviewed: `async_hardening/final` at `30236fa8`. I cloned the branch and read every `_coordinator` module, `async_write_protection.py`, the WriteGuard app and the relevant tests. I ran the coordinator suite (219 passed, 1 skipped; Redis was unavailable) and wrote small reproduction scripts against the branch code with Django 5.2.19 and django-q2 1.11.1. I did **not** run the PostgreSQL or Redis acceptance tests, or anything under real q2 workers in separate processes. Findings marked **Demonstrated** were reproduced or follow directly from the code. **Code-evident** means visible in the source but not run. **Speculative** means a plausible risk that I haven't shown.

## Summary

- **The core design is sound, and better than most comparable work.** It has per-resource reservations journalled through a task record, compare-and-swap updates, attempt tokens, lease renewal with a conservative local cutoff, a fail-closed ownership check before commit, and evidence-based reconciliation. The hardening plainly targeted real failure modes.
- **The most serious problem is where the authoritative state lives, not the protocol.** Leases, ownership and resource locks are stored through Django cache backends, and those backends evict. On `DatabaseCache` with the configuration shown in your docs, one task reserving 400 objects loses a third of its locks on its own next progress write. I reproduced this.
- **`CONFLICT_TTL` does three jobs at once:** maximum queue wait, lease length, and how long crash recovery takes. The default of one hour is wrong for at least two of them.
- **WriteGuard is correct in its reasoning but tied to PowerCRUD's bulk tasks.** It works because a database row lock is held during the final ownership check, not because a fencing token is compared. That is fine. It should move into the coordinator as a general guarded-transaction API, and because it is unreleased, now is the cheapest moment to do that.
- **Before you separate the package,** fix the authoritative store, split the lease timings, and decide the persisted names (app label, import path, cache namespace). All three are cheap now and expensive after a public release.
- **Naming:** keep *task* rather than *job*. `django-task-coordinator` and `TaskCoordinator` are acceptable. My suggestions are in section 2.
- **Value to others:** technically distinctive, real but niche demand, and a high maintenance cost. Publish it to PyPI from the monorepo as a 0.x release. Move it to its own repository only when specific conditions are met (section 5).

## 1. Architecture and hardening

### What is good

- **Reservation protocol.** `Reservations.add` records a pending batch on the task record, takes each resource by conditional write, then commits. On conflict it rolls back only what that operation took (`_release` compares the exact owner tuple). Resource records point back to the task record, so `_owner_live` treats an expired task as freeing its resources without anyone having to clean up. That is the right shape.
- **Attempt tokens and stopped-state handling.** `claim`, `stop` and `allow_retry` only change the matching attempt. A redelivered message while an attempt is running is suppressed and not acknowledged. Retries require that the previous attempt was observed to stop and fail.
- **The lease is conservative.** `WorkerLease` measures its cutoff from *before* the renewal call, using a monotonic clock, at 0.9×TTL. While renewal is uncertain, `check()` blocks instead of assuming ownership. The final `owns(all_resources=True)` fails closed if a resource record has gone.
- **Completion handling.** Terminal results go through `accept_terminal` on the reservation record, so a force-close and a late completion are ordered deterministically. Reconciliation distinguishes cleaned, skipped, uncertain and failed, and never treats missing evidence as success.
- **Honest scope.** The plans state plainly that losing the cache loses evidence. That honesty matters, but the consequence is larger than the plans suggest (next section).

### Demonstrated problems

**1. Lock records are deleted by cache culling. Severity: high.** The coordinator stores reservation, resource and registry records with no expiry: `expires = datetime.max` on DatabaseCache, `SET` without TTL on Redis. DatabaseCache's `_cull` runs on any ordinary `set()` or `add()` once the row count exceeds `MAX_ENTRIES` (default 300). It first deletes expired rows, then deletes the lowest third of keys **in alphabetical order**, regardless of expiry. Coordinator keys start `coord:v2:…`, which sorts before `powercrud:async:…` and before most application keys, so they are deleted first.

Reproduction, using the cache alias exactly as shown in `guides/bulk_edit_async.md`:

```
A reserves 400 books: True
books no longer protected after one progress write: 133
B acquires book 3 : True
```

I got the same result on a shared alias with 50 locked objects after 400 ordinary `views.decorators.cache…` writes. What happens next:

- Built-in bulk tasks **fail closed**: renewal or the final `all_resources` check notices the missing records, and task A aborts. A large task can therefore fail for no reason of its own.
- `check_conflict` and the UI pre-launch check **fail open**: they report no conflict.
- Any custom task that does not use WriteGuard writes concurrently with B.
- FileBasedCache also culls. Redis evicts keys without a TTL under `allkeys-*` maxmemory policies.

The fix belongs in the design, not in documentation. See *Database-backed reservations* below. The minimum stop-gap is to reject a DatabaseCache or FileBasedCache alias whose `MAX_ENTRIES` is below a large threshold, and to document that Redis must run with `noeviction` or a `volatile-*` policy.

**2. One TTL with three meanings. Severity: high (affects how the system behaves under failure).** `CONFLICT_TTL` (default 3600 seconds) is:

- **The queue-wait limit.** `prepare` sets `deadline = now + ttl` and nothing renews a queued reservation. If a task waits in the queue longer than that, it fails with "reservation expired before it could start".
- **The lease length.** Renewal happens every ttl/3, so every 20 minutes by default.
- **The crash-recovery delay.** A worker killed by SIGKILL, the OOM killer or a pod eviction keeps its resources locked until the deadline passes, so for up to an hour.

While renewal is uncertain, `WorkerLease.check()` waits for up to 0.9×TTL. Inside `bulk_write_transaction` it does this while **holding database row locks**, so a cache outage can stall writers for up to about 54 minutes. Typical leases are 30–120 seconds. Recommendation: separate `lease_ttl` (short, around 60 seconds), `max_queue_wait`, and an absolute maximum for a reservation. Give `check()` a short timeout when it is called inside a transaction.

**3. Launch and renewal cost grow with the number of resources. Severity: medium.** Acquisition costs about 3 database round-trips per resource. Locally on SQLite, 1,000 resources took 3,008 queries and 1.6 seconds; 5,000 took 8.9 seconds and growing faster than linearly. This happens inside the web request that launches the task. The task record holds the full resource map, which is pickled and compared in full on every compare-and-swap. `renew()` reads every resource record each cycle. WriteGuard adds `get_or_create` plus `update` per row, inside the transaction. For a library aimed at *bulk* operations, 10,000 objects over a networked Postgres is a request that takes tens of seconds.

**4. Configuration that does nothing.** `MAX_TASK_DURATION` (documented as "tasks longer than an hour are treated as stuck") and `CLEANUP_GRACE_PERIOD` are validated and passed into snapshots but never read by any logic. Remove them or implement them. `MAX_TASK_DURATION` is the natural place for the absolute reservation maximum in item 2.

**5. Retirement markers never expire.** `_reclaim_task` writes a compact `…:retired` marker with `timeout=None` for every task key ever used. Growth is unbounded, and under culling (item 1) the markers can disappear too. Task keys are also single-use for ever. That suits UUIDs, but it surprises anyone using meaningful keys such as `tenant-7-reindex`.

**6. Tests do not run against the production backends in CI.** Both suites use FileBasedCache and SQLite. The Redis and PostgreSQL race tests (`test_c5_*`) skip unless services exist, and `run_tests.yml` starts none. That means the Lua compare-and-swap, the raw-SQL compare-and-swap on the cache table, and the Oracle CLOB branch are not exercised in CI. Add Redis and Postgres service containers before calling anything 1.0.

### Code-evident concerns

- **Wall-clock deadlines across hosts.** `deadline = time() + ttl` is written by one host and checked by `_live()` on another. If a checking host's clock runs ahead by more than about 0.1×TTL, it can expire a reservation the worker still believes it owns. WriteGuard's final check closes that gap for guarded writes only. The docs say to keep clocks synchronised. A database store would use the database's `now()`, and Redis could use `PEXPIRE` or `TIME`.
- **The progress endpoint has no access control.** `progress_view` returns status, the business-outcome payload (up to 16 KB) and `str(exc)` on errors, to anyone who supplies a `task_name`. UUID keys make this hard to exploit, but callers can supply their own keys. A standalone library needs an authorisation hook, for example checking the launching user stored with the task identity.
- **PowerCRUD and HTMX leak into the core.** The core imports `POWERCRUD_SETTINGS` and mentions it in error messages (`manager.validate_async_configuration`). The q2 adapter's default hook is `powercrud.async_hooks.task_completion_hook`. The view returns HTTP 286, which is HTMX's "stop polling" code.
- **Readability.** `manager.py` is 1,450 lines and `q2.py` is 1,157. State is held in plain dicts with string states (`queued`, `running`, `stopped`, `terminal`, `closed`, `expired`, `rejected`), with transition rules spread across about 15 closures, and there is no state diagram. For a library whose selling point is correctness, an outside reviewer needs a single transition table, plus typed records (dataclasses) in place of dicts. This is not a matter of style; without it, nobody else can audit the code.

### Speculative risks

- Descendant `protect()` calls add WriteGuard rows outside sorted order part-way through a transaction, so two overlapping tasks could deadlock. The database would detect it and abort one task, so correctness holds but a task fails.
- WriteGuard assumes READ COMMITTED isolation. That is Django's default for Postgres and MySQL, but a user who overrides it to REPEATABLE READ on MySQL could read stale data after waiting on the guard row.

### WriteGuard

The reasoning holds for writers that use it. Worker A takes the guard row lock at the start of the transaction, does its writes, then checks ownership against the cache before committing. If A pauses between that check and the commit, while B gains cache ownership, B's guard `UPDATE` blocks on A's row lock. So A's commit is serialised *before* B's writes rather than mixed in with them. This is serialisation by lock, not a monotonic fencing token, and that is acceptable. What it does not do:

- It protects nothing that does not use it: admin edits, ordinary views, or custom tasks that don't call `bulk_write_transaction`.
- It is reachable only through PowerCRUD's bulk tasks.
- It writes one row per resource and never deletes rows.

It is a coordinator concern. Expose it as `with coordinator.guarded_transaction(resources, using=…)` and use a single-statement upsert (`INSERT … ON CONFLICT DO UPDATE`) to take every guard row in one round-trip.

### Would database-backed reservations be materially better?

**Yes, for most of your users.** On the DatabaseCache path the coordinator already bypasses the cache API and runs raw SQL against Django's cache table. It is a database lock store already, just in a table it doesn't own, with an eviction policy it can't control and pickled, base64-encoded values compared as text. A coordinator-owned table (one row per resource claim and one per task, with a unique constraint on the resource) would give you:

- no culling or eviction
- the database clock as the single time source
- claiming a whole resource set in one statement (`INSERT … ON CONFLICT DO NOTHING RETURNING`)
- indexed lookups, and recovery queries such as "what does task X hold?"
- **WriteGuard largely absorbed into the same table**: the guarded transaction re-reads the claim rows `FOR UPDATE WHERE owner = attempt`, which is true in-transaction fencing with no separate cache check

Keep Redis as an alternative store for people who want the database kept out of the coordination path, with `noeviction` required. Progress can stay in any cache, because losing progress only costs a progress bar.

This is a store interface with two implementations, not a rewrite: the protocol in `reservations.py` stays the same. I'd define the interface during separation and ship the database store before promoting the package publicly. Drop DatabaseCache and FileBasedCache as authoritative stores.

### Are the boundaries right?

Mostly. The separation into reservations, lease, state, context, q2 and tracking is sensible. Two boundary problems:

- **The core depends on q2.** `manager.py` constructs `Q2Adapter()` as a default. Worker interception works through q2 signals: `pre_enqueue` swaps `task["func"]` for `_execute_reserved`. Signals are used mainly to get q2's task id *before* delivery. If the coordinator generated its own execution id and submitted a wrapper callable (`run_coordinated(callable_path, execution_id, …)`), the same design would work on q2, Celery, RQ or Django Tasks without signals. Make this the `ExecutionBackend` seam now, even if q2 remains the only implementation.
- **Manager reconstruction by class path** (signature introspection, pickle checks, `completion_style`) exists so that lifecycle hooks can be subclass overrides. For a standalone library, registered callbacks or Django signals are simpler and avoid serialising managers. Keep reconstruction in the PowerCRUD compatibility layer.

### What to resolve before it becomes a separate package

1. Choose the authoritative store and define the store interface. At minimum, fail fast on culling-prone configuration.
2. Split the lease, queue-wait and maximum-duration timings. Remove the dead settings.
3. Settle the persisted identifiers (section 3).
4. Remove PowerCRUD, HTMX and legacy formats from the core.
5. Run Redis and Postgres in CI.
6. Write down the state machine.

## 2. Naming

**Task or job.** Keep *task*. Django Tasks, q2, Celery, Huey and RQ all use it, and the code already models the definition-versus-execution distinction internally (task key against `ExecutionRef` and attempt). Name those internal concepts *execution* and *attempt* in the public API, and don't use the package name to carry that distinction.

**"Coordinator".** It is accurate but broad. Its main risk is that it suggests workflow orchestration (chains, fan-out, dependencies, ordering), which the package does not do. It also **rejects** on conflict rather than queueing until a resource is free; Procrastinate's locks, by contrast, serialise. The alternatives are weaker:

- `TaskManager` and `JobManager` sound like an execution framework.
- `TaskGuard` undersells progress and lifecycle, and `taskguard` is already taken on PyPI.
- Names built around *lease* or *claims* are precise but obscure to most Django developers.

The names I checked were free on PyPI on 2 December 2026: `django-task-coordinator`, `django-job-coordinator`, `django-taskguard` and `django-task-guard` (bare `taskguard` is taken).

**Recommendation:**

- **Distribution:** `django-task-coordinator`.
- **Import name:** consider `django_task_coordinator` over `task_coordinator`. The bare name is generic enough to collide with an app inside someone's project, and the app label derives from it, so it appears in migration and table names. Decide this before WriteGuard's migration ships, because it is the one choice that is expensive to change later.
- **Class:** `TaskCoordinator`.
- **API vocabulary:** standardise on `task_key` (the code currently mixes `task_name` and `task_key`), and use `resources=` in place of `conflict_ids=`.

**Pitch:** *"Run background tasks against Django model instances without stepping on each other. Reserve the rows a task will touch, reject overlapping launches, report progress, and make sure a worker that lost its lease can't commit. It works alongside your existing task queue, not in place of it."*

## 3. Internal separation

The proposed layout (`packages/django-task-coordinator/` with its own `pyproject.toml`, `src/`, tests, docs and a uv workspace) is right.

**Move into the package:** everything in `_coordinator/`; WriteGuard (as a coordinator model with a general `guarded_transaction` API); the cleanup entry point; the progress view (with an authorisation hook and standard status codes); and the tracking mixin (optional, tracks progress through a consumer-supplied model).

**Keep in PowerCRUD:**

- `powercrud.async_manager.AsyncManager` as a thin subclass or adapter, along with:
  - settings translation
  - the `launch_async_task` signature, including the positional-UUID deprecation
  - `completion_style="legacy"`
  - readers for legacy keys
- The bulk tasks, which call `guarded_transaction`.
- The HTMX polling glue and the 286 status code.
- `powercrud.schedules.cleanup_async_artifacts`, delegating to the package.

**Do this now:** WriteGuard is unreleased, so don't ship `powercrud.contrib.async_write_protection` at all. Create the model in the new package with its final app label and `db_table`. Otherwise you will carry a label rename or a `SeparateDatabaseAndState` migration for ever.

**Persisted names that outlive a deploy**, and must stay importable or be drained first:

- `powercrud._coordinator.q2._execute_reserved`: pickled as `func` inside queued q2 messages.
- `powercrud._coordinator.q2.task_completion_hook` and `powercrud.async_hooks.task_completion_hook`: stored in q2 envelopes and `Task.hook`.
- Manager class paths in retained identity records, for example `powercrud._coordinator.tracking.…`. Old paths must still import; re-exports satisfy `import_string`.
- `powercrud.schedules.cleanup_async_artifacts` in q2 `Schedule` rows.
- The cache namespace `powercrud` and the `coord:v2:` key derivation. PowerCRUD should keep passing `key_namespace="powercrud"` explicitly while the package uses its own default.
- Signal `dispatch_uid` strings. Keep them identical so the old shim and the new module don't both register.
- The `powercrud_coordinator` app label has no models, so renaming it is safe.

Your docs already require draining queues before deploying the C5 format. Make the PowerCRUD release that switches to the package another drain-required release, and keep one-line shims at the old paths for a full major version.

**Versioning:** keep the coordinator at 0.x when PowerCRUD reaches 1.0. PowerCRUD 1.0 should promise only the PowerCRUD `AsyncManager` API, so the coordinator's API can keep changing (store interface, backend seam) without breaking PowerCRUD's promises. Pin `django-task-coordinator>=0.N,<0.N+1` from a `powercrud[async]` extra.

## 4. Value to the Django community

**What already exists:**

- **Django Tasks (6.0, 6.1).** Defines tasks, queuing and results. The 6.1 notes mention nothing about progress, locking or uniqueness, and the built-in backends are intended for development and testing.
- **django-q2.** Results, hooks, groups and schedules, but no resource locking or progress API.
- **Celery.** Locking comes from add-ons: celery-singleton and celery-once take a Redis lock keyed by task name and arguments, to stop duplicates from being queued or run. Progress comes from `update_state` or celery-progress.
- **Huey.** `lock_task(name)` takes a named Redis lock and raises `TaskLockedException` if it is held.
- **Procrastinate.** Postgres-backed. Jobs sharing a `lock` string run one at a time, in order, and a `queueing_lock` limits how many jobs with that lock can be queued.
- **Do-it-yourself.** A status column on the model plus `select_for_update`; this is the most common real-world answer.

**Technical usefulness.** It is distinctive in four ways:

- Reservation **sets of model instances** declared at launch.
- A conflict check the UI can call **before** launch.
- Descendant resources joined during execution.
- A lease and guard that stop a stale worker from committing.

Everything above locks a name, a set of arguments or a lock string, not a set of rows, and none of it fences commits. Progress and lifecycle handling are useful but are not what sets it apart.

**Likely demand.** Real but niche. The pain is sharpest in back-office and internal CRUD applications with bulk operations, which is PowerCRUD's own audience. Most teams don't feel it until they have been burnt, and then use a status flag. The biggest barrier to adoption is **q2-only support**, since most Django background work runs on Celery. With q2 alone I would expect a handful of users outside PowerCRUD. With Celery or Django Tasks support, and a database store that needs no Redis, the audience is noticeably larger, but it remains a specialised tool, not a mass-market one.

**Maintenance cost.** High, and higher than for typical Django libraries:

- correctness that depends on concurrency, across cache backends, database vendors and queue versions
- bug reports that are races, which are hard to reproduce from an issue description
- about 5,000 dense lines of code
- documentation that has to explain leases and failure semantics to non-specialists

As a solo maintainer, each extra backend multiplies the test matrix.

**Scope option to consider.** The defensible core is *reservations + lease + guarded transaction*. Progress, the tracking dashboard and the polling view could be optional modules. A smaller core is easier to trust, document and maintain.

## 5. A separate public repository?

Publishing to PyPI and having a separate repository are different decisions. **Publish now from the monorepo** as 0.x, with its own tag prefix and changelog. That gives you real installs and feedback at almost no cost.

Move to a separate repository when most of these hold:

1. At least one non-q2 execution backend exists (Django Tasks or Celery).
2. People who do not use PowerCRUD are filing issues or using it.
3. The public API has survived two or three minor releases without breaking changes.
4. There is a second maintainer or regular contributor.

Until then, a separate repository mostly adds cross-repo change friction while PowerCRUD is the only consumer driving changes. Its main benefits, discoverability and focused issue tracking, can largely be had with a dedicated docs site and an issue label.

## 6. Other concerns and alternatives

- **Wait-instead-of-reject.** Many users want "run after the current task on these rows", not a refusal. Even an optional `on_conflict="queue"` would widen the appeal considerably.
- **Postgres advisory locks for liveness.** A session lock held by the worker's connection is released instantly if the process dies. This is worth considering for crash detection alongside a claims table, but it can't replace launch-time reservation.
- **Strip the legacy formats.** The new package should start clean: no `legacy_keys` readers or the old `active_prefix` set. A drain is required anyway, and PowerCRUD's shim can carry compatibility.
- **Process.** The branch is about 17,000 inserted lines in four commits, plus about 2,800 lines of plan documents. Before 1.0, a second reviewer reading `reservations.py`, `lease.py` and the state machine (once written down) would be worth more than more tests.

## Sources

- [Django 6.1 release notes](https://docs.djangoproject.com/en/dev/releases/6.1/)
- [Django 6.0 release notes: background tasks](https://docs.djangoproject.com/id/6.1/releases/6.0/)
- [Procrastinate: locks](https://procrastinate.readthedocs.io/en/stable/howto/advanced/locks.html)
- [Procrastinate: queueing locks](https://procrastinate.readthedocs.io/en/main/howto/advanced/queueing_locks.html)
- [celery-singleton](https://www.GitHub.com/steinitzu/celery-singleton)
- [celery-once](https://pypi.org/project/celery-once)
- [Huey signals and lock\_task](https://huey.readthedocs.io/en/latest/signals.html)
- Django 5.2 source, `django/core/cache/backends/db.py` (`_cull`); django-q2 1.11.1 source (`signals.py`, `worker.py`)
