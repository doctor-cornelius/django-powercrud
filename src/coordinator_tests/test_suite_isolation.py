import subprocess
import sys
from pathlib import Path

from django.conf import settings


def test_coordinator_uses_owned_django_configuration():
    """Keep the suite independent of PowerCRUD's consumer test settings."""
    installed = set(settings.INSTALLED_APPS)
    assert settings.ROOT_URLCONF == "coordinator_tests.urls", "Coordinator URLConf must be suite-owned"
    assert "django_q" in installed, "Coordinator settings must install django-q2"
    assert "coordinator_tests.testapp.apps.CoordinatorTestAppConfig" in installed, "Coordinator test app must be installed"
    assert "powercrud" not in installed, "PowerCRUD must not be installed in coordinator settings"
    assert "sample" not in installed, "Sample app must not be installed in coordinator settings"
    assert not hasattr(settings, "POWERCRUD_SETTINGS"), "Coordinator settings must not define PowerCRUD settings"


def test_coordinator_import_and_startup_leave_powercrud_unloaded():
    """Run coordinator startup in a fresh process and check the loaded modules."""
    source = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import os
import sys

sys.path.insert(0, sys.argv[1])
from powercrud.task_coordinator import TaskCoordinator

import django
from django.apps import apps
from coordinator_tests.workers import assert_no_consumer_imports

os.environ["DJANGO_SETTINGS_MODULE"] = "coordinator_tests.settings"
django.setup()
config = apps.get_app_config("task_coordinator")
assert config.name == "powercrud.task_coordinator", f"Wrong coordinator app: {config.name}"
assert TaskCoordinator.__module__ == "powercrud.task_coordinator.manager", "Unexpected coordinator import"
assert not apps.is_installed("powercrud"), "The consumer app must stay optional"
assert_no_consumer_imports()
""",
            str(source),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
