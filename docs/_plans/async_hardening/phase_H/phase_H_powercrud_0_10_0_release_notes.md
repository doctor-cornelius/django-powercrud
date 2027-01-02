# PowerCRUD 0.10.0 release notes — draft

PowerCRUD now includes Task Coordinator for background bulk edits and deletes. Jobs keep their record reservations and outcomes in the database. You can customise background bulk job titles, and the sample dashboard shows saved outcomes. The bulk progress panel and optional dashboard show job status and offer Stop when a supported job can still be stopped.

PostgreSQL and SQL Server are verified. MySQL, MariaDB, and Oracle are expected to work but are untested by the project. SQLite is unsupported for coordination.

You can also use Task Coordinator without PowerCRUD views. Independent use is still early. Start with the [coordinator Quick start](https://doctor-cornelius.github.io/django-powercrud/task-coordinator/quick-start/). Schedule recovery for each namespace you use. Automatic retries require q2's ORM queue and a job eligible for replay. Jobs with unknown effects can retain reservations until an operator checks them. Task keys are single-use within a namespace. Independent coordinator jobs do not use the PowerCRUD Stop action.

The [Async Manager guide](https://doctor-cornelius.github.io/django-powercrud/guides/async_manager/) includes a runnable custom job and explains how to enable launches, read job status, and clean up related data. Both Books background views now use built-in persistence. The custom validation example runs in the synchronous Books view at `/sample/sync-book/`.

## Upgrading

Synchronous-only projects generally need no setup changes. If you use multiple databases, check that many-to-many through tables use the same database as the bulk update. Synchronous bulk updates now refuse changes to through tables routed to a different database, even without coordination. A list request beyond the last page now shows the last available page.

If you use background jobs, stop new submissions, let queued and running jobs finish, and stop your workers. Install `django-powercrud[async]==0.10.0` and add `powercrud.task_coordinator` alongside `django_q` in `INSTALLED_APPS`. Configure the writer database and coordinator settings. See [Bulk Editing (Async)](https://doctor-cornelius.github.io/django-powercrud/guides/bulk_edit_async/#1-configure-the-application).

With the updated code and settings, run:

```sh
python manage.py migrate --noinput
python manage.py pcrud_install_recovery_schedule
python manage.py check --database default
```

If you use other aliases for the coordinator or q2 tables, apply migrations and run checks on those databases. Restart the workers before resuming submissions.

Existing history models keep working. The `display_title` field and a separate stopped status are optional. Without `stopped_status` configured, stopped jobs are recorded as failed.
