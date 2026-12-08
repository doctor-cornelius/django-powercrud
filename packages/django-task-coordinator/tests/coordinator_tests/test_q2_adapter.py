"""Focused contracts for the lazy q2 execution boundary."""

import os
import multiprocessing
import tempfile
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import TestCase

from task_coordinator.q2 import Q2Adapter
from task_coordinator.config import CoordinatorConfig
from task_coordinator.types import BusinessOutcome, Completion, ExecutionRef, ManagerSpec, TaskCall, TaskIdentity
from task_coordinator.context import get_current_task
from coordinator_tests.managers import CompletionRecordingManager


class TestQ2Adapter(TestCase):
    """Exercise q2 call translation without claiming real worker behavior."""

    def test_import_and_construction_do_not_load_q2_runtime(self):
        """Importing plain adapter modules stays safe without configured Django."""
        source = (
            "import sys; "
            "from task_coordinator.q2 import Q2Adapter; "
            "from task_coordinator.config import CoordinatorConfig; "
            "from task_coordinator.manager import TaskCoordinator as AsyncManager; "
            "from task_coordinator.context import task_context; "
            "from task_coordinator.tracking import AsyncDashboardConfig; "
            "from task_coordinator.types import Completion; "
            "from django.conf import settings; "
            "Q2Adapter(); "
            "assert not settings.configured; "
            "assert not Q2Adapter.is_available(); "
            "assert 'powercrud' not in sys.modules; "
            "assert 'django_q' not in sys.modules; "
            "assert 'django_q.tasks' not in sys.modules; "
            "assert 'django_q.models' not in sys.modules"
        )
        source += """
from task_coordinator.exceptions import AsyncConfigurationError
from coordinator_tests.managers import CoordinatorAsyncManager

try:
    CoordinatorAsyncManager().validate_async_configuration()
except AsyncConfigurationError as exc:
    assert "Django settings are not configured" in str(exc), str(exc)
else:
    raise AssertionError("Explicit validation must report unconfigured Django settings")
"""
        env = os.environ.copy()
        env.pop("DJANGO_SETTINGS_MODULE", None)
        result = subprocess.run(
            [sys.executable, "-c", source],
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_q2_successful_falsey_and_dictionary_returns_are_execution_success(self):
        """Ordinary return values never imply application failure."""
        adapter = Q2Adapter()
        config = CoordinatorConfig().to_snapshot()
        identity = TaskIdentity(
            "ordinary-return",
            ManagerSpec("coordinator_tests.managers.CoordinatorAsyncManager"),
            config,
            ExecutionRef(id="ordinary-return-exec", locator={"options": {"ack_failure": False}}),
        )
        for value in (False, None, {"success": False}):
            completion = adapter.finalize_completion(
                Completion("ordinary-return", identity.execution, success=True, result=value),
                identity=identity,
            )
            self.assertTrue(completion.finality, "Any q2 successful callable return must be terminal")
            self.assertTrue(completion.success, "Falsey or success-shaped data must not change execution success")

    def test_explicit_business_failure_is_separate_from_q2_execution_success(self):
        """The explicit outcome type is the only opt-in to business failure."""
        adapter = Q2Adapter()
        identity = TaskIdentity(
            "business-failure",
            ManagerSpec("coordinator_tests.managers.CoordinatorAsyncManager"),
            CoordinatorConfig().to_snapshot(),
            ExecutionRef(id="business-failure-exec", locator={"options": {"ack_failure": False}}),
        )
        outcome = BusinessOutcome(status="failed", processed_count=0, total_count=3, errors=["refused"])
        completion = adapter.finalize_completion(
            Completion("business-failure", identity.execution, success=True, result=outcome),
            identity=identity,
        )
        self.assertTrue(completion.success, "Business failure must retain successful q2 execution")
        self.assertTrue(completion.finality, "A returned business refusal is still a terminal execution")

    def test_q2_absence_in_isolated_import_environment(self):
        """Explicit async validation diagnoses q2 when its distribution is absent."""
        site_roots = [
            Path(path)
            for path in sys.path
            if path and Path(path).is_dir() and "site-packages" in path
        ]
        self.assertTrue(site_roots, "The test process must expose an installed dependency directory")
        with tempfile.TemporaryDirectory(prefix="powercrud-no-q2-") as temp_dir:
            isolated_site = Path(temp_dir) / "site-packages"
            isolated_site.mkdir()
            for entry in site_roots[0].iterdir():
                if entry.name == "django_q" or entry.name.startswith("django_q2-"):
                    continue
                destination = isolated_site / entry.name
                try:
                    destination.symlink_to(entry, target_is_directory=entry.is_dir())
                except OSError as exc:
                    self.fail(f"Could not expose dependency {entry.name} to the isolated process: {exc}")

            source_root = Path(__file__).resolve().parents[2] / "src"
            source = f"""
import importlib.metadata
import importlib.util
import sys
sys.path[:0] = [{str(isolated_site)!r}, {str(source_root)!r}]
from task_coordinator.q2 import Q2Adapter
assert importlib.util.find_spec("django_q") is None
try:
    importlib.metadata.distribution("django-q2")
except importlib.metadata.PackageNotFoundError:
    pass
else:
    raise AssertionError("q2 distribution must be absent from the isolated environment")
assert not Q2Adapter.is_available()
"""
            result = subprocess.run(
                [sys.executable, "-I", "-S", "-c", source],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_unready_app_registry_is_reported_without_loading_broker(self):
        """Explicit q2 validation waits until Django has completed app setup."""
        from task_coordinator.exceptions import AsyncConfigurationError

        with patch("task_coordinator.q2.apps", SimpleNamespace(ready=False)):
            with self.assertRaisesRegex(AsyncConfigurationError, "app registry is not ready"):
                Q2Adapter().validate_configuration()

    def test_missing_q2_app_registration_is_targeted(self):
        """An installed q2 distribution must also be enabled in INSTALLED_APPS."""
        from django.apps import apps
        from task_coordinator.exceptions import AsyncConfigurationError

        installed_apps = [config.name for config in apps.get_app_configs() if config.name != "django_q"]
        with self.settings(INSTALLED_APPS=installed_apps):
            with self.assertRaisesRegex(AsyncConfigurationError, "missing from INSTALLED_APPS"):
                Q2Adapter().validate_configuration()

    def test_q2_missing_required_signal_is_rejected_before_submission(self):
        """Reject an installed q2 whose runtime lacks the required signals."""
        from django_q import signals

        from task_coordinator.exceptions import AsyncConfigurationError

        with patch.object(signals, "post_execute_in_worker"):
            del signals.post_execute_in_worker
            with self.assertRaisesRegex(AsyncConfigurationError, "post_execute_in_worker signals is required"):
                Q2Adapter().validate_configuration()

    def test_snapshot_completion_reconstructs_core_manager(self):
        """Snapshot submissions complete through the selected internal manager."""
        CompletionRecordingManager.completions.clear()
        CompletionRecordingManager.instances.clear()
        config = CoordinatorConfig(cache_name="default", key_namespace="completion-snapshot", progress_ttl=31)
        application_config = ("application", frozenset({1, 2}))
        task = SimpleNamespace(
            name="logical-key",
            id="execution-id",
            success=True,
            result={"ok": True},
            kwargs={
                "manager_class": (
                    f"{CompletionRecordingManager.__module__}."
                    f"{CompletionRecordingManager.__qualname__}"
                ),
                "manager_config": application_config,
                "_coordinator_config": config.to_snapshot(),
            },
        )
        adapter = Q2Adapter()
        adapter.dispatch_completion(task)
        self.assertEqual(len(CompletionRecordingManager.completions), 1)
        completion = CompletionRecordingManager.completions[0]
        self.assertEqual(completion.task_key, "logical-key")
        self.assertEqual(completion.execution.id, "execution-id")
        self.assertEqual(completion.result, {"ok": True})
        manager = CompletionRecordingManager.instances[0]
        self.assertEqual(manager.get_coordination_config().to_snapshot(), config.to_snapshot(), "Completion must use the supplied snapshot rather than suite defaults")
        self.assertIs(manager.export_manager_config(), application_config, "Core completion must retain supported Python application config")
        self.assertIs(manager._q2_adapter, adapter, "Completion reconstruction must bind the dispatching adapter")

    @patch("task_coordinator.q2.async_task")
    def test_submit_preserves_direct_call_options_and_distinct_ids(self, async_task):
        """The adapter passes the callable directly and keeps identity values apart."""
        async_task.return_value = "q2-execution-id"
        broker = object()
        worker = Mock()
        task = TaskCall(
            func=worker,
            args=(1, "value"),
            kwargs={"task_key": "logical-key", "save": True, "hook": "custom.hook"},
            task_key="logical-key",
        )
        options = {
            "hook": "task_coordinator.q2.task_completion_hook",
            "group": "bulk",
            "timeout": None,
            "sync": False,
            "cached": False,
            "broker": broker,
            "task_name": "logical-key",
            "q_options": {"timeout": 17},
        }

        ref = Q2Adapter().submit(task, options=options)

        self.assertEqual(async_task.call_args.args, (worker, 1, "value"))
        passed = async_task.call_args.kwargs
        self.assertEqual(passed["task_key"], "logical-key")
        self.assertEqual(passed["hook"], "custom.hook")
        self.assertEqual(passed["q_options"], {"timeout": 17})
        self.assertEqual(passed["timeout"], 30)
        self.assertIs(passed["broker"], broker)
        self.assertIs(passed["save"], True)
        self.assertEqual(ref.id, "q2-execution-id")
        self.assertEqual(ref.locator["cached"], False)
        self.assertEqual(ref.locator["options"]["timeout"], 17)
        self.assertNotIn("broker", ref.locator)

    @patch("task_coordinator.q2.async_task")
    def test_submit_preserves_worker_override_and_falsy_identifier(self, async_task):
        """Worker keyword collisions retain the legacy dict merge semantics."""
        async_task.return_value = None
        task = TaskCall(
            func="tests.worker",
            args=(),
            kwargs={"task_name": "worker-name", "task_key": "logical"},
            task_key="logical",
        )

        ref = Q2Adapter().submit(task, options={"task_name": "logical"})

        self.assertEqual(async_task.call_args.kwargs["task_name"], "worker-name")
        self.assertIsNone(ref.id)

    @patch("task_coordinator.q2.async_task", return_value="exec")
    def test_q_options_effective_result_route_is_recorded(self, async_task):
        """Result lookup metadata reflects q2 option overrides, including cached."""
        task = TaskCall(
            func="tests.worker", args=(), kwargs={}, task_key="logical"
        )

        ref = Q2Adapter().submit(
            task,
            options={"cached": False, "task_name": "logical", "q_options": {"cached": True, "task_name": "other"}},
        )

        self.assertFalse(async_task.call_args.kwargs["cached"])
        self.assertTrue(ref.locator["cached"])
        self.assertEqual(ref.locator["options"]["task_name"], "logical")

    @patch("task_coordinator.q2.fetch")
    def test_lookup_reports_found_missing_and_unavailable(self, fetch):
        """Lookup preserves the difference between absence and adapter failure."""
        adapter = Q2Adapter()
        fetch.return_value = SimpleNamespace(
            name="logical", id="exec", success=False, result=False
        )
        found = adapter.lookup(ExecutionRef(id="exec"), wait_ms=12)
        self.assertEqual(found.kind, "found")
        self.assertIs(found.completion.success, False)
        self.assertIs(found.completion.result, False)
        fetch.assert_called_once_with("exec", wait=12, cached=False)

        fetch.reset_mock(return_value=True, side_effect=True)
        fetch.return_value = None
        self.assertEqual(adapter.lookup(ExecutionRef(id="exec")).kind, "missing")

        fetch.side_effect = RuntimeError("backend unavailable")
        unavailable = adapter.lookup(ExecutionRef(id="exec"))
        self.assertEqual(unavailable.kind, "unavailable")
        self.assertEqual(unavailable.reason, "backend unavailable")
        with self.assertRaisesRegex(RuntimeError, "backend unavailable"):
            adapter.lookup_legacy_name("logical", raise_errors=True)

    @patch("task_coordinator.q2.fetch_cached")
    def test_cached_reference_uses_cached_lookup(self, fetch_cached):
        """Cached executions route through q2 cached result access."""
        fetch_cached.return_value = SimpleNamespace(name="logical", success=True)
        adapter = Q2Adapter()
        ref = ExecutionRef(id="exec", locator={"cached": 3600})

        lookup = adapter.lookup(ref)

        self.assertEqual(lookup.kind, "found")
        fetch_cached.assert_called_once_with("exec", broker=None)

    @patch("task_coordinator.q2.fetch_cached")
    def test_cached_reference_recreates_configured_broker(self, fetch_cached):
        """A configured factory supplies a live broker without serializing it."""
        fetch_cached.return_value = SimpleNamespace(name="logical", success=True)
        broker = object()
        factory = Mock(return_value=broker)
        adapter = Q2Adapter(broker_factory=factory)

        adapter.lookup(ExecutionRef(id="exec", locator={"cached": True}))

        factory.assert_called_once_with()
        fetch_cached.assert_called_once_with("exec", broker=broker)

    @patch("task_coordinator.q2.task_model")
    def test_legacy_name_lookup_orm_only(self, task_model):
        """Cleanup lookup uses the ORM task name query and normalized result."""
        task_model.return_value.objects.filter.return_value.first.return_value = (
            SimpleNamespace(name="logical", id="exec", success=True, result=1)
        )

        lookup = Q2Adapter().lookup_legacy_name("logical", orm_only=True)

        task_model.return_value.objects.filter.assert_called_once_with(name="logical")
        self.assertEqual(lookup.completion.result, 1)

    @patch("task_coordinator.q2.task_model")
    @patch("task_coordinator.q2.fetch")
    def test_probe_runs_and_cleans_up(self, fetch, task_model):
        """Probe result and ORM cleanup remain owned by the adapter."""
        task_model.return_value.objects.filter.return_value.delete.return_value = None
        fetch.return_value = SimpleNamespace(success=True)
        adapter = Q2Adapter()
        adapter.cluster_settings = {"orm": True}
        with patch("task_coordinator.q2.async_task", return_value="probe-id") as enqueue:
            self.assertTrue(adapter.probe(timeout_ms=50))
        enqueue.assert_called_once()
        self.assertEqual(fetch.call_args.args, ("probe-id",))
        self.assertEqual(fetch.call_args.kwargs, {"wait": 0})
        task_model.return_value.objects.filter.assert_called_once()

    @patch("task_coordinator.q2.task_model")
    @patch("task_coordinator.q2.async_task", return_value="probe-id")
    @patch("task_coordinator.q2.fetch", return_value=None)
    def test_probe_timeout_and_cleanup(self, fetch, _enqueue, task_model):
        """A timed-out probe returns false and still removes its ORM row."""
        task_model.return_value.objects.filter.return_value.delete.return_value = None
        adapter = Q2Adapter()
        adapter.cluster_settings = {"orm": True}
        with patch("task_coordinator.q2.time.perf_counter", side_effect=[0, 1]):
            self.assertFalse(adapter.probe(timeout_ms=1))
        task_model.return_value.objects.filter.assert_called_once()

    @patch("task_coordinator.q2.task_model")
    @patch("task_coordinator.q2.async_task", return_value="probe-id")
    @patch("task_coordinator.q2.fetch", return_value=SimpleNamespace(success=False))
    def test_probe_reports_worker_failure_and_cleans_up(self, _fetch, _enqueue, task_model):
        """A completed unsuccessful probe is unhealthy and still cleaned up."""
        task_model.return_value.objects.filter.return_value.delete.return_value = None
        adapter = Q2Adapter()
        adapter.cluster_settings = {"orm": True}

        self.assertFalse(adapter.probe(timeout_ms=50))

        task_model.return_value.objects.filter.assert_called_once()

