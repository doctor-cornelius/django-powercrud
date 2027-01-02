from django.conf import settings
from django.db import transaction
from django.test import TestCase, RequestFactory, TransactionTestCase
from django.utils import timezone
from django.urls import reverse
from datetime import date
from multiprocessing import Value
from queue import Queue
import uuid
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model

from powercrud.async_context import task_context
from powercrud import tasks
from powercrud.async_outcomes import BusinessOutcome
from powercrud.bulk_persistence import BulkUpdateExecutionContext

from sample.async_manager import SampleAsyncManager
from sample.backends import BookBulkUpdateBackend
from sample.forms import BookForm
from sample.models import AsyncTaskRecord, Author, Book, Genre
from sample.services import BookBulkUpdateService, BookWriteService
from sample.views import BookCRUDView, PowerFieldBookCRUDView, SyncBookCRUDView


def _login_sample_manager(client):
    """Authenticate the client as the sample manager user."""
    return client.post(reverse("sample:demo-login", args=["manager"]))


class SampleAsyncDashboardTests(TestCase):
    def setUp(self):
        self.manager = SampleAsyncManager()

    def test_create_event_persists_record(self):
        self.manager.async_task_lifecycle(
            event="create",
            task_name="task-create",
            display_title="Bulk edit pages on 2 books",
            user="alice",
            affected_objects=["Book:1", "Book:2"],
            task_kwargs={"foo": "bar"},
            status=AsyncTaskRecord.STATUS.PENDING,
            message="Task queued",
        )
        record = AsyncTaskRecord.objects.get(task_name="task-create")
        self.assertEqual(record.status, AsyncTaskRecord.STATUS.PENDING)
        self.assertEqual(record.user_label, "alice")
        self.assertIn("Book:1", record.affected_objects)
        self.assertEqual(record.task_kwargs, {"foo": "bar"})
        self.assertEqual(record.job_title, "Bulk edit pages on 2 books")

    def test_create_event_maps_display_title(self):
        from powercrud.async_dashboard import AsyncDashboardConfig

        manager = SampleAsyncManager(config=AsyncDashboardConfig(
            record_model_path="sample.AsyncTaskRecord",
            field_map={"display_title": "message"},
        ))
        manager.async_task_lifecycle("create", "mapped-title", display_title="Rebuild catalogue")
        record = AsyncTaskRecord.objects.get(task_name="mapped-title")
        self.assertEqual(record.message, "Rebuild catalogue", "Tracking should use the mapped title column.")
        self.assertEqual(record.job_title, f"Job #{record.pk}", "Blank titles should use the row reference.")

    def test_create_event_stores_django_user(self):
        user = get_user_model().objects.create_user(
            username="bulkuser",
            email="bulkuser@example.com",
            password="testpass123",
        )

        self.manager.async_task_lifecycle(
            event="create",
            task_name="task-django-user",
            user=user,
            affected_objects=["Book:5"],
            task_kwargs={"example": True},
            status=AsyncTaskRecord.STATUS.PENDING,
            message="Task queued",
        )

        record = AsyncTaskRecord.objects.get(task_name="task-django-user")
        self.assertEqual(record.user_label, "bulkuser")

    def test_create_event_marks_anonymous(self):
        self.manager.async_task_lifecycle(
            event="create",
            task_name="task-anon",
            user=None,
            affected_objects=["Book:9"],
            task_kwargs={},
            status=AsyncTaskRecord.STATUS.PENDING,
            message="Task queued",
        )

        record = AsyncTaskRecord.objects.get(task_name="task-anon")
        self.assertEqual(record.user_label, "Anonymous")

    def test_progress_event_updates_status(self):
        self.manager.async_task_lifecycle(event="create", task_name="task-progress")
        self.manager.async_task_lifecycle(
            event="progress",
            task_name="task-progress",
            progress_payload="Working",
            message="Working",
            status=AsyncTaskRecord.STATUS.IN_PROGRESS,
        )
        record = AsyncTaskRecord.objects.get(task_name="task-progress")
        self.assertEqual(record.status, AsyncTaskRecord.STATUS.IN_PROGRESS)
        self.assertEqual(record.progress_payload, "Working")

    def test_complete_event_marks_finished(self):
        self.manager.async_task_lifecycle(event="create", task_name="task-complete")
        before = timezone.now()
        self.manager.async_task_lifecycle(
            event="complete",
            task_name="task-complete",
            result="done",
            message="All done",
            status=AsyncTaskRecord.STATUS.SUCCESS,
            timestamp=before,
        )
        record = AsyncTaskRecord.objects.get(task_name="task-complete")
        self.assertEqual(record.status, AsyncTaskRecord.STATUS.SUCCESS)
        self.assertEqual(record.result_payload, "done")
        self.assertIsNotNone(record.completed_at)

    def test_fail_event_marks_failed(self):
        self.manager.async_task_lifecycle(event="create", task_name="task-fail")
        failed_at = timezone.now()
        self.manager.async_task_lifecycle(
            event="fail",
            task_name="task-fail",
            message="Boom",
            result="traceback",
            status=AsyncTaskRecord.STATUS.FAILED,
            timestamp=failed_at,
        )
        record = AsyncTaskRecord.objects.get(task_name="task-fail")
        self.assertEqual(record.status, AsyncTaskRecord.STATUS.FAILED)
        self.assertEqual(record.result_payload, "traceback")
        self.assertEqual(record.failed_at, failed_at)

    def test_cleanup_event_sets_flag_without_overwriting_status(self):
        self.manager.async_task_lifecycle(event="create", task_name="task-cleanup")
        self.manager.async_task_lifecycle(
            event="complete",
            task_name="task-cleanup",
            status=AsyncTaskRecord.STATUS.SUCCESS,
            result=True,
        )
        self.manager.async_task_lifecycle(
            event="cleanup",
            task_name="task-cleanup",
            status=None,
        )
        record = AsyncTaskRecord.objects.get(task_name="task-cleanup")
        self.assertTrue(record.cleaned_up)
        self.assertEqual(record.status, AsyncTaskRecord.STATUS.SUCCESS)

    def test_progress_event_preserves_existing_message(self):
        self.manager.async_task_lifecycle(
            event="create",
            task_name="task-progress-message",
            message="Initial queue",
            status=AsyncTaskRecord.STATUS.PENDING,
        )
        self.manager.async_task_lifecycle(
            event="progress",
            task_name="task-progress-message",
            progress_payload="Working",
            message="Working",
            status=AsyncTaskRecord.STATUS.IN_PROGRESS,
        )
        record = AsyncTaskRecord.objects.get(task_name="task-progress-message")
        self.assertEqual(record.status, AsyncTaskRecord.STATUS.IN_PROGRESS)
        self.assertEqual(record.message, "Initial queue")
        self.assertEqual(record.progress_payload, "Working")

    def test_async_task_detail_view_renders(self):
        record = AsyncTaskRecord.objects.create(
            task_name="task-detail", status=AsyncTaskRecord.STATUS.PENDING
        )
        response = self.client.get(
            reverse("sample:async-dashboard-detail", args=[record.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "task-detail")

    def test_async_task_detail_shows_terminal_failure_and_reason(self):
        """The task detail should show a saved failure and its useful error text."""
        record = AsyncTaskRecord.objects.create(
            task_name="task-detail-failed",
            status=AsyncTaskRecord.STATUS.FAILED,
            message="Update failed",
            result_payload={"errors": [{"message": "Sample validation refused the update"}]},
        )

        response = self.client.get(
            reverse("sample:async-dashboard-detail", args=[record.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Failed")
        self.assertContains(response, "Sample validation refused the update")


class SampleAsyncContextDemoTests(TestCase):
    def setUp(self):
        with patch("sample.models.time.sleep", return_value=None):
            self.author = Author.objects.create(
                name="Author", bio="", birth_date=date(2000, 1, 1)
            )
            self.genre = Genre.objects.create(name="Genre", description="")
            self.book = Book.objects.create(
                title="Demo Book",
                author=self.author,
                published_date=date.today(),
                bestseller=False,
                isbn=str(uuid.uuid4())[:17],
                pages=100,
            )
        self.book.genres.add(self.genre)

    def test_book_save_streams_progress_inside_context(self):
        manager_instance = Mock()
        with task_context(
            "demo-task", "sample.async_manager.SampleAsyncManager", manager=manager_instance
        ):
            with (
                patch("sample.models.register_descendant_conflicts") as mock_register,
                patch("sample.models.time.sleep", return_value=None),
            ):
                self.book.save()

        mock_register.assert_called_once_with("sample.Genre", [self.genre.id])
        manager_instance.update_progress.assert_called()
        args, kwargs = manager_instance.update_progress.call_args
        self.assertEqual(args[0], "demo-task")
        self.assertIn("processed child", args[1])
        self.assertTrue(
            all(call.args[0] == "demo-task" for call in manager_instance.update_progress.call_args_list),
            "Every child progress update should keep the parent task key.",
        )

    def test_book_save_without_context_runs_normally(self):
        with (
            patch("sample.models.register_descendant_conflicts") as mock_register,
            patch("sample.models.AsyncManager") as mock_manager_cls,
            patch("sample.models.time.sleep", return_value=None) as mock_sleep,
        ):
            self.book.save()

        mock_register.assert_not_called()
        mock_manager_cls.assert_not_called()
        mock_sleep.assert_called()

    def test_sample_record_conflict_clears_after_task_releases_reservation(self):
        """Reject the same edit while locked and save it after release."""
        from powercrud.task_coordinator.database_resources import resource_key
        from powercrud.task_coordinator.models import Resource

        self.enterContext(self.settings(TASK_COORDINATOR_DATABASE_ALIAS="default"))
        _login_sample_manager(self.client)
        manager = SampleAsyncManager()
        reservation = Resource.objects.create(
            pk=resource_key(manager.conflict_model_prefix, Book._meta.label_lower, self.book.pk),
            execution_id=uuid.uuid4().hex,
            generation=uuid.uuid4(),
        )
        url = reverse("sample:bigbook-update", args=[self.book.pk])
        payload = {
            "title": "Edited book",
            "author": self.author.pk,
            "published_date": self.book.published_date.isoformat(),
            "pages": self.book.pages,
            "isbn": self.book.isbn,
        }
        blocked = self.client.post(url, payload)
        self.assertContains(blocked, "bulk operation in progress", status_code=409)
        self.book.refresh_from_db()
        self.assertEqual(self.book.title, "Demo Book", "A conflict must leave the book unchanged.")

        Resource.objects.filter(pk=reservation.pk).update(execution_id=None, generation=None)
        accepted = self.client.post(url, payload)
        self.assertEqual(accepted.status_code, 302)
        self.book.refresh_from_db()
        self.assertEqual(self.book.title, payload["title"], "The edit should save after release.")


class SampleBookFormDependencyTests(TestCase):
    """Validate sample view behavior for author-dependent genre constraints."""

    def setUp(self):
        self.author_a = Author.objects.create(name="Author A")
        self.author_b = Author.objects.create(name="Author B")
        self.genre_a = Genre.objects.create(name="Genre A")
        self.genre_b = Genre.objects.create(name="Genre B")
        self.author_a.genres.add(self.genre_a)
        self.author_b.genres.add(self.genre_b)

        self.book_a = Book.objects.create(
            title="Book A",
            author=self.author_a,
            published_date=date(2024, 1, 1),
            bestseller=False,
            isbn="9788888800001",
            pages=120,
        )
        self.book_a.genres.set([self.genre_a])

        self.book_b = Book.objects.create(
            title="Book B",
            author=self.author_b,
            published_date=date(2024, 1, 2),
            bestseller=False,
            isbn="9788888800002",
            pages=130,
        )
        self.book_b.genres.set([self.genre_b])

    def _build_book_view(self, method="get"):
        request_factory = RequestFactory()
        request = getattr(request_factory, method)("/")
        view = BookCRUDView()
        view.request = request
        return view

    def test_book_view_filters_genres_from_posted_author(self):
        view = self._build_book_view(method="post")
        form = view._finalize_form(
            view.get_form_class()(
                data={
                    "title": self.book_a.title,
                    "author": str(self.author_b.pk),
                    "published_date": "2024-01-01",
                    "isbn": self.book_a.isbn,
                    "pages": str(self.book_a.pages),
                    "bestseller": "",
                },
                instance=self.book_a,
            )
        )

        genre_ids = list(form.fields["genres"].queryset.values_list("id", flat=True))
        self.assertIn(
            self.genre_b.pk,
            genre_ids,
            "BookCRUDView should include genres explicitly assigned to the posted author.",
        )
        self.assertNotIn(
            self.genre_a.pk,
            genre_ids,
            "BookCRUDView should exclude genres not assigned to the posted author.",
        )

    def test_book_view_filters_genres_from_instance_when_unbound(self):
        """Unbound forms should use instance author to scope genre choices."""
        view = self._build_book_view()
        form = view._finalize_form(view.get_form_class()(instance=self.book_a))

        genre_ids = list(form.fields["genres"].queryset.values_list("id", flat=True))
        self.assertIn(
            self.genre_a.pk,
            genre_ids,
            "Unbound BookCRUDView forms should include genres assigned to the instance author.",
        )
        self.assertNotIn(
            self.genre_b.pk,
            genre_ids,
            "Unbound BookCRUDView forms should exclude genres from other authors.",
        )

    def test_book_view_genres_field_is_optional(self):
        """Genres should be optional when author-scoped choices are empty."""
        author_without_genres = Author.objects.create(name="Author Without Genres")
        view = self._build_book_view(method="post")
        form = view._finalize_form(
            view.get_form_class()(
                data={
                    "title": "No Genres Book",
                    "author": str(author_without_genres.pk),
                    "published_date": "2024-01-03",
                    "isbn": "9788888800003",
                    "pages": "99",
                    "bestseller": "",
                }
            )
        )

        self.assertFalse(
            form.fields["genres"].required,
            "BookCRUDView forms should keep genres optional to allow save when no scoped genres exist.",
        )
        self.assertTrue(
            form.is_valid(),
            "BookCRUDView forms should validate without genres when the selected author has no available genre options.",
        )


class SamplePersistenceTutorialHelperTests(TestCase):
    """Exercise the sample helper classes used by the advanced tutorials."""

    def setUp(self):
        """Create sample book data used by the tutorial helper tests."""
        self.author = Author.objects.create(name="Tutorial Author")
        self.genre = Genre.objects.create(name="Tutorial Genre")
        self.author.genres.add(self.genre)

    def test_tutorial_helpers_can_be_imported_and_instantiated(self):
        """Sample tutorial helpers should remain importable for docs examples."""
        write_service = BookWriteService()
        bulk_service = BookBulkUpdateService()
        backend = BookBulkUpdateBackend()

        self.assertIsInstance(
            write_service,
            BookWriteService,
            "BookWriteService should be importable and instantiable for tutorial examples.",
        )
        self.assertIsInstance(
            bulk_service,
            BookBulkUpdateService,
            "BookBulkUpdateService should be importable and instantiable for tutorial examples.",
        )
        self.assertIsInstance(
            backend,
            BookBulkUpdateBackend,
            "BookBulkUpdateBackend should be importable and instantiable for tutorial examples.",
        )

    def test_book_write_service_saves_book_and_many_to_many_values(self):
        """The sample write service should persist the book and related genres."""
        form = BookForm(
            data={
                "title": "Tutorial Save",
                "author": str(self.author.pk),
                "genres": [str(self.genre.pk)],
                "published_date": "2024-01-05",
                "bestseller": "",
                "isbn": "9788888800099",
                "pages": "111",
                "description": "Saved via tutorial helper",
            }
        )

        self.assertTrue(
            form.is_valid(),
            f"BookForm should validate in the tutorial helper test. Errors: {form.errors}",
        )

        book = BookWriteService().save_book(form=form, mode="form")

        self.assertIsNotNone(
            book.pk,
            "BookWriteService.save_book should return a saved Book instance with a primary key.",
        )
        self.assertEqual(
            list(book.genres.values_list("pk", flat=True)),
            [self.genre.pk],
            "BookWriteService.save_book should call form.save_m2m() so the selected genres are persisted.",
        )

    def test_book_bulk_update_backend_delegates_to_service_with_context(self):
        """The sample backend should forward context and progress callback unchanged."""
        backend = BookBulkUpdateBackend()
        queryset = Book.objects.none()
        progress_callback = Mock()
        context = BulkUpdateExecutionContext(
            mode="async",
            task_name="tutorial-task",
            user_id=123,
        )
        expected_result = {"success": True, "success_records": 2, "errors": []}

        with patch.object(
            BookBulkUpdateService,
            "apply",
            return_value=expected_result,
        ) as mock_apply:
            result = backend.persist_bulk_update(
                queryset=queryset,
                bulk_fields=["title"],
                fields_to_update=["title"],
                field_data=[{"field_name": "title", "value": "Updated"}],
                context=context,
                progress_callback=progress_callback,
            )

        self.assertEqual(
            result,
            expected_result,
            "BookBulkUpdateBackend.persist_bulk_update should return the result from BookBulkUpdateService.apply unchanged.",
        )
        mock_apply.assert_called_once()
        _, kwargs = mock_apply.call_args
        self.assertIs(
            kwargs["context"],
            context,
            "BookBulkUpdateBackend.persist_bulk_update should forward the execution context to BookBulkUpdateService.apply.",
        )
        self.assertIs(
            kwargs["progress_callback"],
            progress_callback,
            "BookBulkUpdateBackend.persist_bulk_update should forward the progress callback to BookBulkUpdateService.apply.",
        )

    def test_book_bulk_update_service_returns_demo_validation_error_payload(self):
        """The sample bulk service should expose a real handled validation-error example."""
        book = Book.objects.create(
            title=Book.BULK_VALIDATION_SAMPLE_TITLE,
            author=self.author,
            published_date=date(2024, 1, 6),
            bestseller=False,
            isbn="9788888800100",
            pages=112,
            description="Bulk validation sample",
        )
        book.genres.add(self.genre)

        result = BookBulkUpdateService().apply(
            queryset=Book.objects.filter(pk=book.pk),
            bulk_fields=["bestseller"],
            fields_to_update=["bestseller"],
            field_data=[
                {
                    "field": "bestseller",
                    "value": "true",
                    "info": {
                        "type": "BooleanField",
                        "is_relation": False,
                        "is_m2m": False,
                        "verbose_name": "bestseller",
                    },
                }
            ],
            context=BulkUpdateExecutionContext(mode="sync"),
        )

        self.assertEqual(
            result,
            {
                "success": False,
                "success_records": 0,
                "errors": [
                    (
                        "bestseller",
                        [
                            (
                                "Bulk Validation Sample Book refuses bulk bestseller "
                                "promotion to demonstrate handled validation errors."
                            )
                        ],
                    )
                ],
            },
            "BookBulkUpdateService should return the standard handled bulk error payload for the sample validation rule.",
        )
        book.refresh_from_db()
        self.assertFalse(
            book.bestseller,
            "BookBulkUpdateService should not persist the sample bestseller change when the demo validation rule blocks it.",
        )

    def test_book_bulk_update_backend_returns_demo_validation_error_in_async_mode(self):
        """The sample async backend should reuse the same handled validation rule."""
        book = Book.objects.create(
            title=Book.BULK_VALIDATION_SAMPLE_TITLE,
            author=self.author,
            published_date=date(2024, 1, 8),
            bestseller=False,
            isbn="9788888800102",
            pages=114,
            description="Async bulk validation sample",
        )
        book.genres.add(self.genre)

        result = BookBulkUpdateBackend().persist_bulk_update(
            queryset=Book.objects.filter(pk=book.pk),
            bulk_fields=["bestseller"],
            fields_to_update=["bestseller"],
            field_data=[
                {
                    "field": "bestseller",
                    "value": "true",
                    "info": {
                        "type": "BooleanField",
                        "is_relation": False,
                        "is_m2m": False,
                        "verbose_name": "bestseller",
                    },
                }
            ],
            context=BulkUpdateExecutionContext(mode="async", task_name="sample-task"),
        )

        self.assertEqual(
            result["success"],
            False,
            "BookBulkUpdateBackend should surface the demo validation refusal unchanged when running in async mode.",
        )
        self.assertEqual(
            result["success_records"],
            0,
            "BookBulkUpdateBackend should report zero successful updates when the demo validation rule blocks the batch.",
        )
        self.assertEqual(
            result["errors"][0][0],
            "bestseller",
            "BookBulkUpdateBackend should preserve the generic error label returned by the shared sample service.",
        )
        book.refresh_from_db()
        self.assertFalse(
            book.bestseller,
            "BookBulkUpdateBackend should not persist the blocked bestseller change in async mode.",
        )

    def test_books_demo_persistence_configuration(self):
        """Keep the custom backend off the background Books routes."""
        for view in (BookCRUDView, PowerFieldBookCRUDView):
            self.assertTrue(view.bulk_async, "The background demo must enable async bulk operations.")
            self.assertIsNone(view.bulk_update_persistence_backend_path, "Background Books must use built-in persistence.")
        self.assertFalse(SyncBookCRUDView.bulk_async, "The custom-backend demo must run synchronously.")

    def test_async_bulk_update_task_reports_failure_for_sample_validation_rule(self):
        """The async worker should fail the task when the sample backend rejects the batch."""
        book = Book.objects.create(
            title=Book.BULK_VALIDATION_SAMPLE_TITLE,
            author=self.author,
            published_date=date(2024, 1, 9),
            bestseller=False,
            isbn="9788888800103",
            pages=115,
            description="Worker bulk validation sample",
        )
        book.genres.add(self.genre)
        manager = Mock()

        with patch.object(
            tasks.AsyncManager,
            "resolve_manager",
            classmethod(lambda cls, manager_class_path=None, config=None: manager),
        ):
            result = tasks.bulk_update_task(
                "sample.Book",
                selected_ids=[book.pk],
                user_id=77,
                bulk_fields=["bestseller"],
                fields_to_update=["bestseller"],
                field_data=[
                    {
                        "field": "bestseller",
                        "value": "true",
                        "info": {
                            "type": "BooleanField",
                            "is_relation": False,
                            "is_m2m": False,
                            "verbose_name": "bestseller",
                        },
                    }
                ],
                task_key="sample-bulk-task",
                manager_class="sample.async_manager.SampleAsyncManager",
                bulk_update_persistence_backend_path=(
                    "sample.backends.BookBulkUpdateBackend"
                ),
            )

        self.assertEqual(
            result.status,
            "failed",
            "bulk_update_task should report a failed business outcome when the sample async backend returns a handled validation refusal.",
        )
        self.assertIsInstance(result, BusinessOutcome, "The worker must opt into the explicit business outcome contract.")
        self.assertEqual(result.processed_count, 0, "A rolled back sample batch must report zero committed updates.")
        self.assertEqual(result.total_count, 1, "The outcome should preserve the submitted batch size.")
        self.assertTrue(
            any(
                "refuses bulk bestseller promotion" in str(error)
                for error in result.errors
            ),
            "The failed business outcome should retain the sample validation reason.",
        )
        manager.update_progress.assert_any_call(
            "sample-bulk-task",
            "starting update",
        )
        self.assertTrue(
            any(
                "failed update" in call.args[1]
                for call in manager.update_progress.call_args_list
            ),
            "bulk_update_task should report a failed update progress message when the sample async backend rejects the batch.",
        )
        book.refresh_from_db()
        self.assertFalse(
            book.bestseller,
            "bulk_update_task should leave the blocked bestseller value unchanged when the sample async backend rejects the batch.",
        )


class SampleGenreDeleteRefusalTests(TestCase):
    """Exercise the sample app's handled single-delete refusal demonstration."""

    def test_protected_sample_genre_delete_keeps_modal_open_with_error(self):
        """Protected sample genres should demonstrate modal-safe delete refusal handling."""
        protected_genre = Genre.objects.create(
            name=Genre.PROTECTED_SAMPLE_NAME,
            description="Demo row for handled delete refusals.",
        )

        response = self.client.post(
            reverse("sample:genre-delete", args=[protected_genre.pk]),
            HTTP_HX_REQUEST="true",
            HTTP_HX_TARGET="content",
        )

        self.assertEqual(
            response.status_code,
            200,
            "The sample protected genre delete should return a handled 200 response instead of a server error.",
        )
        self.assertContains(
            response,
            "Protected Sample Genre exists to demonstrate handled delete refusals.",
            msg_prefix="The sample protected genre delete should surface the refusal message in the rendered response.",
        )
        self.assertEqual(
            response.headers.get("HX-Retarget"),
            "#powercrudModalContent",
            "The sample protected genre delete should retarget the handled error response back into the modal content container.",
        )
        self.assertIn(
            "showModal",
            response.headers.get("HX-Trigger", ""),
            "The sample protected genre delete should explicitly keep the modal open after a handled refusal.",
        )
        self.assertTrue(
            Genre.objects.filter(pk=protected_genre.pk).exists(),
            "The protected sample genre should remain in the database after the delete refusal.",
        )

    def test_guarded_sample_genre_disables_builtin_delete_action(self):
        """Guarded sample genres should demonstrate pre-click Delete disablement."""
        guarded_genre = Genre.objects.create(
            name=Genre.GUARDED_SAMPLE_NAME,
            description="Demo row for built-in Delete guards.",
        )
        Genre.objects.create(
            name="Regular Sample Genre",
            description="Control row with normal Delete behavior.",
        )

        response = self.client.get(reverse("sample:genre-list"))

        self.assertEqual(
            response.status_code,
            200,
            "The sample genre list should render successfully when showing guarded delete affordances.",
        )
        self.assertContains(
            response,
            Genre.GUARDED_SAMPLE_NAME,
            msg_prefix="The guarded sample genre should appear on the sample list page.",
        )
        self.assertContains(
            response,
            "Guarded Sample Genre demonstrates built-in Delete disable hooks.",
            msg_prefix="The guarded sample genre should expose the Delete guard tooltip reason on the list page.",
        )
        self.assertContains(
            response,
            "btn-disabled opacity-50",
            msg_prefix="The guarded sample genre should render the built-in Delete action with the standard disabled styling.",
        )


class SampleBookUpdateGuardTests(TestCase):
    """Exercise the sample app's built-in update guard demonstration."""

    def test_guarded_sample_book_disables_edit_and_inline_affordances(self):
        """Guarded sample books should demonstrate disabled Edit and inline affordances."""
        author = Author.objects.create(name="Guarded Sample Author")
        genre = Genre.objects.create(name="Guarded Sample Book Genre")
        guarded_book = Book.objects.create(
            title=Book.GUARDED_SAMPLE_TITLE,
            author=author,
            published_date=date(2024, 1, 1),
            bestseller=False,
            isbn="9780000000099",
            pages=111,
            description="Demo row for built-in update guards.",
        )
        guarded_book.genres.add(genre)

        _login_sample_manager(self.client)
        response = self.client.get(reverse("sample:bigbook-list"))

        self.assertEqual(
            response.status_code,
            200,
            "The sample book list should render successfully when showing guarded update affordances.",
        )
        self.assertContains(
            response,
            Book.GUARDED_SAMPLE_TITLE,
            msg_prefix="The guarded sample book should appear on the sample list page.",
        )
        self.assertContains(
            response,
            "Guarded Sample Book demonstrates built-in Edit and inline update guards.",
            msg_prefix="The guarded sample book should expose the shared update-guard reason on the list page.",
        )
        self.assertContains(
            response,
            "btn-disabled opacity-50",
            msg_prefix="The guarded sample book should render the built-in Edit action with the standard disabled styling.",
        )
        self.assertContains(
            response,
            'class="inline-edit-trigger w-full px-0 opacity-60 cursor-not-allowed',
            msg_prefix="The guarded sample book should render disabled inline edit affordances for editable cells.",
        )


class SampleBookBulkValidationTests(TestCase):
    """Exercise the sample app's handled bulk-validation demonstration."""

    def test_bulk_validation_sample_book_rerenders_modal_with_error(self):
        """The sample bulk validation rule should return a handled modal error response."""
        _login_sample_manager(self.client)

        author = Author.objects.create(name="Bulk Validation Author")
        genre = Genre.objects.create(name="Bulk Validation Genre")
        book = Book.objects.create(
            title=Book.BULK_VALIDATION_SAMPLE_TITLE,
            author=author,
            published_date=date(2024, 1, 7),
            bestseller=False,
            isbn="9788888800101",
            pages=113,
            description="Bulk validation UI sample",
        )
        book.genres.add(genre)

        response = self.client.post(
            reverse("sample:sync-book-bulk-edit"),
            data={
                "bulk_submit": "1",
                "selected_ids[]": [book.pk],
                "fields_to_update": ["bestseller"],
                "bestseller": "true",
            },
            HTTP_HX_REQUEST="true",
            HTTP_HX_TARGET="content",
        )

        self.assertEqual(
            response.status_code,
            200,
            "The sample bulk validation rule should re-render the bulk edit modal instead of returning a server error.",
        )
        self.assertContains(
            response,
            "Bulk Validation Sample Book refuses bulk bestseller promotion to demonstrate handled validation errors.",
            msg_prefix="The sample bulk validation rule should surface the handled validation message in the modal response.",
        )
        self.assertContains(
            response,
            "<strong>Bestseller:</strong>",
            html=True,
            msg_prefix="The bulk error template should treat the first error tuple item as a generic label instead of hard-coding an object prefix.",
        )
        self.assertNotContains(
            response,
            "Object bestseller:",
            msg_prefix="The bulk error template should no longer assume the first error tuple item is always an object identifier.",
        )
        self.assertEqual(
            response.headers.get("HX-Retarget"),
            "#powercrudModalContent",
            "The sample bulk validation rule should retarget the handled error response back into the modal content container.",
        )
        self.assertIn(
            "showModal",
            response.headers.get("HX-Trigger", ""),
            "The sample bulk validation rule should keep the bulk modal open after a handled validation error.",
        )
        book.refresh_from_db()
        self.assertFalse(
            book.bestseller,
            "The sample bulk validation rule should leave the persisted bestseller value unchanged after the handled error.",
        )


class SampleBookBulkLifecycleTests(TransactionTestCase):
    """Follow sample bulk requests through a committed q2 delivery."""

    def setUp(self):
        """Isolate the queue and cache used by the sample manager."""
        from django_q.brokers.orm import ORM

        self.broker = ORM()
        self.broker.list_key = uuid.uuid4().hex
        self.addCleanup(self.broker.purge_queue)
        cache = SampleAsyncManager().cache
        cache.clear()
        self.addCleanup(cache.clear)
        _login_sample_manager(self.client)
        self.author = Author.objects.create(name="Bulk lifecycle author")

        launch = SampleAsyncManager.launch_async_task

        def launch_on_test_queue(manager, *args, **kwargs):
            """Use the real launcher with a queue owned by this test."""
            return launch(manager, *args, broker=self.broker, **kwargs)

        self.enterContext(patch.object(SampleAsyncManager, "launch_async_task", launch_on_test_queue))

    def _book(self, title="Bulk lifecycle book"):
        """Create a book eligible for the sample bulk operations."""
        return Book.objects.create(
            title=title,
            author=self.author,
            published_date=date(2024, 1, 7),
            isbn=str(uuid.uuid4().int)[:13],
            pages=113,
        )

    def _submit(self, books, *, delete=False, route="sample:bigbook-bulk-edit"):
        """Submit the same bulk form as the Books screen."""
        payload = {"bulk_submit": "1", "selected_ids[]": [book.pk for book in books]}
        if delete:
            payload["delete_selected"] = "1"
        else:
            payload.update(fields_to_update=["bestseller"], bestseller="true")
        return self.client.post(
            reverse(route), payload,
            HTTP_HX_REQUEST="true", HTTP_HX_TARGET="content",
        )

    def _queue(self, books, *, delete=False, route="sample:bigbook-bulk-edit"):
        """Verify submission is deferred to a real commit and expose the task key."""
        self._configure_database_book_worker()
        with transaction.atomic():
            response = self._submit(books, delete=delete, route=route)
            self.assertContains(response, "Waiting to submit after the database commits.")
            self.assertFalse(AsyncTaskRecord.objects.exists(), "History must wait for commit.")
            self.assertNotIn("bulkEditQueued", response.headers.get("HX-Trigger", ""))
        record = AsyncTaskRecord.objects.get()
        self.assertContains(response, record.task_name)
        title = "Delete 2 books" if delete else "Bulk edit Bestseller on 2 books"
        self.assertEqual(record.display_title, title)
        self.assertContains(response, title)
        self.assertEqual(record.status, AsyncTaskRecord.STATUS.PENDING)
        poll = self.client.get(reverse("powercrud:async_progress"), {"task_name": record.task_name})
        self.assertEqual(poll.status_code, 200, poll.content)
        self.assertEqual(poll.json()["status"], "pending", "Polling should see the committed job.")
        self.assertFalse(poll.json()["terminal"], "A queued job should keep polling.")
        return record

    def _configure_database_book_worker(self):
        """Use the supported database route for a live Books delivery."""
        from django.db import connection
        from psycopg import IsolationLevel
        from powercrud.task_coordinator.models import CoordinationLock

        if connection.vendor != "postgresql":
            self.skipTest("This automated Books delivery test is verified only on PostgreSQL.")
        CoordinationLock.objects.get_or_create(pk=1)
        self.enterContext(self.settings(
            TASK_COORDINATOR_DATABASE_ALIAS="default",
            TASK_COORDINATOR_PROTECTED_RELATIONSHIPS={
                "powercrud": (("sample.Book_genres", "book"), ("sample.Book_genres", "genre")),
            },
        ))
        options = {**connection.settings_dict["OPTIONS"], "isolation_level": IsolationLevel.READ_COMMITTED}
        self.enterContext(patch.dict(connection.settings_dict, {"OPTIONS": options}))

    def _deliver(self, record):
        """Pass the actual queued message through q2's worker and monitor."""
        from django_q.monitor import monitor
        from django_q.signing import SignedPackage
        from django_q.worker import worker

        deliveries = self.broker.dequeue()
        self.assertEqual(len(deliveries), 1, "The request should submit exactly one job.")
        receipt, package = deliveries[0]
        delivery = SignedPackage.loads(package)
        self.assertEqual(delivery["name"], record.task_name, "Deliver the job from the request.")
        delivery["ack_id"] = receipt
        incoming, outgoing = Queue(), Queue()
        incoming.put(delivery)
        incoming.put("STOP")
        worker(incoming, outgoing, Value("d", 0))
        outgoing.put("STOP")
        monitor(outgoing, self.broker)

    def test_expired_books_attempt_recovers_without_a_worker_end_report(self):
        """Publish a covered rollback, release it, and refuse its late ORM copy."""
        from datetime import timedelta
        from django.db.models.functions import Now
        from powercrud.task_coordinator.database_execution import claim_execution, recover_expired_attempt, request_stop
        from powercrud.task_coordinator.models import Attempt, AttemptGate, Execution, Resource
        from powercrud.task_coordinator.retirement import retire_execution
        from django.utils import timezone

        books = [self._book("First timed-out book"), self._book("Second timed-out book")]
        record = self._queue(books)
        execution = Execution.objects.get(task_key=record.task_name)
        attempt = claim_execution("default", execution.pk, ttl=6, max_attempts=1)
        receipt = self.broker.get_connection().get(key=self.broker.list_key)
        for _ in range(2):
            # Move the broker clock past this receipt's current retry boundary.
            retry_boundary = receipt.lock + timedelta(seconds=1)
            with patch("django_q.brokers.orm.timezone.now", return_value=retry_boundary):
                redelivery = self.broker.dequeue()
            self.assertEqual([entry[0] for entry in redelivery], [receipt.pk])
            receipt.refresh_from_db()
            self.assertGreater(receipt.lock, retry_boundary)
        self.broker.get_connection().filter(pk=receipt.pk).update(lock=timezone.now() - timedelta(seconds=1))
        Attempt.objects.filter(pk=attempt.pk).update(lease_expires_at=Now() - timedelta(seconds=1))
        self.assertEqual(request_stop("default", execution.pk, attempt.pk), "accepted")
        manager = SampleAsyncManager()
        self.assertEqual(manager.get_task_observation(record.task_name)["lifecycle_status"], "recovery_pending")
        self.assertEqual(recover_expired_attempt("default", execution.pk, attempt.pk), "rolled_back")
        attempt.refresh_from_db()
        original = attempt.evidence
        bad_proof = {**original, "recovery_settlement": {
            **original["recovery_settlement"], "generation": uuid.uuid4().hex,
        }}
        Attempt.objects.filter(pk=attempt.pk).update(evidence=bad_proof)
        self.assertIn(record.task_name, manager.cleanup_completed_tasks()["uncertain"])
        self.assertTrue(Resource.objects.filter(execution_id=execution.pk).exists())
        Attempt.objects.filter(pk=attempt.pk).update(evidence=original)
        with patch.object(manager._q2_adapter, "dispatch_completion", return_value="deferred"):
            summary = manager.cleanup_completed_tasks()
        self.assertEqual(summary["cleaned"][record.task_name]["reason"], "rolled_back")
        execution.refresh_from_db()
        self.assertTrue(execution.evidence["publication_pending"])
        self.assertFalse(Resource.objects.filter(execution_id=execution.pk).exists())
        manager.cleanup_completed_tasks()
        self._assert_outcome(record, AsyncTaskRecord.STATUS.FAILED, "No records were changed.")
        attempt.refresh_from_db()
        execution.refresh_from_db()
        self.assertIsNone(attempt.ended_at, "Recovery must preserve the absence of a worker report.")
        self.assertIsNone(execution.retry_deadline, "A covered hard timeout must never open retry.")
        self.assertIsNotNone(AttemptGate.objects.get(pk=attempt.pk).barred_at)
        self.assertFalse(Resource.objects.filter(execution_id=execution.pk).exists())
        execution.evidence["outcome"]["expires_at"] = (timezone.now() - timedelta(seconds=1)).isoformat()
        execution.save(update_fields=["evidence"])
        config = manager.get_coordination_config()
        self.assertEqual(
            retire_execution(config, execution.pk, manager._q2_adapter),
            "A matching ORM broker receipt remains.",
        )
        with patch("django_q.brokers.get_broker", return_value=self.broker):
            self._deliver(record)
        self.assertFalse(self.broker.get_connection().filter(key=self.broker.list_key).exists())
        execution.refresh_from_db()
        self.assertEqual(execution.claim_count, 1)
        self.assertFalse(Book.objects.filter(pk__in=[book.pk for book in books], bestseller=True).exists())
        self.assertEqual(retire_execution(config, execution.pk, manager._q2_adapter), "retired")

    def test_committed_books_attempt_can_retire_without_a_worker_end_report(self):
        """Preserve committed changes and retire after disposing the verified copy."""
        from datetime import timedelta
        from django.db.models.functions import Now
        from django.utils import timezone
        from powercrud.task_coordinator.database_execution import claim_execution, guarded_attempt
        from powercrud.task_coordinator.models import Attempt, Execution, Resource
        from powercrud.task_coordinator.retirement import retire_execution

        books = [self._book("First committed book"), self._book("Second committed book")]
        ids = [book.pk for book in books]
        record = self._queue(books)
        execution = Execution.objects.get(task_key=record.task_name)
        attempt = claim_execution("default", execution.pk, ttl=6, max_attempts=1)
        with guarded_attempt("default", execution.pk, attempt.pk):
            Book.objects.filter(pk__in=ids).update(bestseller=True)
        Attempt.objects.filter(pk=attempt.pk).update(lease_expires_at=Now() - timedelta(seconds=1))
        manager = SampleAsyncManager()
        self.assertEqual(manager.cleanup_completed_tasks()["cleaned"][record.task_name]["reason"], "committed")
        record.refresh_from_db()
        self.assertEqual(record.status, AsyncTaskRecord.STATUS.SUCCESS)
        self.assertFalse(Resource.objects.filter(execution_id=execution.pk).exists())
        self.assertEqual(Book.objects.filter(pk__in=ids, bestseller=True).count(), 2)
        with patch("django_q.brokers.get_broker", return_value=self.broker):
            self._deliver(record)
        execution.refresh_from_db()
        self.assertEqual(execution.claim_count, 1)
        execution.evidence["outcome"]["expires_at"] = (timezone.now() - timedelta(seconds=1)).isoformat()
        execution.save(update_fields=["evidence"])
        self.assertEqual(
            retire_execution(manager.get_coordination_config(), execution.pk, manager._q2_adapter),
            "retired",
        )

    def _assert_outcome(self, record, status, message):
        """Check saved history, polling, and the detail view for the same task."""
        record.refresh_from_db()
        self.assertEqual(record.status, status, str(record.result_payload))
        self.assertTrue(record.cleaned_up, "Completion should mark the task's artifacts cleaned.")
        self.assertIn(message, record.result_payload)
        poll = self.client.get(reverse("powercrud:async_progress"), {"task_name": record.task_name})
        self.assertEqual(poll.status_code, 286, poll.content)
        observation = poll.json()
        self.assertEqual(observation["task_name"], record.task_name)
        self.assertEqual(observation["status"], status)
        self.assertEqual(observation["business_outcome"], status)
        self.assertTrue(observation["terminal"], "Polling should stop on the saved outcome.")
        self.assertEqual(observation["message"], "Task completed." if status == "success" else "Task failed.")
        self.assertNotIn("errors", observation["outcome"], "Polling must keep worker diagnostics server-side.")
        detail = self.client.get(reverse("sample:async-dashboard-detail", args=[record.pk]))
        self.assertContains(detail, record.task_name)
        self.assertContains(detail, record.get_status_display())
        self.assertContains(detail, message)

    def test_database_author_stop_records_stopped(self):
        """Persist the distinct status when the dev coordination backend confirms a stop."""
        self._exercise_database_author_stop()

    def test_database_author_stop_during_preparation(self):
        """Stop during relationship discovery before the worker saves an Author."""
        self._exercise_database_author_stop(stop_in_preparation=True)

    def _exercise_database_author_stop(self, *, stop_in_preparation=False):
        """Run the stop journey on the configured writable PostgreSQL alias."""
        from django.db import connection
        from psycopg import IsolationLevel
        from powercrud.task_coordinator.models import CoordinationLock

        if connection.vendor != "postgresql":
            self.skipTest("This automated Stop test is verified only on PostgreSQL.")
        CoordinationLock.objects.get_or_create(pk=1)
        options = {**connection.settings_dict["OPTIONS"], "isolation_level": IsolationLevel.READ_COMMITTED}
        with self.settings(
            TASK_COORDINATOR_DATABASE_ALIAS="default",
            TASK_COORDINATOR_PROTECTED_RELATIONSHIPS={
                "powercrud": (("sample.Author_genres", "author"), ("sample.Author_genres", "genre")),
            },
        ), patch.dict(
            connection.settings_dict, {"OPTIONS": options},
        ):
            self._exercise_author_stop(stop_in_preparation=stop_in_preparation)

    def _exercise_author_stop(self, *, stop_in_preparation=False):
        """Submit and deliver a genre edit, then stop it at the first write."""
        from concurrent.futures import ThreadPoolExecutor
        from powercrud.task_coordinator.relationships import RelationshipGuard

        authors = [self.author, Author.objects.create(name="Second lifecycle author")]
        genre = Genre.objects.create(name="Stop demonstration genre")
        response = self.client.post(
            reverse("sample:author-bulk-edit"),
            {
                "bulk_submit": "1",
                "selected_ids[]": [author.pk for author in authors],
                "fields_to_update": ["genres"],
                "genres_action": "add",
                "genres": [genre.pk],
            },
            HTTP_HX_REQUEST="true",
        )
        record = AsyncTaskRecord.objects.get()
        self.assertContains(response, record.task_name)
        url = reverse("powercrud:async_progress")
        queued = self.client.get(url, {"task_name": record.task_name}).json()
        self.assertIsNone(queued["stop_target"]["attempt"])

        save = Author.save
        stopped = []

        def request_stop():
            """Accept Stop through the same endpoint the dashboard uses."""
            running = self.client.get(url, {"task_name": record.task_name}).json()
            target = running["stop_target"]
            self.assertIsNotNone(target["attempt"])
            response = self.client.post(url, {
                "action": "request_stop", "task_name": record.task_name, **target,
            })
            self.assertEqual(response.json()["stop_disposition"], "accepted")

        def request_stop_independently():
            """Commit the Stop request independently of the write that rolls back."""
            from django.db import connections

            try:
                request_stop()
            finally:
                connections.close_all()

        def save_and_request_stop(author, *args, **kwargs):
            """Accept a stop during the first write, before the next checkpoint."""
            result = save(author, *args, **kwargs)
            self.assertTrue(author.genres.filter(pk=genre.pk).exists())
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(request_stop_independently).result(timeout=5)
            stopped.append(author.pk)
            return result

        if stop_in_preparation:
            original = RelationshipGuard.protect_many_to_many_batch

            def stop_during_batch(guard, *args, checkpoint, **kwargs):
                """Commit Stop independently before a preparation checkpoint."""
                def stop_then_check():
                    """Submit Stop while all application writes are still pending."""
                    with ThreadPoolExecutor(max_workers=1) as pool:
                        pool.submit(request_stop_independently).result(timeout=5)
                    checkpoint()

                return original(guard, *args, checkpoint=stop_then_check, **kwargs)

            with (
                patch.object(RelationshipGuard, "protect_many_to_many_batch", stop_during_batch),
                patch.object(Author, "save", side_effect=AssertionError("Preparation must stop before saving")),
            ):
                self._deliver(record)
        else:
            with patch.object(Author, "save", save_and_request_stop):
                self._deliver(record)
            self.assertEqual(len(stopped), 1, "The second write must not run after the stop is accepted.")
        self.assertFalse(genre.authors.exists(), "The first author's genre assignment must roll back.")
        result = self.client.get(url, {"task_name": record.task_name}).json()
        self.assertEqual(result["lifecycle_status"], "stopped")
        self.assertEqual(result["message"], "Task stopped.")
        record.refresh_from_db()
        self.assertEqual(record.status, AsyncTaskRecord.STATUS.STOPPED, "Confirmed stops must be recorded separately")
        self.assertFalse(SampleAsyncManager().check_conflict({"sample.author": [author.pk for author in authors]}))

    def test_one_book_updates_synchronously(self):
        """A selection below the threshold should update without creating a task."""
        book = self._book()
        response = self._submit([book])
        self.assertIn("bulkEditSuccess", response.headers.get("HX-Trigger", ""))
        book.refresh_from_db()
        self.assertTrue(book.bestseller, "The request should persist the update synchronously.")
        self.assertFalse(AsyncTaskRecord.objects.exists(), "No background job should be created.")

    @patch("sample.models.time.sleep", return_value=None)
    def test_one_book_deletes_synchronously(self, _sleep):
        """A selection below the threshold should delete without creating a task."""
        book = self._book()
        response = self._submit([book], delete=True)
        self.assertIn("bulkEditSuccess", response.headers.get("HX-Trigger", ""))
        self.assertFalse(Book.objects.filter(pk=book.pk).exists(), "The request should delete the book.")
        self.assertFalse(AsyncTaskRecord.objects.exists(), "No background job should be created.")

    def test_queued_update_succeeds_and_shows_its_result(self):
        """Two selected books should be updated by the submitted worker."""
        self._exercise_queued_update("sample:bigbook-bulk-edit")

    def test_powerfield_books_queue_and_complete_an_update(self):
        """Exercise the PowerField route using its actual persistence configuration."""
        self._exercise_queued_update("sample:powerfield-book-bulk-edit")

    def _exercise_queued_update(self, route):
        """Verify that the chosen Books route persists only after delivery."""
        books = [self._book("First update"), self._book("Second update")]
        selected = Book.objects.filter(pk__in=[book.pk for book in books])
        record = self._queue(books, route=route)
        self.assertFalse(selected.filter(bestseller=True).exists(), "Changes must wait for delivery.")
        original_update_progress = SampleAsyncManager.update_progress
        payloads = []

        def capture_progress(manager, task_name, payload):
            """Record the messages the live worker publishes for this job."""
            if task_name == record.task_name:
                payloads.append(payload)
            return original_update_progress(manager, task_name, payload)

        with (
            patch.object(SampleAsyncManager, "update_progress", capture_progress),
            patch("sample.models.time") as sample_time,
        ):
            self._deliver(record)
        sample_time.sleep.assert_not_called()
        self.assertIn("updating: 1/2", payloads, "The bulk worker must publish its row counter.")
        self.assertFalse(
            any(payload.startswith("Saving book ") for payload in payloads),
            "Nested sample saves must not overwrite the bulk row counter.",
        )
        self.assertEqual(selected.filter(bestseller=True).count(), 2, "The worker should update both books.")
        self._assert_outcome(record, AsyncTaskRecord.STATUS.SUCCESS, "Update completed")

    def test_sync_books_backend_updates_without_queueing(self):
        """The synchronous backend demo should work with coordination enabled."""
        self._configure_database_book_worker()
        books = [self._book("First sync update"), self._book("Second sync update")]
        response = self._submit(books, route="sample:sync-book-bulk-edit")
        self.assertIn("bulkEditSuccess", response.headers.get("HX-Trigger", ""))
        for book in books:
            book.refresh_from_db()
            self.assertTrue(book.bestseller, "The guarded synchronous writer must persist the update.")
        self.assertFalse(AsyncTaskRecord.objects.exists(), "The synchronous route must not queue a job.")

    def test_disabled_launch_shows_queue_error_without_writing_books(self):
        """A bulk request at the async threshold must report disabled launches."""
        books = [self._book("First disabled update"), self._book("Second disabled update")]
        with self.settings(POWERCRUD_SETTINGS={**settings.POWERCRUD_SETTINGS, "ASYNC_ENABLED": False}):
            response = self._submit(books)

        self.assertContains(response, "Failed to queue background task for 2 books")
        self.assertContains(response, "Async task launches are disabled")
        self.assertFalse(AsyncTaskRecord.objects.exists(), "No job should be tracked.")
        self.assertFalse(self.broker.dequeue(), "No job should be sent to the worker.")
        self.assertFalse(
            Book.objects.filter(pk__in=[book.pk for book in books], bestseller=True).exists(),
            "Disabled queueing must leave both books unchanged.",
        )

    def test_accepted_update_finishes_and_releases_locks_after_launches_are_disabled(self):
        """Disabling new launches must leave existing jobs observable and executable."""
        books = [self._book("First accepted update"), self._book("Second accepted update")]
        ids = {book.pk for book in books}
        conflicts = {Book._meta.label: ids}
        record = self._queue(books)
        with self.settings(POWERCRUD_SETTINGS={**settings.POWERCRUD_SETTINGS, "ASYNC_ENABLED": False}):
            manager = SampleAsyncManager()
            self.assertEqual(manager.check_conflict(conflicts), ids, "The accepted job still owns its locks")
            poll = self.client.get(reverse("powercrud:async_progress"), {"task_name": record.task_name})
            self.assertEqual(poll.status_code, 200, poll.content)
            self.assertEqual(poll.json()["status"], "pending", "An accepted job remains visible after disablement")
            self._deliver(record)
            self.assertEqual(Book.objects.filter(pk__in=ids, bestseller=True).count(), 2)
            self._assert_outcome(record, AsyncTaskRecord.STATUS.SUCCESS, "Update completed")
            self.assertTrue(manager.get_task_observation(record.task_name)["terminal"], "Completion must settle the job")
            self.assertFalse(manager.check_conflict(conflicts), "Completion must release both book reservations")

    @patch("sample.models.time.sleep", return_value=None)
    def test_queued_delete_succeeds_and_shows_its_result(self, _sleep):
        """Two selected books should be deleted by the submitted worker."""
        books = [self._book("First deletion"), self._book("Second deletion")]
        selected = Book.objects.filter(pk__in=[book.pk for book in books])
        record = self._queue(books, delete=True)
        self.assertEqual(selected.count(), 2, "Deletions must wait for delivery.")
        self._deliver(record)
        self.assertFalse(selected.exists(), "The worker should delete both books.")
        self._assert_outcome(record, AsyncTaskRecord.STATUS.SUCCESS, "Delete completed")

    def test_queued_validation_failure_keeps_the_reason_and_rolls_back(self):
        """The rejected batch should preserve both books and explain the failure."""
        from django.core.exceptions import ValidationError

        ordinary = self._book()
        protected = self._book(Book.BULK_VALIDATION_SAMPLE_TITLE)
        record = self._queue([ordinary, protected])
        save = Book.save

        def reject_protected_save(book, *args, **kwargs):
            """Reject the second write within the built-in worker transaction."""
            if book.pk == protected.pk and book.bestseller:
                raise ValidationError("Sample book refuses bulk bestseller promotion.")
            return save(book, *args, **kwargs)

        with patch.object(Book, "save", reject_protected_save):
            self._deliver(record)
        selected = Book.objects.filter(pk__in=[ordinary.pk, protected.pk])
        self.assertEqual(selected.filter(bestseller=False).count(), 2, "Neither change should commit.")
        self._assert_outcome(
            record, AsyncTaskRecord.STATUS.FAILED, "refuses bulk bestseller promotion",
        )

    def test_configured_custom_backend_refuses_background_submission(self):
        """Refuse a background route explicitly configured with a custom backend."""
        from powercrud.task_coordinator.models import PendingAccess

        self._configure_database_book_worker()
        books = [self._book("First custom update"), self._book("Second custom update")]
        with patch.object(BookCRUDView, "bulk_update_persistence_backend_path", "sample.backends.BookBulkUpdateBackend"):
            response = self._submit(books)
        self.assertContains(response, "A custom persistence backend cannot be used for background bulk updates.")
        self.assertFalse(self.broker.dequeue(), "The refusal must occur before enqueue.")
        self.assertFalse(PendingAccess.objects.exists(), "An immediate refusal must leave no pending grant.")
