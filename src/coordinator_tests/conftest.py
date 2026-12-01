import shutil

import pytest
from django.conf import settings
from django.core.cache import caches

from coordinator_tests.workers import assert_no_consumer_imports


@pytest.fixture(scope="session", autouse=True)
def release_coordinator_test_resources():
    """Clear and remove only the temporary resources owned by this suite."""
    yield
    for alias in ("default", "coordinator_async"):
        caches[alias].clear()
    shutil.rmtree(settings.TEST_CACHE_DIR, ignore_errors=True)


@pytest.fixture(scope="session", autouse=True)
def reject_powercrud_consumer_imports():
    """Detect CRUD or sample imports after coordinator tests have completed."""
    yield
    assert_no_consumer_imports()
