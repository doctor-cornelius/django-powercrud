# Quick start

Run two jobs for the same item with a separate q2 worker. The second run shows that the first job released its reservation. Use a dedicated PostgreSQL database so you can remove it when you are done.

## 1. Install the package and download the example

Install PowerCRUD with its async extra. Download [standalone_q2.py](https://github.com/doctor-cornelius/django-powercrud/blob/0.10.0/examples/task_coordinator/standalone_q2.py) from the repository and save it in your working directory.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install "django-powercrud[async]==0.10.0" "psycopg[binary]"
```

Create a PostgreSQL database named `task_coordinator_example` with a role that can create tables. Set `PGDATABASE`, `PGUSER`, `PGHOST` and `PGPORT` as needed. Use your normal PostgreSQL credentials. The example reads `PGPASSWORD` if supplied.

## 2. Start a worker

Apply migrations from the directory containing the script:

```bash
python standalone_q2.py migrate
```

From a second terminal, use the same directory, virtual environment and database settings:

```bash
python standalone_q2.py qcluster
```

## 3. Submit the two jobs

In the first terminal:

```bash
python standalone_q2.py run-example
```

Look for two different task keys, the same returned item ID, and `Reservation released and reused.` If the launcher times out, check the worker log and verify that both terminals use the same database and working directory. Stop the worker with Ctrl+C when you are done.

## 4. Configure your own Django project {#configure-your-project}

Keep the apps and settings your project needs. This complete coordinator setup uses the same PostgreSQL alias for job records and the ORM queue. Choose a timeout appropriate for your jobs, and always set q2's `retry` higher than `timeout`.

```python
# settings.py
import os
from pathlib import Path

from psycopg import IsolationLevel

SECRET_KEY = os.environ["DJANGO_SECRET_KEY"]

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django_q",
    "powercrud.task_coordinator",
]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ.get("PGDATABASE", "task_coordinator_example"),
        "USER": os.environ.get("PGUSER", ""),
        "PASSWORD": os.environ.get("PGPASSWORD", ""),
        "HOST": os.environ.get("PGHOST", ""),
        "PORT": os.environ.get("PGPORT", ""),
        "OPTIONS": {"isolation_level": IsolationLevel.READ_COMMITTED},
    }
}
TASK_COORDINATOR_DATABASE_ALIAS = "default"

CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.filebased.FileBasedCache",
        "LOCATION": Path.home() / ".order-jobs-progress",
    }
}

Q_CLUSTER = {
    "name": "orders",
    "orm": "default",
    "timeout": 20,
    "retry": 30,
    "max_attempts": 0,
}
```

Set the same `DJANGO_SECRET_KEY` for the launcher and worker. Run `python manage.py migrate` and start `python manage.py qcluster` with those settings. The file cache works when both processes use the same account and directory on one host. Across hosts, choose a shared cache if you want live progress.

## 5. Schedule recovery {#schedule-recovery}

Add this function to your project. If you use a different namespace in your launcher, pass that same namespace here. Schedule one call for each namespace you operate.

```python
# orders/recovery.py
from django.conf import settings
from powercrud.task_coordinator import TaskCoordinator
from powercrud.task_coordinator.config import CoordinatorConfig


def recover_jobs():
    coordinator = TaskCoordinator(
        coordination_config=CoordinatorConfig(
            enabled=True,
            database_alias=settings.TASK_COORDINATOR_DATABASE_ALIAS,
        ),
    )
    return coordinator.cleanup_completed_tasks()
```

In `python manage.py shell`, create or repair the q2 schedule on the database that stores q2 schedules. The worker must have its scheduler enabled.

```python
from django.db import router
from django.utils import timezone
from django_q.models import Schedule

alias = router.db_for_write(Schedule)
Schedule.objects.using(alias).update_or_create(
    func="orders.recovery.recover_jobs",
    defaults={
        "name": "Recover order jobs",
        "schedule_type": Schedule.MINUTES,
        "minutes": 5,
        "repeats": -1,
        "next_run": timezone.now(),
    },
)
```

Use [Running jobs](./running-jobs.md) to submit your own function and check its result. [When things go wrong](./when-things-go-wrong.md) explains what to do when a worker disappears or records remain reserved. [Settings](./settings.md) covers other databases and configuration checks.
