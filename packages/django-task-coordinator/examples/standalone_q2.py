"""Run a coordinator job with a local SQLite queue and a separate q2 worker."""

import os
import sys
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4


DATA_DIR = Path.cwd() / "task-coordinator-example-data"
SECRET_KEY = "task-coordinator-local-example"
INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django_q",
    "task_coordinator",
]
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": DATA_DIR / "queue.sqlite3",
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
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
USE_TZ = True


def process_item(item_id, *, task_key, **metadata):
    """Publish progress from the worker and return the supplied item ID."""
    from task_coordinator.context import get_current_task

    get_current_task().manager.update_progress(task_key, f"Processing item {item_id}")
    sleep(1)
    return item_id


def run_example():
    """Submit the job, follow progress and prove the resource can be reused."""
    from task_coordinator import TaskCoordinator
    from task_coordinator.config import CoordinatorConfig

    coordinator = TaskCoordinator(coordination_config=CoordinatorConfig(enabled=True))
    item_id = str(uuid4())
    resources = {"example.Item": {item_id}}
    task_key = coordinator.launch(
        "standalone_q2.process_item",
        item_id,
        conflict_ids=resources,
    )
    print(f"Queued {task_key}", flush=True)

    deadline = monotonic() + 30
    previous = None
    while monotonic() < deadline:
        observation = coordinator.get_task_observation(task_key, cache_only=True)
        if observation["terminal"]:
            if observation["status"] != "success":
                raise SystemExit(f"Task ended with {observation['status']}: {observation['details']}")
            if observation["details"]["value"] != item_id:
                raise SystemExit("The worker returned a different item ID.")
            break
        progress = observation["progress"] or observation["status"]
        if progress != previous:
            print(progress, flush=True)
            previous = progress
        sleep(0.1)
    else:
        raise SystemExit("Timed out waiting for the job. Check that qcluster is running.")

    print(f"Completed {task_key}; worker returned {item_id}", flush=True)
    replacement_key = str(uuid4())
    while monotonic() < deadline:
        if not coordinator.is_active_task(task_key) and coordinator.add_conflict_ids(replacement_key, resources):
            coordinator.remove_conflict_ids(replacement_key)
            print("Reservation released and reused.", flush=True)
            return
        sleep(0.1)
    raise SystemExit("Timed out waiting for the reservation to be released.")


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
