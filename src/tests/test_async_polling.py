"""PowerCRUD HTTP compatibility checks for asynchronous progress."""

import json
import uuid
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import transaction
from django.test import Client
from django.test import RequestFactory, TestCase
from django.utils import timezone

from powercrud.async_manager import AsyncManager
from powercrud.async_progress import can_access_task, progress_view, requester, submission_access_key
from task_coordinator.config import CoordinatorConfig
from task_coordinator.types import ExecutionRef, TaskIdentity


def polling_worker(task_key, **kwargs):
    """Complete a synchronous q2 delivery for the terminal polling check."""
    return "done"


def failing_polling_worker(task_key, **kwargs):
    """Return a failure containing private diagnostics for the HTTP filter test."""
    from task_coordinator.types import BusinessOutcome

    return BusinessOutcome(
        status="failed", message="private worker message", errors=["private traceback"],
        processed_count=0, total_count=2,
    )


class AsyncManagerTestMixin:
    """Clear only the isolated coordination cache around each manager test."""

    def setUp(self):
        super().setUp()
        self.async_manager = AsyncManager()
        self.async_manager.cache.clear()

    def _retain_identity(self, task_name, execution_id, **locator):
        """Retain a task-to-q2 reference for polling and cleanup contracts."""
        identity = TaskIdentity(
            task_name,
            self.async_manager.get_manager_spec(),
            self.async_manager.get_coordination_config().to_snapshot(),
            ExecutionRef(
                "q2",
                execution_id,
                {"cached": False, "result_cache": "default", "options": {"ack_failure": True},
                 "requester": [self.user._meta.label_lower, str(self.user.pk)], **locator},
            ),
        )
        self.async_manager.put_task_identity(identity)
        return identity


