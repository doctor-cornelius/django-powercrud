"""PowerCRUD HTTP compatibility checks for asynchronous progress."""

import json
import uuid
from unittest.mock import patch

from django.test import RequestFactory, TestCase
from django.utils import timezone

from powercrud.async_manager import AsyncManager
from powercrud.async_progress import progress_view
from task_coordinator.config import CoordinatorConfig
from task_coordinator.types import ExecutionRef, TaskIdentity


def polling_worker(task_key, **kwargs):
    """Complete a synchronous q2 delivery for the terminal polling check."""
    return "done"


class AsyncManagerTestMixin:
    """Clear only the isolated coordination cache around each manager test."""

    def setUp(self):
        super().setUp()
        self.async_manager = AsyncManager()
        self.async_manager.cache.clear()

    def _retain_identity(self, task_name, execution_id):
        """Retain a task-to-q2 reference for polling and cleanup contracts."""
        identity = TaskIdentity(
            task_name,
            self.async_manager.get_manager_spec(),
            self.async_manager.get_coordination_config().to_snapshot(),
            ExecutionRef(
                "q2",
                execution_id,
                {"cached": False, "result_cache": "default", "options": {"ack_failure": True}},
            ),
        )
        self.async_manager.put_task_identity(identity)
        return identity


class TestProgressPolling(AsyncManagerTestMixin, TestCase):
    """Test progress polling classmethods (as_view and get_url)."""

    def setUp(self):
        super().setUp()
        from django.test import RequestFactory

        self.factory = RequestFactory()
        self.task_name = str(uuid.uuid4())
        self.progress_data = '{"percent": 50, "message": "Processing books"}'

    def test_as_view_missing_task_name(self):
        """Test as_view returns 400 when task_name is missing."""
        view = AsyncManager.as_view()
        request = self.factory.get("/progress/")
        response = view(request)

        self.assertEqual(response.status_code, 400)
        # JsonResponse doesn't have .json() method, need to parse content
        import json

        response_data = json.loads(response.content.decode("utf-8"))
        self.assertEqual(response_data, {"error": "task_name required"})

    def test_as_view_with_progress_data(self):
        """Test as_view returns progress when available."""
        # Setup progress data
        manager = AsyncManager()
        self._retain_identity(self.task_name, "progress-view-execution")
        manager.update_progress(self.task_name, self.progress_data)

        view = AsyncManager.as_view()
        request = self.factory.get(f"/progress/?task_name={self.task_name}")
        response = view(request)

        self.assertEqual(response.status_code, 200)
        import json

        data = json.loads(response.content.decode("utf-8"))
        self.assertEqual(data["status"], "in_progress")
        self.assertEqual(data["progress"], self.progress_data)
        self.assertEqual(data["poll_interval"], 1000)

    def test_as_view_no_progress_fallback_status(self):
        """Retained terminal evidence completes cache-only polling."""
        identity = self._retain_identity(self.task_name, "finished-view-execution")
        self.async_manager.mark_task_finished(identity, finished_at=timezone.now())
        with patch.object(AsyncManager, "get_task_status_nowait", side_effect=AssertionError("cache-only polling must not query q2")):
            view = AsyncManager.as_view()
            request = self.factory.get(f"/progress/?task_name={self.task_name}")
            response = view(request)

        self.assertEqual(response.status_code, 200)
        import json

        data = json.loads(response.content.decode("utf-8"))
        self.assertEqual(data["status"], "unknown")
        self.assertEqual(data["reason"], "retention_only_outcome_unavailable")
        self.assertFalse(data["terminal"])

    def test_as_view_unknown_status(self):
        """Missing identity remains unknown and cache-only polling does not query q2."""
        with patch.object(AsyncManager, "get_task_status_nowait", side_effect=AssertionError("cache-only polling must not query q2")):
            view = AsyncManager.as_view()
            request = self.factory.get(f"/progress/?task_name={self.task_name}")
            response = view(request)

        self.assertEqual(response.status_code, 200)
        import json

        data = json.loads(response.content.decode("utf-8"))
        self.assertEqual(data["status"], "unknown")
        self.assertIsNone(data["progress"])
        self.assertIn("poll_interval", data)



    def test_as_view_error_handling(self):
        """Test as_view handles internal errors gracefully."""
        # Mock the get_progress method on the AsyncManager class
        with patch.object(
            AsyncManager, "get_progress", side_effect=Exception("Test error")
        ):
            view = AsyncManager.as_view()
            request = self.factory.get(f"/progress/?task_name={self.task_name}")
            response = view(request)

        self.assertEqual(response.status_code, 200)
        import json

        response_data = json.loads(response.content.decode("utf-8"))
        self.assertEqual(response_data["status"], "unknown")

    def test_progress_polling_with_manual_data(self):
        """Test end-to-end polling flow with real progress update."""

        task_id = self.async_manager.launch(polling_worker, execution_options={"sync": True})
        self.async_manager.update_progress(task_id, self.progress_data)

        # Now test the view with this task_id
        view = AsyncManager.as_view()
        request = self.factory.get(f"/progress/?task_name={task_id}")
        response = view(request)

        self.assertEqual(response.status_code, 286)
        import json

        data = json.loads(response.content.decode("utf-8"))
        self.assertEqual(data["status"], "success")
        self.assertTrue(data["terminal"])

    def test_as_view_post_method(self):
        """Test as_view works with POST requests (for hx-vals)."""
        manager = AsyncManager()
        manager.update_progress(self.task_name, self.progress_data)
        view = AsyncManager.as_view()
        request = self.factory.post("/progress/", {"task_name": self.task_name})
        response = view(request)

        self.assertEqual(response.status_code, 200)  # Should work with POST data
        import json

        response_data = json.loads(response.content.decode("utf-8"))
        self.assertEqual(response_data["task_name"], self.task_name)

    def test_poll_interval_adaptive(self):
        """Test adaptive poll_interval based on status."""
        # Test in_progress (1000ms)
        manager = AsyncManager()
        identity = self._retain_identity(self.task_name, "adaptive-poll-execution")
        manager.update_progress(self.task_name, self.progress_data)
        view = AsyncManager.as_view()
        request = self.factory.get(f"/progress/?task_name={self.task_name}")
        response = view(request)
        import json

        response_data = json.loads(response.content.decode("utf-8"))
        self.assertIn("poll_interval", response_data)

        # Test pending state (should continue polling)
        manager.remove_progress_key(self.task_name)
        manager.create_progress_key(self.task_name)
        request = self.factory.get(f"/progress/?task_name={self.task_name}")
        response = view(request)
        response_data = json.loads(response.content.decode("utf-8"))
        self.assertEqual(response_data["status"], "pending")
        self.assertIn("poll_interval", response_data)
        self.assertEqual(response_data["poll_interval"], 1000)

        # Test success (terminal state)
        manager.remove_progress_key(self.task_name)
        self.async_manager.mark_task_finished(identity, finished_at=timezone.now())
        with patch.object(AsyncManager, "get_task_status_nowait", side_effect=AssertionError("cache-only polling must not query q2")):
            response = view(request)
            response_data = json.loads(response.content.decode("utf-8"))
            self.assertEqual(response_data["status"], "unknown")
            self.assertFalse(response_data["terminal"])
            self.assertEqual(response.status_code, 200)

        # Test unknown after identity loss - q2 is not queried to fill the gap.
        from task_coordinator.state import identity_key

        self.async_manager.cache.delete(
            identity_key(self.async_manager.get_coordination_config(), self.task_name)
        )
        with patch.object(AsyncManager, "get_task_status_nowait", side_effect=AssertionError("cache-only polling must not query q2")):
            response = view(request)
            response_data = json.loads(response.content.decode("utf-8"))
            self.assertEqual(response_data["status"], "unknown")
            self.assertIn("poll_interval", response_data)


