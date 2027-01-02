# Settings

Configure the coordinator in the Django project that launches and runs your jobs. Start with the [complete PostgreSQL and q2 ORM settings block](./quick-start.md#configure-your-project). This page separates Django settings, coordinator options, and q2 settings so you can see which component uses each value.

## Django settings

| Setting | Default | What to configure |
| --- | --- | --- |
| `INSTALLED_APPS` | Supplied by the project | Include `django_q` and `powercrud.task_coordinator` for background coordination. |
| `TASK_COORDINATOR_DATABASE_ALIAS` | Unset | Set a writable alias from `DATABASES`. Use it in the coordinator's own config too. Writes that cooperate with reservations must use that same database. |
| `DATABASES` | Supplied by the project | Use a backend that supports locking rows and refusing an already held lock immediately. Choose the isolation option below. |
| `CACHES` | Django's cache configuration | Use a cache shared by the worker and web processes if you want to see live progress. A cache failure does not clear database reservations. Set a finite client socket timeout on network caches so an unresponsive cache does not stall a worker or a recovery run indefinitely. |
| `TASK_COORDINATOR_PROTECTED_RELATIONSHIPS` | Empty mapping | Map a coordinator namespace to pairs of model labels and foreign-key field names. A guarded delete needs all relationships it may follow declared, including cascades to history tables and other tables with no jobs of their own. Declare the concrete foreign key on the referencing model. |

Choose the setting for your coordinator database alias. Read Committed determines what a transaction can see while other transactions are changing rows. The coordinator also needs the backend's immediate refusal when another transaction holds a row lock.

| Backend | Database option |
| --- | --- |
| PostgreSQL | Set `OPTIONS["isolation_level"]` to `IsolationLevel.READ_COMMITTED`, as in the walkthrough. |
| SQL Server | Set `OPTIONS["isolation_level"]` to `"READ COMMITTED"`. |
| MySQL and MariaDB | Set `OPTIONS["isolation_level"]` to `"read committed"`. Use a database version that supports the required row locks. |
| Oracle | Leave `isolation_level` out of `OPTIONS` to use Oracle's Read Committed default. |
| SQLite | Choose another database for background coordination. |

PostgreSQL and SQL Server are verified. MySQL, MariaDB and Oracle should work but have not been tested by the project. The backend configuration check and a live connection check cover different conditions. Passing the static check does not establish that the connected server supports the required locking.

For example, declare the order's customer relation and the order lines that cascade on deletion. Use your actual app and model labels.

```python
TASK_COORDINATOR_PROTECTED_RELATIONSHIPS = {
    "task_coordinator": [
        ("orders.Order", "customer"),
        ("orders.OrderLine", "order"),
    ],
}
```

## Coordinator options

Pass these keyword arguments to `CoordinatorConfig`. Use the same configuration in the launcher, worker, and scheduled recovery callable. Changing the namespace or key prefixes changes which reservations the new configuration sees. Drain outstanding work before changing those settings.

| Option | Default | What it controls |
| --- | --- | --- |
| `enabled` | `False` | Allows new launches when true. |
| `database_alias` | `None` | Must match `TASK_COORDINATOR_DATABASE_ALIAS` for database coordination. |
| `key_namespace` | `"task_coordinator"` | Groups job keys and their reservations. |
| `cache_name` | `"default"` | Selects the cache used for live progress. |
| `key_prefixes` | `None` | Optional resource and progress prefixes. Defaults are derived from the namespace. |
| `conflict_ttl` | `3600` seconds | Default queue wait when no explicit `QUEUE_WAIT` is configured. |
| `progress_ttl` | `7200` seconds | How long live progress entries are kept. |
| `terminal_result_ttl` | `86400` seconds | How long finished result details are available. It does not control how long job identity or reservations stay in the database. |
| `terminal_result_max_bytes` | `16384` bytes | Upper bound for published result details. Minimum 1024. |

Use `TASK_COORDINATOR_TIMING` in Django settings to override the following coordinator defaults. Durations are in seconds. Each value is a positive integer, and `LEASE_DURATION` must be at least three seconds.

| Key | Default | What it controls |
| --- | --- | --- |
| `QUEUE_WAIT` | `3600` | How long a job can wait for its first start. |
| `DELIVERY_WINDOW` | `7200` | How long matching delivery can be expected. If omitted, the default is raised as needed to cover queue wait plus the retry window. An explicit value must cover both. |
| `LEASE_DURATION` | `120` | How long a running attempt remains current without renewal. |
| `RETRY_ATTEMPTS` | `2` | Maximum total attempts, including the first run, for a job eligible for coordinator retries. |
| `RETRY_WINDOW` | `900` | Limits the time in which a retry can be started. |
| `UNRESOLVED_LIMIT` | `900` | Limits how long an unresolved attempt can remain open before it is closed to further execution. Closing it does not necessarily free its records. |
| `RECOVERY_INTERVAL` | `300` | Interval to use for recovery. In a standalone project, configure your scheduler to call the recovery function; the setting does not create a schedule. |
| `RESOURCE_INIT_WAIT` | `2` | How long resource setup may wait during launch. |

For a ten-minute first-start window and a five-minute recovery interval, set:

```python
TASK_COORDINATOR_TIMING = {
    "QUEUE_WAIT": 600,
    "RECOVERY_INTERVAL": 300,
}
```

## django-q2 settings

| Option | Default or recommended value | How it affects the coordinator |
| --- | --- | --- |
| `Q_CLUSTER["orm"]` | Use the database alias for the ORM queue, for example `"default"` | Use the ORM queue when automatic coordinator retries are required. Another broker can take precedence over this option. |
| `Q_CLUSTER["timeout"]` | Coordinator validation falls back to `60` if omitted; set a value explicitly | q2 worker timeout. For ORM delivery choose a positive value below `retry`. |
| `Q_CLUSTER["retry"]` | Coordinator validation falls back to `60` if omitted; set a value explicitly | ORM message delivery timeout. This is separate from the coordinator's retry window. |
| `Q_CLUSTER["max_attempts"]` | `0` for coordinated ORM jobs | Leave at zero so the coordinator can handle retry decisions. |
| `Q_CLUSTER["ALT_CLUSTERS"]` | Unset | If you route work to a named queue, check the effective values for that queue too. |

Set both `timeout` and `retry`. Omitting both gives the coordinator 60 and 60, which fails ORM validation. The [Quick start settings](./quick-start.md#configure-your-project) show a valid pair of 20 and 30.

## Read Django's configuration checks

| Check | What to do |
| --- | --- |
| `task_coordinator.E001` | Correct `TASK_COORDINATOR_DATABASE_ALIAS` to a configured, writable Django database. |
| `task_coordinator.E002` | Read the detail. Check backend, Read Committed, row-lock support, timing and q2 ORM timeout/retry settings as indicated. |
| `task_coordinator.W001` | This backend has not been verified by the project. Test the relevant locking and recovery paths in your own environment before relying on it. |
| `task_coordinator.W002` | Check database connectivity and permissions, then repeat the database check. |
| `task_coordinator.W003` | For PowerCRUD projects with the old `CONFLICT_TTL` setting, migrate the queue-wait value to `TASK_COORDINATOR_TIMING["QUEUE_WAIT"]`. |
| `powercrud.W002` | PowerCRUD only. Review duplicate or invalid schedule rows and enable the q2 scheduler. Run `pcrud_install_recovery_schedule` after q2 migrations. Standalone projects use their own [recovery callable](./quick-start.md#schedule-recovery). |

To request a live database capability check on the simple `default` setup, run `python manage.py check --database default`. If you use a different alias for coordination, pass that alias. This does not submit work or install a recovery schedule.

Return to [Running jobs](./running-jobs.md) for launch and ordinary-write protection, or [When things go wrong](./when-things-go-wrong.md) for recovery and operator checks.
