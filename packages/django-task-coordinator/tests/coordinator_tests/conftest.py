import os
import shutil
import sys
from importlib.abc import MetaPathFinder
from pathlib import Path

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
    """Block consumer imports and expose coordinator sources to child interpreters."""
    class ConsumerImportGuard(MetaPathFinder):
        """Fail immediately if standalone tests reach into the consumer."""

        def find_spec(self, fullname, path=None, target=None):
            """Reject imports outside the standalone package and its fixtures."""
            if fullname.partition(".")[0] in {"powercrud", "sample"}:
                raise AssertionError(f"Standalone coordinator imported {fullname}")
            return None

    project = Path(__file__).resolve().parents[2]
    child_paths = (str(project / "src"), str(project / "tests"))
    guard = ConsumerImportGuard()
    sys.meta_path.insert(0, guard)
    try:
        with pytest.MonkeyPatch.context() as environment:
            environment.setenv("PYTHONPATH", os.pathsep.join(child_paths))
            yield
    finally:
        sys.meta_path.remove(guard)
    assert_no_consumer_imports()
