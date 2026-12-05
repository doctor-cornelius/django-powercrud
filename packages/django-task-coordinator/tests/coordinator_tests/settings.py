"""Django settings isolated from the PowerCRUD consumer test app."""

import os
import tempfile


BASE_DIR = os.path.dirname(__file__)
TEST_CACHE_DIR = os.environ.get(
    "POWERCRUD_COORDINATOR_CACHE_DIR",
    os.path.join(tempfile.gettempdir(), f"powercrud-coordinator-cache-{os.getpid()}"),
)
SECRET_KEY = "coordinator-test-secret"
DEBUG = True
USE_TZ = True
TIME_ZONE = "UTC"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
ROOT_URLCONF = "coordinator_tests.urls"
ALLOWED_HOSTS = ["testserver", "localhost"]

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django_q",
    "task_coordinator.apps.CoordinatorConfig",
    "coordinator_tests.testapp.apps.CoordinatorTestAppConfig",
]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": os.path.join(TEST_CACHE_DIR, "coordinator.sqlite3"),
        # Spawned q2 workers must be able to open the parent's pytest database.
        "TEST": {"NAME": f"{TEST_CACHE_DIR}.sqlite3"},
    }
}

if os.environ.get("TASK_COORDINATOR_TEST_POSTGRES") == "1":
    from psycopg import IsolationLevel

    DATABASES["default"] = {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ["DATABASE_NAME"],
        "USER": os.environ["POSTGRES_USER"],
        "PASSWORD": os.environ["POSTGRES_PASSWORD"],
        "HOST": os.environ["DATABASE_HOST"],
        "PORT": "5433",
        "OPTIONS": {"isolation_level": IsolationLevel.READ_COMMITTED},
        "TEST": {"NAME": "test_coordinator_" + os.environ["DATABASE_NAME"]},
    }

CACHES = {
    alias: {
        "BACKEND": "django.core.cache.backends.filebased.FileBasedCache",
        "LOCATION": os.path.join(TEST_CACHE_DIR, alias),
        "TIMEOUT": None,
    }
    for alias in ("default", "coordinator_async")
}

Q_CLUSTER = {
    "name": "coordinator-tests",
    "workers": 1,
    "timeout": 30,
    "retry": 60,
    "save_limit": 250,
    "sync": True,
    "orm": "default",
}

MIGRATION_MODULES = {"coordinator_testapp": None}
