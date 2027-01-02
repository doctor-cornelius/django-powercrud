"""Run coordinator jobs on PostgreSQL with a separate q2 worker."""

import os
import sys
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

from psycopg import IsolationLevel


DATA_DIR = Path.cwd() / "task-coordinator-example-data"
SECRET_KEY = "task-coordinator-local-example"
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
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.filebased.FileBasedCache",
        "LOCATION": DATA_DIR / "cache",
        "TIMEOUT": None,
    }
}
Q_CLUSTER = {
    "name": "task-coordinator-example",
    "orm": "default",
    "workers": 1,
    "timeout": 20,
    "retry": 30,
    "sync": False,
}
TASK_COORDINATOR_DATABASE_ALIAS = "default"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
USE_TZ = True


def process_item(item_id, *, task_key, **metadata):
    """Publish progress from the worker and return the supplied item ID."""
    from powercrud.task_coordinator.context import get_current_task

    get_current_task().manager.update_progress(task_key, f"Processing item {item_id}")
    sleep(1)
    return item_id


def run_job(coordinator, item_id):
    """Submit a job and wait for its result and reservation release."""
    resources = {"example.Item": {item_id}}
    task_key = coordinator.launch(
        "standalone_q2.process_item",
        item_id,
        conflict_ids=resources,
        safe_replay=True,  # This worker only reports progress and returns its input.
    )
    print(f"Queued {task_key}", flush=True)

    deadline = monotonic() + 30
    previous = None
    while monotonic() < deadline:
        observation = coordinator.get_task_observation(task_key)
        if observation["terminal"]:
            if observation["status"] != "success":
                raise SystemExit(f"Task ended with {observation['status']}: {observation['details']}")
            # Commit can be visible before the monitor publishes the result.
            details = observation["details"]
            if details is not None:
                if details["value"] != item_id:
                    raise SystemExit("The worker returned a different item ID.")
                if not coordinator.check_conflict(resources):
                    print(f"Completed {task_key}; worker returned {item_id}", flush=True)
                    return task_key
        progress = observation["progress"] or observation["status"]
        if progress != previous:
            print(progress, flush=True)
            previous = progress
        sleep(0.1)
    raise SystemExit("Timed out waiting for the result and reservation release. Check qcluster.")


def run_example():
    """Run two distinct jobs that reserve the same resource."""
    from powercrud.task_coordinator import TaskCoordinator
    from powercrud.task_coordinator.config import CoordinatorConfig

    coordinator = TaskCoordinator(
        coordination_config=CoordinatorConfig(
            enabled=True, database_alias=TASK_COORDINATOR_DATABASE_ALIAS
        )
    )
    item_id = str(uuid4())
    first_key = run_job(coordinator, item_id)
    if run_job(coordinator, item_id) == first_key:
        raise SystemExit("Expected a fresh task key for the second job.")
    print("Reservation released and reused.", flush=True)


def main():
    """Use one script for Django management commands and the example launcher."""
    import django
    from django.core.management import execute_from_command_line

    DATA_DIR.mkdir(exist_ok=True)
    os.environ["DJANGO_SETTINGS_MODULE"] = "standalone_q2"
    if sys.argv[1:] == ["run-example"]:
        django.setup()
        run_example()
    else:
        execute_from_command_line(sys.argv)


if __name__ == "__main__":
    main()
