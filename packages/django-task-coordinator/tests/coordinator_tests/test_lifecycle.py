"""Relocated reusable q2 lifecycle, progress, cleanup, and tracking checks."""

import json
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from coordinator_tests.managers import CoordinatorAsyncManager as AsyncManager
from coordinator_tests.managers import CoordinatorTrackingManager as ModelTrackingAsyncManager
from task_coordinator.tracking import AsyncDashboardConfig
from task_coordinator.q2 import Q2Adapter
from coordinator_tests.testapp.models import AsyncTaskRecord


class AsyncManagerTestMixin:
    """Clear only the isolated coordination cache around each manager test."""

    def setUp(self):
        super().setUp()
        self.async_manager = AsyncManager()
        self.async_manager.cache.clear()



class DummyCustomManager(AsyncManager):
    """Suite-owned custom manager used to qualify manager reconstruction."""

    pass


class TestSysFunctions(AsyncManagerTestMixin, TestCase):
    def test_cache_working(self):
        (
            self.assertTrue(self.async_manager.validate_async_cache()),
            "Async cache should be valid",
        )

    def test_q2_cluster_working(self):
        (
            self.assertTrue(self.async_manager.validate_async_qcluster()),
            "Async QCluster should be valid",
        )

    def test_async_readiness_does_not_require_a_progress_cache(self):
        """An unavailable progress backend must not fail async readiness."""
        with (
            patch.object(self.async_manager, "validate_async_configuration"),
            patch("task_coordinator.database_execution.validate_database_alias"),
            patch.object(self.async_manager, "validate_async_qcluster", return_value=True),
            patch.object(self.async_manager, "validate_async_cache") as cache,
        ):
            self.assertTrue(self.async_manager.validate_async_system())
        cache.assert_not_called()


class TestTask3LaunchPattern(AsyncManagerTestMixin, TestCase):
    """Test the Task 3 launch pattern implementation."""

    def test_resolve_manager_from_path(self):
        path = f"{DummyCustomManager.__module__}.{DummyCustomManager.__name__}"
        instance = AsyncManager.resolve_manager(path)
        self.assertIsInstance(instance, DummyCustomManager)

    def test_resolve_manager_with_config(self):
        path = "coordinator_tests.managers.CoordinatorTrackingManager"
        instance = AsyncManager.resolve_manager(
            path,
            config={"record_model_path": "coordinator_testapp.AsyncTaskRecord"},
        )
        self.assertIsInstance(instance, ModelTrackingAsyncManager)

    def test_resolve_manager_fallback(self):
        from task_coordinator.exceptions import AsyncConfigurationError

        with self.assertRaisesRegex(AsyncConfigurationError, "explicitly selected manager"):
            AsyncManager.resolve_manager("non.existent.Manager")

class TestTask3ProgressIntegration(AsyncManagerTestMixin, TestCase):
    """Test progress API integration (prep for Task 4)."""

    def test_update_progress_emits_lifecycle(self):
        task_key = "lifecycle_progress"
        self.async_manager.create_progress_key(task_key)

        with patch.object(self.async_manager, "async_task_lifecycle") as mock_lifecycle:
            self.async_manager.update_progress(task_key, "50% complete")

        mock_lifecycle.assert_called()
        kwargs = mock_lifecycle.call_args.kwargs
        self.assertEqual(kwargs["event"], "progress")
        self.assertEqual(kwargs["task_name"], task_key)
        self.assertEqual(kwargs["status"], self.async_manager.STATUSES.IN_PROGRESS)
        self.assertEqual(kwargs["message"], "50% complete")

class TestAsyncHookHelpers(TestCase):
    def test_extract_manager_class_from_dict_kwargs(self):
        task = SimpleNamespace(
            name="dummy",
            kwargs={"manager_class": "coordinator_tests.managers.CoordinatorAsyncManager"},
        )
        path, _config = Q2Adapter().extract_manager_metadata(task)
        self.assertEqual(path, "coordinator_tests.managers.CoordinatorAsyncManager")

    def test_extract_manager_class_from_serialized_kwargs(self):
        json_payload = '{"manager_class": "coordinator_tests.managers.CoordinatorAsyncManager"}'
        task = SimpleNamespace(name="dummy", kwargs=json_payload)
        path, _config = Q2Adapter().extract_manager_metadata(task)
        self.assertEqual(path, "coordinator_tests.managers.CoordinatorAsyncManager")

    def test_extract_manager_class_returns_none_for_unparseable_payload(self):
        task = SimpleNamespace(name="dummy", kwargs="not valid json")
        path, _config = Q2Adapter().extract_manager_metadata(task)
        self.assertIsNone(path)