class TestProgressPolling(AsyncManagerTestMixin, TestCase):
    """Test progress polling classmethods (as_view and get_url)."""

    def setUp(self):
        super().setUp()
        from django.test import RequestFactory

        self.user = get_user_model().objects.create_user(username="poll-owner")
        self.factory = AuthenticatedFactory(self.user)
        self.task_name = str(uuid.uuid4())
        self.progress_data = "updating: 1/2"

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
        view = AsyncManager.as_view()
        request = self.factory.get(f"/progress/?task_name={self.task_name}")
        manager.update_progress(self.task_name, "starting update")
        starting = json.loads(view(request).content)
        self.assertEqual(starting["message"], "Preparing records for update…")
        self.assertIsNone(starting["progress"], "Preparation must not look like a processed count")

        manager.update_progress(self.task_name, self.progress_data)
        response = view(request)

        self.assertEqual(response.status_code, 200)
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
        self.assertIsNone(data["reason"])
        self.assertFalse(data["terminal"])

    def test_as_view_unknown_status(self):
        """Missing identity remains unknown and cache-only polling does not query q2."""
        with patch.object(AsyncManager, "get_task_status_nowait", side_effect=AssertionError("cache-only polling must not query q2")):
            view = AsyncManager.as_view()
            request = self.factory.get(f"/progress/?task_name={self.task_name}")
            response = view(request)

        self.assertEqual(response.status_code, 404)
        self.assertEqual(json.loads(response.content), {"error": "Task not found"})



    def test_as_view_error_handling(self):
        """Test as_view handles internal errors gracefully."""
        # Mock the get_progress method on the AsyncManager class
        with patch.object(
            AsyncManager, "get_task_identity", side_effect=Exception("Test error")
        ):
            view = AsyncManager.as_view()
            request = self.factory.get(f"/progress/?task_name={self.task_name}")
            response = view(request)

        self.assertEqual(response.status_code, 500)
        import json

        response_data = json.loads(response.content.decode("utf-8"))
        self.assertEqual(response_data, {"error": "Task status unavailable"})

    def test_progress_polling_with_manual_data(self):
        """Test end-to-end polling flow with real progress update."""

        task_id = self.async_manager.launch(polling_worker, user=self.user, execution_options={"sync": True})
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
        self._retain_identity(self.task_name, "post-execution")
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
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response_data, {"error": "Task not found"})

    def test_poll_uses_matching_reservation_when_progress_counter_is_missing(self):
        """The modal stays live while the matching job waits or runs without a progress payload."""
        from task_coordinator.reservations import Reservations

        identity = self._retain_identity(self.task_name, "missing-progress", lease_managed=True)
        reservations = Reservations(self.async_manager)
        reservations.prepare(self.task_name, identity.execution.id)
        self.async_manager.remove_progress_key(self.task_name)
        view = AsyncManager.as_view()
        request = self.factory.get("/progress/", {"task_name": self.task_name, "unknown_elapsed_ms": "30000"})

        response = view(request)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.content)["status"], "pending")

        status, _ = reservations.claim(self.task_name, identity.execution.id, False, 0)
        self.assertEqual(status, "claimed")
        response = view(request)
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.content)
        self.assertEqual(data["status"], "in_progress")
        self.assertIsNone(data["progress"])
        self.assertFalse(data["polling_stopped"])

    def test_routed_progress_permissions_and_csrf(self):
        """The public route requires ownership and CSRF for polling POST."""
        self._retain_identity(self.task_name, "http-execution")
        from django.urls import reverse

        url = reverse("powercrud:async_progress")
        client = Client(enforce_csrf_checks=True)
        self.assertEqual(client.get(url, {"task_name": self.task_name}).status_code, 404)
        other = get_user_model().objects.create_user(username="ungranted", is_superuser=True)
        client.force_login(other)
        self.assertEqual(client.get(url, {"task_name": self.task_name}).status_code, 404)
        client.force_login(self.user)
        self.assertEqual(client.get(url, {"task_name": self.task_name}).status_code, 200)
        self.assertEqual(client.post(url, {"task_name": self.task_name}).status_code, 403)
        self.assertEqual(self.client.put(url).status_code, 405)

    def test_database_pending_access_requires_matching_principal_and_row(self):
        """A pending submission's owner is resolved from the active database transaction."""
        from task_coordinator.models import PendingAccess

        config = CoordinatorConfig(enabled=True, key_namespace="pending-test", database_alias="default")
        manager = AsyncManager(coordination_config=config)
        view = progress_view(manager_factory=lambda: manager)
        request = RequestFactory().get("/progress/", {"task_name": self.task_name})
        request.user = self.user
        with transaction.atomic():
            PendingAccess.objects.create(
                namespace=config.key_namespace, task_key=self.task_name, principal=requester(self.user),
            )
            self.assertEqual(view(request).status_code, 200)
            other = RequestFactory().get("/progress/", {"task_name": self.task_name})
            other.user = get_user_model().objects.create_user(username="other-pending-owner")
            self.assertEqual(view(other).status_code, 404)
            transaction.set_rollback(True)
        self.assertEqual(view(request).status_code, 404)

    def test_stop_post_cancels_only_for_an_authorised_request_with_csrf(self):
        """A polling grant and a missing CSRF token both leave admission open."""
        from django.middleware.csrf import get_token
        from django.urls import reverse
        from task_coordinator.reservations import Reservations

        identity = self._retain_identity(
            self.task_name, "queued", lease_managed=True,
            supports_rollback_evidence=True, subject={"operation": "update"},
        )
        reservations = Reservations(self.async_manager)
        reservations.prepare(self.task_name, identity.execution.id)
        url = reverse("powercrud:async_progress")
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        post = {"action": "request_stop", "task_name": self.task_name, "execution": "queued", "attempt": ""}
        self.assertEqual(client.post(url, post).status_code, 403)
        request = RequestFactory().get(url)
        post["csrfmiddlewaretoken"] = get_token(request)
        client.cookies["csrftoken"] = request.META["CSRF_COOKIE"]
        client.force_login(get_user_model().objects.create_user(username="poll-only"))
        with patch.object(AsyncManager, "grant_async_task_access", side_effect=lambda r, i, a: a == "view_progress"):
            self.assertEqual(client.post(url, post).status_code, 404)
        client.force_login(self.user)
        response = client.post(url, post)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["lifecycle_status"], "cancelled")
        self.assertEqual(reservations.claim(self.task_name, "queued", False, 0), ("suppressed", None))

    def test_stop_only_delegate_receives_status_without_progress_details(self):
        """A stop grant can cancel the task while its progress remains private."""
        from task_coordinator.reservations import Reservations

        self._retain_identity(
            self.task_name, "queued", lease_managed=True,
            supports_rollback_evidence=True, subject={"operation": "delete"},
        )
        Reservations(self.async_manager).prepare(self.task_name, "queued")
        delegate = get_user_model().objects.create_user(username="stop-only")
        request = AuthenticatedFactory(delegate).post("/progress/", {
            "action": "request_stop", "task_name": self.task_name, "execution": "queued", "attempt": "",
        })
        with patch.object(AsyncManager, "grant_async_task_access", side_effect=lambda r, i, a: a == "request_stop"):
            response = AsyncManager.as_view()(request)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(json.loads(response.content), {"lifecycle_status": "cancelled", "stop_disposition": "accepted"})

    def test_stop_cannot_act_on_a_reservation_replaced_after_identity_lookup(self):
        """Authorising a task's prior identity cannot grant access to its replacement."""
        from task_coordinator.reservations import Reservations

        identity = self._retain_identity(
            self.task_name, "old", lease_managed=True,
            supports_rollback_evidence=True, subject={"operation": "update"},
        )
        reservations = Reservations(self.async_manager)
        reservations.prepare(self.task_name, "replacement")
        self.assertEqual(self.async_manager.request_task_stop(identity, "replacement", None), "stale")
        self.assertEqual(reservations.claim(self.task_name, "replacement", False, 0)[0], "claimed")

    def test_delegation_and_approved_details(self):
        """Grant access independently for each action and filter raw worker output."""
        delegate = get_user_model().objects.create_user(username="delegate")
        task_id = self.async_manager.launch(
            failing_polling_worker,
            user=self.user, execution_options={"sync": True},
        )
        identity = self.async_manager.get_task_identity(task_id)
        request = AuthenticatedFactory(delegate).get("/progress/", {"task_name": task_id})
        with patch.object(AsyncManager, "grant_async_task_access", side_effect=lambda req, job, action: action == "view_progress"):
            self.assertFalse(can_access_task(self.async_manager, request, identity, "request_stop"))
            with patch.object(AsyncManager, "get_async_progress_details", return_value={"code": "validation_failed"}):
                response = AsyncManager.as_view()(request)
        self.assertEqual(response.status_code, 286)
        self.assertEqual(json.loads(response.content)["outcome"]["extra"], {"code": "validation_failed"})
        self.assertNotIn(b"private", response.content)
        with patch.object(AsyncManager, "grant_async_task_access", side_effect=lambda req, job, action: action == "request_stop"):
            self.assertTrue(can_access_task(self.async_manager, request, identity, "request_stop"))
            self.assertEqual(AsyncManager.as_view()(request).status_code, 404)

    def test_reused_key_never_returns_replacement_progress(self):
        """Keep the authorised execution fixed even if the key changes during the read."""
        from dataclasses import replace

        identity = self._retain_identity(self.task_name, "authorised-execution")
        replacement = replace(identity, execution=ExecutionRef(id="replacement-execution"))
        request = self.factory.get("/progress/", {"task_name": self.task_name})
        with patch.object(AsyncManager, "get_task_identity", side_effect=[identity, replacement, replacement]):
            response = AsyncManager.as_view()(request)
        self.assertEqual(response.status_code, 404)

    def test_bulk_subject_is_retained_signed_and_available_to_delegation(self):
        """The launcher supplies a verified model and operation for either bulk task."""
        from django_q.brokers.orm import ORM
        from django_q.signing import SignedPackage

        class SubjectManager(AsyncManager):
            """Grant progress for the configured subject without granting stop."""

            def grant_async_task_access(self, request, identity, action):
                """Use the subject already bound to the retained execution."""
                subject = identity.execution.locator.get("subject") or {}
                return action == "view_progress" and subject.get("model") == "sample.book"

        delegate = get_user_model().objects.create_user(username="subject-delegate")
        broker = ORM(list_key=uuid.uuid4().hex)
        self.addCleanup(broker.purge_queue)
        for operation in ("update", "delete"):
            with self.subTest(operation=operation):
                key = self.async_manager.launch_async_task(
                    f"powercrud.tasks.bulk_{operation}_task", "sample.Book", [], self.user.pk,
                    user=self.user, sync=False, broker=broker, subject={"model": "auth.user"},
                )
                _, payload = broker.dequeue()[0]
                package = SignedPackage.loads(payload)
                identity = self.async_manager.get_task_identity(key)
                expected = {"model": "sample.book", "operation": operation}
                self.assertEqual(identity.execution.locator["subject"], expected)
                self.assertEqual(package["_coordinator_identity"]["execution"]["locator"]["subject"], expected)
                request = AuthenticatedFactory(delegate).get("/progress/", {"task_name": key})
                self.assertEqual(SubjectManager.get_url().callback(request).status_code, 200)
                self.assertFalse(can_access_task(SubjectManager(), request, identity, "request_stop"))
        self._retain_identity(self.task_name, "no-subject")
        request = AuthenticatedFactory(delegate).get("/progress/", {"task_name": self.task_name})
        self.assertEqual(SubjectManager.get_url().callback(request).status_code, 404)

    def test_temporary_submission_owner_can_poll(self):
        """Owner-bound deferred submission status remains readable before enqueue."""
        self.async_manager.cache.set(submission_access_key(self.async_manager, self.task_name), requester(self.user), 60)
        self.async_manager._record_submission_issue(self.task_name, "rejected")
        request = self.factory.get("/progress/", {"task_name": self.task_name})
        response = AsyncManager.as_view()(request)
        self.assertEqual(response.status_code, 286)
        self.assertEqual(json.loads(response.content)["reason"], "submission_rejected")


