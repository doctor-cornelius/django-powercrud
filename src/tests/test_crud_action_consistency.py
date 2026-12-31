"""Regression coverage for built-in CRUD decisions."""

import pytest
from django.test import RequestFactory
from neapolitan.views import CRUDView, Role

from powercrud.mixins import PowerCRUDMixin
from sample.models import Book


def test_update_refusal_precedes_form_construction():
    """A refused edit returns the workflow message before building a form."""

    class BookView(PowerCRUDMixin, CRUDView):
        model = Book
        role = Role.UPDATE

        def get_object(self):
            return Book(pk=1)

        def can_update_object(self, obj, request):
            return False

        def get_update_disabled_reason(self, obj, request):
            return "Editing is closed."

        def get_form(self, *args, **kwargs):
            raise AssertionError("A refused edit must not construct a form")

    request = RequestFactory().get("/")
    view = BookView()
    view.setup(request)
    response = view.show_form(request)

    assert response.status_code == 403, "The edit must be refused"
    assert b"Editing is closed." in response.content, "Show the workflow reason"


def test_worker_requires_complete_selection(db):
    """A stale selection fails worker loading before a backend can receive it."""
    from powercrud.tasks import _load_task_records

    with pytest.raises(ValueError, match="could not load all selected records"):
        _load_task_records(Book, [1])


@pytest.mark.parametrize("query_backed_policy", [False, True])
def test_bulk_validation_query_count(db, capsys, settings, query_backed_policy):
    """Measure request validation independently of persistence."""
    from datetime import date
    from time import perf_counter

    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from sample.models import Author

    class MeasuredBookView(PowerCRUDMixin, CRUDView):
        """Use the default policy hooks with an instrumented persistence boundary."""

        model = Book
        use_htmx = True
        use_modal = True
        bulk_fields = ["author"]
        bulk_delete = True

        def persist_bulk_update(self, **kwargs):
            """Stop before persistence."""
            raise StopBeforePersistence

        def _perform_bulk_delete(self, queryset):
            """Stop before persistence."""
            raise StopBeforePersistence

    class QueryBackedBookView(MeasuredBookView):
        """Exercise a policy that loads a related record for each decision."""

        def can_update_object(self, obj, request):
            """Allow books assigned to an active policy author."""
            return Author.objects.filter(pk=obj.author_id).exists()

        can_delete_object = can_update_object

    class StopBeforePersistence(Exception):
        """Signal that request validation reached the write boundary."""

    settings.DATA_UPLOAD_MAX_NUMBER_FIELDS = 2000
    author = Author.objects.create(name="Measurement Author")
    books = Book.objects.bulk_create(
        [
            Book(
                title=f"Measurement {number}",
                published_date=date(2024, 1, 1),
                author=author,
                isbn=f"8000{number:09d}",
                pages=1,
            )
            for number in range(1000)
        ]
    )
    ids = [book.pk for book in books]
    factory = RequestFactory()
    for operation in ("update", "delete"):
        counts = []
        for size in (1, 100, 1000):
            data = {"bulk_submit": "1", "selected_ids[]": ids[:size]}
            if operation == "delete":
                data["delete_selected"] = "1"
            else:
                data.update(fields_to_update=["author"], author=author.pk)
            request = factory.post("/", data)
            request.htmx = True
            view = QueryBackedBookView() if query_backed_policy else MeasuredBookView()
            view.setup(request)
            started = perf_counter()
            with CaptureQueriesContext(connection) as captured:
                with pytest.raises(StopBeforePersistence):
                    view.bulk_edit(request)
            counts.append(len(captured))
            elapsed = perf_counter() - started
            with capsys.disabled():
                policy = "query-backed" if query_backed_policy else "default"
                print(f"{policy} {operation} {size}: {len(captured)} queries, {elapsed:.4f}s")
        if not query_backed_policy:
            assert len(set(counts)) == 1, "Default validation queries must stay constant"