class TestModelTrackingAsyncManager(AsyncManagerTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        AsyncTaskRecord.objects.all().delete()
        self.manager = ModelTrackingAsyncManager(
            config=AsyncDashboardConfig(record_model_path="coordinator_testapp.AsyncTaskRecord"),
        )

    def test_create_event_initialises_dashboard_record(self):
        self.manager.async_task_lifecycle(
            event="create",
            task_name="dash-create",
            user=SimpleNamespace(username="sarah"),
            affected_objects=["Book:1"],
            task_kwargs={"example": True},
            task_args=["arg1"],
            message="Task queued",
            status=AsyncTaskRecord.STATUS.PENDING,
        )

        record = AsyncTaskRecord.objects.get(task_name="dash-create")
        self.assertEqual(record.status, AsyncTaskRecord.STATUS.PENDING)
        self.assertEqual(record.user_label, "sarah")
        self.assertIn("Book:1", record.affected_objects)
        stored_kwargs = record.task_kwargs
        if isinstance(stored_kwargs, str):
            stored_kwargs = json.loads(stored_kwargs)
        self.assertEqual(stored_kwargs, {"example": True})
        self.assertEqual(record.task_args, ["arg1"])

    def test_progress_event_updates_progress_without_overwriting_message(self):
        self.manager.async_task_lifecycle(
            event="create",
            task_name="dash-progress",
            message="Queued",
            status=AsyncTaskRecord.STATUS.PENDING,
        )
        self.manager.async_task_lifecycle(
            event="progress",
            task_name="dash-progress",
            message="Working",  # should not clobber existing message
            progress_payload="50%",
        )

        record = AsyncTaskRecord.objects.get(task_name="dash-progress")
        self.assertEqual(record.status, AsyncTaskRecord.STATUS.IN_PROGRESS)
        self.assertEqual(record.progress_payload, "50%")
        self.assertEqual(record.message, "Queued")

    def test_completion_event_sets_result_and_timestamp(self):
        self.manager.async_task_lifecycle(event="create", task_name="dash-complete")
        ts = timezone.now()
        self.manager.async_task_lifecycle(
            event="complete",
            task_name="dash-complete",
            result={"count": 3},
            timestamp=ts,
        )

        record = AsyncTaskRecord.objects.get(task_name="dash-complete")
        self.assertEqual(record.status, AsyncTaskRecord.STATUS.SUCCESS)
        stored_result = record.result_payload
        if isinstance(stored_result, str):
            stored_result = json.loads(stored_result)
        self.assertEqual(stored_result, {"count": 3})
        self.assertEqual(record.completed_at, ts)

    def test_fail_event_marks_failure_and_preserves_timestamp(self):
        self.manager.async_task_lifecycle(event="create", task_name="dash-fail")
        ts = timezone.now()
        self.manager.async_task_lifecycle(
            event="fail",
            task_name="dash-fail",
            result="boom",
            message="Exploded",
            timestamp=ts,
        )

        record = AsyncTaskRecord.objects.get(task_name="dash-fail")
        self.assertEqual(record.status, AsyncTaskRecord.STATUS.FAILED)
        self.assertEqual(record.result_payload, "boom")
        self.assertEqual(record.failed_at, ts)
        self.assertEqual(record.message, "Exploded")

    def test_cleanup_event_marks_flag_without_status_regression(self):
        self.manager.async_task_lifecycle(event="create", task_name="dash-cleanup")
        self.manager.async_task_lifecycle(event="complete", task_name="dash-cleanup")
        self.manager.async_task_lifecycle(event="cleanup", task_name="dash-cleanup")

        record = AsyncTaskRecord.objects.get(task_name="dash-cleanup")
        self.assertTrue(record.cleaned_up)
        self.assertEqual(record.status, AsyncTaskRecord.STATUS.SUCCESS)

    def test_custom_formatters_are_applied(self):
        def format_user(user):
            return getattr(user, "email", "")

        def format_affected(objs):
            return "|".join(str(x) for x in objs) if objs else ""

        manager = ModelTrackingAsyncManager(
            config=AsyncDashboardConfig(
                record_model_path="coordinator_testapp.AsyncTaskRecord",
                format_user=format_user,
                format_affected=format_affected,
                format_payload=lambda payload: {"wrapped": payload},
            )
        )
        payload = {"key": "value"}
        manager.async_task_lifecycle(
            event="create",
            task_name="dash-format",
            user=SimpleNamespace(email="user@example.com"),
            affected_objects=["A", "B"],
            task_kwargs=payload,
        )

        record = AsyncTaskRecord.objects.get(task_name="dash-format")
        self.assertEqual(record.user_label, "user@example.com")
        self.assertEqual(record.affected_objects, "A|B")
        self.assertEqual(record.task_kwargs, {"wrapped": payload})