class TestProgressFactory(TestCase):
    """Check that the HTTP adapter honours an explicitly supplied factory."""

    def setUp(self):
        super().setUp()
        self.first = AsyncManager(coordination_config=CoordinatorConfig(enabled=True, cache_name="default", key_namespace="factory-first"))
        self.second = AsyncManager(coordination_config=CoordinatorConfig(enabled=True, cache_name="powercrud_async", key_namespace="factory-second"))

    def test_progress_endpoint_factory_selects_cache_and_namespace(self):
        """The bound factory must control polling even when logical keys match."""
        self.first.update_progress("shared-key", "first location")
        self.second.update_progress("shared-key", "second location")
        for manager, execution_id in ((self.first, "factory-first-exec"), (self.second, "factory-second-exec")):
            manager.put_task_identity(TaskIdentity(
                "shared-key", manager.get_manager_spec(), manager.get_coordination_config().to_snapshot(),
                ExecutionRef(id=execution_id),
            ))
        request = RequestFactory().post("/progress/", {"task_name": "shared-key"})
        for manager, expected in ((self.first, "first location"), (self.second, "second location")):
            with self.subTest(expected=expected):
                response = progress_view(manager_factory=lambda: manager, template_name="still-ignored.html")(request)
                self.assertEqual(response.status_code, 200, "Live progress must retain the current response code")
                self.assertEqual(json.loads(response.content)["progress"], expected, "Polling must inspect the factory-selected location")