class AuthenticatedFactory(RequestFactory):
    """Exercise authenticated views directly while bypassing middleware CSRF checks."""

    def __init__(self, user):
        super().__init__()
        self.user = user

    def request(self, **request):
        """Attach the same authenticated actor to each request."""
        result = super().request(**request)
        result.user = self.user
        result._dont_enforce_csrf_checks = True
        return result


class TestProgressFactory(TestCase):
    """Check that the HTTP adapter honours an explicitly supplied factory."""

    def setUp(self):
        super().setUp()
        self.first = AsyncManager(coordination_config=CoordinatorConfig(enabled=True, cache_name="default", key_namespace="factory-first"))
        self.second = AsyncManager(coordination_config=CoordinatorConfig(enabled=True, cache_name="powercrud_async", key_namespace="factory-second"))

    def test_progress_endpoint_factory_selects_cache_and_namespace(self):
        """The bound factory must control polling even when logical keys match."""
        user = get_user_model().objects.create_user(username="factory-owner")
        for manager, execution_id in ((self.first, "factory-first-exec"), (self.second, "factory-second-exec")):
            manager.put_task_identity(TaskIdentity(
                "shared-key", manager.get_manager_spec(), manager.get_coordination_config().to_snapshot(),
                ExecutionRef(id=execution_id, locator={"requester": [user._meta.label_lower, str(user.pk)]}),
            ))
        self.first.update_progress("shared-key", "updating: 1/2")
        self.second.update_progress("shared-key", "updating: 2/2")
        request = AuthenticatedFactory(user).post("/progress/", {"task_name": "shared-key"})
        for manager, expected in ((self.first, "updating: 1/2"), (self.second, "updating: 2/2")):
            with self.subTest(expected=expected):
                response = progress_view(manager_factory=lambda: manager, template_name="still-ignored.html")(request)
                self.assertEqual(response.status_code, 200, "Live progress must retain the current response code")
                self.assertEqual(json.loads(response.content)["progress"], expected, "Polling must inspect the factory-selected location")
