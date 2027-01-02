from __future__ import annotations

import json
import pickle
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from types import SimpleNamespace

import django
import pytest
from django.db import connections, transaction
from django.contrib.sessions.middleware import SessionMiddleware
from django.http import HttpResponse
from django.template.loader import render_to_string
from django.test import RequestFactory, TestCase

from powercrud.mixins.async_mixin import AsyncMixin
from powercrud.async_manager import AsyncManager
from powercrud.task_coordinator.exceptions import SubmissionRejected, SubmissionUncertain
from powercrud.async_progress import progress_view
from powercrud.mixins.bulk_mixin.metadata_mixin import MetadataMixin
from powercrud.mixins.bulk_mixin.operation_mixin import OperationMixin
from powercrud.mixins.bulk_mixin.selection_mixin import SelectionMixin
from powercrud.mixins.bulk_mixin.view_mixin import ViewMixin
from powercrud.mixins.htmx_mixin import HtmxMixin
from sample.models import Author, Book


class DummyResponse(HttpResponse):
    def __init__(self, template_name, context):
        super().__init__(content=b"")
        self.template_name = template_name
        self.context_data = context


def make_htmx_request(rf: RequestFactory, method: str = "get", data=None):
    handler = getattr(rf, method.lower())
    request = handler("/", data or {})
    SessionMiddleware(lambda req: None).process_request(request)
    request.session.save()
    if method.lower() == "post":
        request._dont_enforce_csrf_checks = True
    request.htmx = SimpleNamespace(target=None)
    return request


class HarnessView(
    HtmxMixin,
    AsyncMixin,
    SelectionMixin,
    MetadataMixin,
    OperationMixin,
    ViewMixin,
):
    model = Book
    lookup_url_kwarg = "pk"
    templates_path = "powercrud/daisyUI"
    bulk_fields = ["author"]
    bulk_delete = True
    use_modal = True
    use_htmx = True
    modal_id = "bulkModal"
    modal_target = "bulkContent"
    default_htmx_target = "#content"
    dropdown_sort_options = {"author": "name"}
    bulk_async = False
    bulk_async_conflict_checking = False

    def __init__(self, request):
        self.request = request

    def get_queryset(self):
        """Return the records available to the test view."""
        return self.model.objects.all()


class StaticBulkHarnessView(HarnessView):
    field_queryset_dependencies = {
        "author": {
            "static_filters": {"name__startswith": "A"},
            "order_by": "name",
        }
    }


@pytest.fixture
def rf():
    return RequestFactory()


@pytest.fixture
def fake_render(monkeypatch):
    def _render(request, template_name, context):
        return DummyResponse(template_name, context)

    monkeypatch.setattr(
        "powercrud.mixins.bulk_mixin.view_mixin.render",
        _render,
    )


def test_bulk_edit_requires_htmx(rf):
    request = rf.get("/")
    request.session = {}
    view = HarnessView(request)

    response = view.bulk_edit(request)
    assert response.status_code == 400


@pytest.mark.django_db
def test_bulk_edit_returns_error_without_ids(rf, fake_render):
    request = make_htmx_request(rf)
    view = HarnessView(request)

    response = view.bulk_edit(request)

    assert response.template_name.endswith("#bulk_edit_error")
    assert response.context_data["error"] == "No items selected for bulk edit."


@pytest.mark.django_db
def test_bulk_edit_detects_conflicts(rf, fake_render):
    author = Author.objects.create(name="Alpha")
    book = Book.objects.create(
        title="Example",
        author=author,
        published_date="2024-01-01",
        bestseller=False,
        isbn="3333333333333",
        pages=9,
    )

    request = make_htmx_request(rf, data={"selected_ids[]": [book.pk]})
    view = HarnessView(request)
    view.get_conflict_checking_enabled = lambda: True
    view._check_for_conflicts = lambda ids: True

    response = view.bulk_edit(request)

    assert response.template_name.endswith("#bulk_edit_conflict")
    assert response.context_data["conflict_detected"] is True
    assert response.context_data["selected_count"] == 1


@pytest.mark.django_db
def test_bulk_edit_handles_missing_bulk_fields(rf, fake_render):
    author = Author.objects.create(name="Alpha")
    book = Book.objects.create(
        title="Example",
        author=author,
        published_date="2024-01-01",
        bestseller=False,
        isbn="4444444444444",
        pages=12,
    )

    request = make_htmx_request(rf, data={"selected_ids[]": [book.pk]})
    view = HarnessView(request)
    view.bulk_fields = []
    view.bulk_delete = False

    response = view.bulk_edit(request)
    assert response.context_data["error"] == "No fields configured for bulk editing."


@pytest.mark.django_db
def test_bulk_edit_denies_modal_when_no_bulk_operation_is_permitted(rf, fake_render):
    author = Author.objects.create(name="Alpha")
    book = Book.objects.create(
        title="Example",
        author=author,
        published_date="2024-01-01",
        bestseller=False,
        isbn="4444444444445",
        pages=12,
    )

    class DeniedBulkView(HarnessView):
        def has_power_bulk_update_permission(self, request):
            return False

        def has_power_bulk_delete_permission(self, request):
            return False

    request = make_htmx_request(rf, data={"selected_ids[]": [book.pk]})
    view = DeniedBulkView(request)

    response = view.bulk_edit(request)

    assert response.status_code == 403
    assert response.content == b"bulk is not permitted."


@pytest.mark.django_db
def test_bulk_edit_modal_can_render_delete_only_when_update_denied(rf, fake_render):
    author = Author.objects.create(name="Alpha")
    book = Book.objects.create(
        title="Example",
        author=author,
        published_date="2024-01-01",
        bestseller=False,
        isbn="4444444444446",
        pages=12,
    )

    class DeleteOnlyBulkView(HarnessView):
        def has_power_bulk_update_permission(self, request):
            return False

    request = make_htmx_request(rf, data={"selected_ids[]": [book.pk]})
    view = DeleteOnlyBulkView(request)

    response = view.bulk_edit(request)

    assert response.context_data["enable_bulk_update"] is False
    assert response.context_data["enable_bulk_delete"] is True
    assert response.context_data["enable_bulk_edit"] is True
    assert response.context_data["bulk_fields"] == []


@pytest.mark.django_db
def test_bulk_edit_modal_can_render_update_only_when_delete_denied(rf, fake_render):
    author = Author.objects.create(name="Alpha")
    book = Book.objects.create(
        title="Example",
        author=author,
        published_date="2024-01-01",
        bestseller=False,
        isbn="4444444444447",
        pages=12,
    )

    class UpdateOnlyBulkView(HarnessView):
        def has_power_bulk_delete_permission(self, request):
            return False

    request = make_htmx_request(rf, data={"selected_ids[]": [book.pk]})
    view = UpdateOnlyBulkView(request)

    response = view.bulk_edit(request)

    assert response.context_data["enable_bulk_update"] is True
    assert response.context_data["enable_bulk_delete"] is False
    assert response.context_data["enable_bulk_edit"] is True
    assert response.context_data["bulk_fields"] == ["author"]


@pytest.mark.django_db
def test_bulk_update_permission_denial_precedes_field_validation(
    rf, fake_render, monkeypatch
):
    author = Author.objects.create(name="Alpha")
    book = Book.objects.create(
        title="Example",
        author=author,
        published_date="2024-01-01",
        bestseller=False,
        isbn="4444444444448",
        pages=12,
    )

    class UpdateDeniedBulkView(HarnessView):
        def has_power_bulk_update_permission(self, request):
            return False

    request = make_htmx_request(
        rf,
        method="post",
        data={
            "bulk_submit": "1",
            "selected_ids[]": [book.pk],
            "fields_to_update": ["not_configured"],
        },
    )
    view = UpdateDeniedBulkView(request)

    def fail_if_called(*args, **kwargs):
        raise AssertionError("Bulk field validation should not run when update permission fails.")

    monkeypatch.setattr(view, "_validate_bulk_fields_to_update", fail_if_called)

    response = view.bulk_edit(request)

    assert response.status_code == 403
    assert response.content == b"bulk update is not permitted."


@pytest.mark.django_db
def test_bulk_delete_permission_denial_precedes_delete_execution(
    rf, fake_render, monkeypatch
):
    author = Author.objects.create(name="Alpha")
    book = Book.objects.create(
        title="Example",
        author=author,
        published_date="2024-01-01",
        bestseller=False,
        isbn="4444444444449",
        pages=12,
    )

    class DeleteDeniedBulkView(HarnessView):
        def has_power_bulk_delete_permission(self, request):
            return False

    request = make_htmx_request(
        rf,
        method="post",
        data={
            "bulk_submit": "1",
            "delete_selected": "1",
            "selected_ids[]": [book.pk],
        },
    )
    view = DeleteDeniedBulkView(request)

    def fail_if_called(*args, **kwargs):
        raise AssertionError("Bulk delete should not run when delete permission fails.")

    monkeypatch.setattr(view, "_perform_bulk_delete", fail_if_called)

    response = view.bulk_edit(request)

    assert response.status_code == 403
    assert response.content == b"bulk delete is not permitted."


@pytest.mark.django_db
def test_bulk_edit_rejects_submitted_fields_outside_configured_bulk_fields(
    rf, fake_render, monkeypatch
):
    author = Author.objects.create(name="Alpha")
    book = Book.objects.create(
        title="Example",
        author=author,
        published_date="2024-01-01",
        bestseller=False,
        isbn="4545454545454",
        pages=12,
    )

    request = make_htmx_request(
        rf,
        method="post",
        data={
            "bulk_submit": "1",
            "selected_ids[]": [book.pk],
            "fields_to_update": ["author", "title"],
            "author": str(author.pk),
            "title": "Tampered",
        },
    )
    view = HarnessView(request)
    called = {"update": False}

    def fail_if_called(*args, **kwargs):
        called["update"] = True
        raise AssertionError(
            "_perform_bulk_update should not run when submitted bulk fields are invalid."
        )

    monkeypatch.setattr(view, "_perform_bulk_update", fail_if_called)

    response = view.bulk_edit(request)

    assert response.template_name.endswith("#bulk_edit_error")
    assert (
        response.context_data["error"]
        == "Bulk edit request contained invalid fields: title."
    ), "Bulk edit should reject tampered fields_to_update values before processing the update."
    assert (
        called["update"] is False
    ), "Bulk edit should refuse invalid submitted fields before reaching the update helper."


@pytest.mark.django_db
def test_bulk_edit_rejects_invalid_fields_before_async_queueing(
    rf, fake_render, monkeypatch
):
    author = Author.objects.create(name="Async Author")
    book = Book.objects.create(
        title="Async Example",
        author=author,
        published_date="2024-01-01",
        bestseller=False,
        isbn="5656565656565",
        pages=15,
    )

    request = make_htmx_request(
        rf,
        method="post",
        data={
            "bulk_submit": "1",
            "selected_ids[]": [book.pk],
            "fields_to_update": ["title"],
            "title": "Tampered Async",
        },
    )
    view = HarnessView(request)
    called = {"queued": False}

    monkeypatch.setattr(view, "should_process_async", lambda count: True)

    def fail_if_called(*args, **kwargs):
        called["queued"] = True
        raise AssertionError(
            "_handle_async_bulk_operation should not run when submitted bulk fields are invalid."
        )

    monkeypatch.setattr(view, "_handle_async_bulk_operation", fail_if_called)

    response = view.bulk_edit(request)

    assert response.template_name.endswith("#bulk_edit_error")
    assert (
        response.context_data["error"]
        == "Bulk edit request contained invalid fields: title."
    ), "Bulk edit should reject invalid submitted fields before deciding whether to queue async work."
    assert (
        called["queued"] is False
    ), "Bulk edit should not queue async work for tampered submitted fields."


@pytest.mark.django_db
def test_bulk_edit_process_post_delete_success(rf):
    author = Author.objects.create(name="Alpha")
    book = Book.objects.create(
        title="DeleteMe",
        author=author,
        published_date="2024-01-01",
        bestseller=False,
        isbn="5555555555555",
        pages=20,
    )

    request = make_htmx_request(
        rf,
        method="post",
        data={
            "bulk_submit": "1",
            "delete_selected": "1",
            "selected_ids[]": [book.pk],
        },
    )
    view = HarnessView(request)
    view._perform_bulk_delete = lambda queryset: {
        "success": True,
        "success_records": queryset.count(),
        "errors": [],
    }

    response = view.bulk_edit(request)
    assert isinstance(response, HttpResponse)
    assert json.loads(response["HX-Trigger"]) == {
        "bulkEditSuccess": True,
        "refreshTable": True,
    }


@pytest.mark.django_db
def test_bulk_edit_process_post_async(rf, monkeypatch):
    author = Author.objects.create(name="Ada")
    book = Book.objects.create(
        title="Async",
        author=author,
        published_date="2024-01-01",
        bestseller=False,
        isbn="7777777777777",
        pages=20,
    )

    request = make_htmx_request(
        rf,
        method="post",
        data={
            "bulk_submit": "1",
            "selected_ids[]": [book.pk],
            "fields_to_update": ["author"],
            "author": str(author.pk),
        },
    )
    view = HarnessView(request)

    monkeypatch.setattr(view, "should_process_async", lambda count: True)
    called = {"invoked": False}

    def fake_handle(*args, **kwargs):
        called["invoked"] = True
        return "async"

    monkeypatch.setattr(view, "_handle_async_bulk_operation", fake_handle)

    response = view.bulk_edit(request)
    assert called["invoked"] is True
    assert response == "async"


@pytest.mark.django_db
def test_async_bulk_update_submits_pickle_safe_field_metadata(rf, monkeypatch):
    """Async workers receive field values, not bound form/rendering objects."""
    author = Author.objects.create(name="Ada")
    original_author = Author.objects.create(name="Grace")
    book = Book.objects.create(
        title="Before async relation update",
        author=original_author,
        published_date=date(2024, 1, 1),
        isbn="8888888888888",
        pages=20,
    )
    request = make_htmx_request(rf, method="post")
    request.user = SimpleNamespace(id=author.pk, is_anonymous=False)
    view = HarnessView(request)
    field_info = view._get_bulk_field_info(["author"])["author"]
    captured = {}

    class CapturingManager:
        """Capture the q2 call to inspect its positional worker payload."""

        qcluster_settings = {}
        conflict_model_prefix = "test:"

        def get_coordination_config(self):
            """Use the test write database for this deferred submission."""
            return SimpleNamespace(database_alias="default", key_namespace="metadata-test")

        def generate_task_name(self):
            """Return a stable logical task key for the test."""
            return "async-field-metadata-test"

        def validate_async_configuration(self):
            """Accept the configured explicit-use preflight in this transport test."""
            return None

        def export_manager_config(self):
            """Expose the selected manager's application config."""
            return None

        def launch_async_task(self, *args, **kwargs):
            """Retain submitted arguments without invoking q2."""
            captured["args"] = args
            captured["kwargs"] = kwargs

    manager = CapturingManager()
    monkeypatch.setattr("powercrud.task_coordinator.database_execution.validate_database_alias", lambda alias: None)
    monkeypatch.setattr(view, "get_async_manager", lambda: manager)
    monkeypatch.setattr(view, "get_async_manager_class_path", lambda: "sample.Manager")
    monkeypatch.setattr(view, "get_async_manager_config", lambda: None)
    monkeypatch.setattr(view, "get_bulk_async_backend", lambda: "q2")
    monkeypatch.setattr(view, "_check_for_conflicts", lambda selected_ids: False)
    monkeypatch.setattr(
        view, "async_queue_waiting_for_commit", lambda request, task_name, ids: "deferred"
    )

    with TestCase.captureOnCommitCallbacks(execute=True):
        response = view._handle_async_bulk_operation(
            request,
            [book.pk],
            delete_selected=False,
            bulk_fields=["author"],
            fields_to_update=["author"],
            field_data=[
                {
                    "field": "author",
                    "value": str(author.pk),
                    "info": field_info,
                    "m2m_action": None,
                    "m2m_values": [],
                }
            ],
        )

    worker_field_data = captured["args"][6]
    assert response == "deferred", "The launch response must acknowledge the open transaction."
    assert "control" in field_info, "The display metadata should include its BoundField."
    assert "control" not in worker_field_data[0]["info"], (
        "Async worker metadata must omit the BoundField and its template renderer."
    )
    assert "field" not in worker_field_data[0]["info"], (
        "Async worker metadata must reconstruct the model field from its model."
    )
    pickle.dumps(worker_field_data)

    result = view._perform_bulk_update(
        Book.objects.filter(pk=book.pk),
        bulk_fields=["author"],
        fields_to_update=["author"],
        field_data=worker_field_data,
    )
    book.refresh_from_db()
    assert result["success"], "The sanitized worker metadata should still apply the update."
    assert book.author_id == author.pk, "Relation values should resolve from the model field."


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("delete_selected", [False, True])
@pytest.mark.parametrize("outcome", ["commit", "rollback", "savepoint", "rejected", "uncertain"])
def test_bulk_submission_runs_only_after_commit(rf, monkeypatch, settings, delete_selected, outcome):
    """Exercise real commit and savepoint boundaries with a separate reader connection."""
    from django.contrib.auth import get_user_model

    request = make_htmx_request(rf, method="post")
    request.user = get_user_model().objects.create_user(username=f"bulk-{outcome}")
    view = HarnessView(request)
    settings.TASK_COORDINATOR_DATABASE_ALIAS = Book.objects.db
    manager = AsyncManager()
    monkeypatch.setattr("powercrud.task_coordinator.database_execution.validate_database_alias", lambda alias: None)
    task_key = manager.generate_task_name()
    alias = Book.objects.db
    observed = []
    registered_aliases = []
    on_commit = transaction.on_commit

    def register(callback, *, using):
        """Record the alias without replacing Django's real callback handling."""
        registered_aliases.append(using)
        on_commit(callback, using=using)

    def read_title(pk):
        """Use a separate database connection to model a worker's read."""
        try:
            return Book.objects.using(alias).get(pk=pk).title
        finally:
            connections[alias].close()

    def submit(worker, model_path, selected_ids, *args, task_key, **kwargs):
        """Capture committed input when the view actually calls the launch API."""
        with ThreadPoolExecutor(max_workers=1) as pool:
            title = pool.submit(read_title, selected_ids[0]).result(timeout=5)
        observed.append((worker, title))
        if outcome == "rejected":
            raise SubmissionRejected(task_key, "Preparation refused")
        if outcome == "uncertain":
            raise SubmissionUncertain(task_key, "Acknowledgement lost")

    monkeypatch.setattr(view, "get_async_manager", lambda: manager)
    monkeypatch.setattr(view, "_validate_async_manager", lambda manager: None)
    monkeypatch.setattr(manager, "launch_async_task", submit)
    monkeypatch.setattr(manager, "generate_task_name", lambda: task_key)
    monkeypatch.setattr(transaction, "on_commit", register)

    with transaction.atomic(using=alias):
        with transaction.atomic(using=alias):
            author = Author.objects.create(name="Bulk commit author")
            book = Book.objects.create(
                title="Committed bulk input", author=author, published_date=date(2024, 1, 1),
                isbn="4444444444444", pages=20,
            )
            response = view._handle_async_bulk_operation(
                request, [book.pk], delete_selected, [], [], [],
            )
            assert b"Waiting to submit after the database commits." in response.content, (
                "The response must acknowledge deferred submission."
            )
            assert b"Bulk Operation Queued" not in response.content, "A deferred launch is not yet queued."
            assert "HX-Trigger" not in response, "Only a confirmed inline launch emits the queued event."
            assert not observed, "The worker cannot receive the task before commit."
            if outcome == "savepoint":
                transaction.set_rollback(True, using=alias)
        assert not observed, "A released savepoint is not an outer commit."
        if outcome == "rollback":
            transaction.set_rollback(True, using=alias)

    assert registered_aliases == [alias], "Register the callback on the worker's data connection."
    if outcome in {"rollback", "savepoint"}:
        assert not observed, "Rollback must discard the launch callback."
        assert manager.get_task_identity(task_key) is None, "Rollback leaves no execution identity."
        assert manager.get_progress(task_key) is None, "Rollback leaves no progress entry."
        return
    worker = "bulk_delete_task" if delete_selected else "bulk_update_task"
    assert observed == [(f"powercrud.tasks.{worker}", "Committed bulk input")], (
        "The submission must run once and a separate reader must see the committed row."
    )
    if outcome in {"rejected", "uncertain"}:
        poll_request = rf.get("/", {"task_name": task_key})
        poll_request.user = request.user
        poll = progress_view(manager_factory=lambda: manager)(poll_request)
        result = json.loads(poll.content)
        assert result["reason"] == f"submission_{outcome}", "Deferred errors must reach progress."
        assert result["terminal"] is (outcome == "rejected"), "Only definite rejection settles submission."
        expected_status = 286 if outcome == "rejected" else 200
        assert poll.status_code == expected_status, "Only definite rejection should stop polling immediately."

@pytest.mark.django_db
def test_bulk_edit_process_post_update_error(rf, fake_render):
    author = Author.objects.create(name="Alpha")
    book = Book.objects.create(
        title="Needs Update",
        author=author,
        published_date="2024-01-01",
        bestseller=False,
        isbn="6666666666666",
        pages=22,
    )

    request = make_htmx_request(
        rf,
        method="post",
        data={
            "bulk_submit": "1",
            "selected_ids[]": [book.pk],
            "fields_to_update": ["author"],
            "author": str(author.pk),
        },
    )
    view = HarnessView(request)
    view.persist_bulk_update = lambda **kwargs: {
        "success": False,
        "errors": [("author", ["bad value"])],
        "success_records": 0,
    }

    response = view.bulk_edit(request)

    assert response.template_name.endswith("bulk_edit_form.html")
    trigger = json.loads(response["HX-Trigger"])
    assert trigger["formError"] is True
    assert response["HX-Retarget"] == view.get_modal_target()


@pytest.mark.django_db
def test_bulk_edit_process_post_uses_persist_bulk_update_hook(rf):
    author = Author.objects.create(name="Hook Author")
    book = Book.objects.create(
        title="Needs Hook",
        author=author,
        published_date="2024-01-01",
        bestseller=False,
        isbn="6868686868686",
        pages=22,
    )

    request = make_htmx_request(
        rf,
        method="post",
        data={
            "bulk_submit": "1",
            "selected_ids[]": [book.pk],
            "fields_to_update": ["author"],
            "author": str(author.pk),
        },
    )
    view = HarnessView(request)
    captured = {}

    def fake_persist_bulk_update(*, queryset, fields_to_update, field_data, progress_callback=None):
        captured["queryset_ids"] = [obj.pk for obj in queryset]
        captured["fields_to_update"] = fields_to_update
        captured["field_data"] = field_data
        captured["progress_callback"] = progress_callback
        return {"success": True, "success_records": len(captured["queryset_ids"]), "errors": []}

    view.persist_bulk_update = fake_persist_bulk_update

    response = view.bulk_edit(request)

    assert captured["queryset_ids"] == [book.pk], (
        "Sync bulk update should pass the selected queryset through persist_bulk_update."
    )
    assert captured["fields_to_update"] == ["author"], (
        "Sync bulk update should pass the normalized fields_to_update list through persist_bulk_update."
    )
    assert captured["field_data"][0]["field"] == "author", (
        "Sync bulk update should pass the normalized field_data payload through persist_bulk_update."
    )
    assert json.loads(response["HX-Trigger"]) == {
        "bulkEditSuccess": True,
        "refreshTable": True,
    }, (
        "Sync bulk update responses should preserve the existing success trigger after routing through persist_bulk_update."
    )


@pytest.mark.django_db
def test_bulk_field_info_uses_policy_owned_controls_for_selects(rf):
    """Bulk controls must use selected-pack select and multiselect presentation."""
    request = make_htmx_request(rf)
    view = HarnessView(request)
    field_info = view._get_bulk_field_info(["author", "genres", "bestseller"])

    assert (
        field_info["author"]["searchable_select"] is True
    ), "ForeignKey bulk fields should opt into searchable-select enhancement."
    assert (
        field_info["bestseller"]["searchable_select"] is False
    ), "Boolean bulk fields should remain native selects and not use searchable-select enhancement."
    assert field_info["genres"]["control"].field.widget.attrs.get(
        "data-powercrud-searchable-multiselect"
    ) == "true", "Bulk M2M controls should receive the pack multiselect enhancement."
    assert field_info["genres"]["control"].field.widget.attrs.get(
        "data-powercrud-widget-variant"
    ) == "standard", "Bulk M2M controls should retain the standard, non-inline variant."


@pytest.mark.django_db
def test_bulk_edit_get_forwards_focused_form_candidates(rf, monkeypatch):
    """Direct bulk-form responses should retain model-first focused candidates."""
    author = Author.objects.create(name="Focused Bulk Author")
    book = Book.objects.create(
        title="Focused Bulk Book",
        author=author,
        published_date=date(2024, 1, 1),
        bestseller=False,
        isbn="9780000000097",
        pages=1,
    )
    request = make_htmx_request(rf)
    view = HarnessView(request)
    view.get_focused_component_template_paths = lambda name: [
        f"sample/book_{name}.html",
        f"powercrud/daisyUI/partial/{name}.html",
    ]
    view.save_selected_ids_to_session(request, [book.pk])
    monkeypatch.setattr(
        "powercrud.mixins.bulk_mixin.view_mixin.render",
        lambda request, template, context: DummyResponse(template, context),
    )

    response = view.bulk_edit(request)

    assert response.context_data["bulk_form_template_paths"] == [
        "sample/book_bulk_form.html",
        "powercrud/daisyUI/partial/bulk_form.html",
    ], "Bulk GET responses should retain model-first form-shell candidates."
    assert response.context_data["bulk_fields_template_paths"] == [
        "sample/book_bulk_fields.html",
        "powercrud/daisyUI/partial/bulk_fields.html",
    ], "Bulk GET responses should retain model-first field candidates."


def test_bulk_form_and_fields_components_preserve_script_free_contract(rf):
    """Focused bulk components should retain form hooks without functional scripts."""
    request = rf.get("/bulk-edit/")
    fields = render_to_string(
        "powercrud/daisyUI/partial/bulk_fields.html",
        {
            "field_info": {
                "author": {
                    "type": "ForeignKey",
                    "is_relation": True,
                    "is_m2m": False,
                    "verbose_name": "Author",
                    "null": True,
                    "bulk_choices": [Author(pk=1, name="Ada")],
                    "searchable_select": True,
                }
            }
        },
    )
    form = render_to_string(
        "powercrud/daisyUI/partial/bulk_form.html",
        {
            "request": request,
            "selected_count": 1,
            "selected_ids": ["7"],
            "model_name_plural": "books",
            "enable_bulk_update": True,
            "enable_bulk_delete": True,
            "modal_target": "bulkModalContent",
            "bulk_fields_template_paths": [
                "powercrud/daisyUI/partial/bulk_fields.html"
            ],
            "field_info": {},
        },
        request=request,
    )

    assert 'id="bulk-edit-form"' in form and 'name="selected_ids[]" value="7"' in form, (
        "The focused form should retain its form identity and selected-ID payload."
    )
    assert 'hx-target="#bulkModalContent"' in form and "data-powercrud-bulk-delete-submit" in form, (
        "The focused form should retain modal targeting and delete submission hooks."
    )
    assert 'name="fields_to_update" value="author"' in fields and 'data-powercrud-searchable-select="true"' in fields, (
        "Focused fields should retain submitted names and searchable-select metadata."
    )
    assert "<script" not in form + fields, (
        "Focused bulk form and field copies should not contain PowerCRUD functional JavaScript."
    )


@pytest.mark.parametrize(
    ("mode", "context", "expected"),
    [
        ("operation_errors", {"errors": [("author", ["Invalid author"])]}, "Invalid author"),
        ("error", {"error": "No records selected"}, "No records selected"),
        (
            "conflict",
            {"conflict_message": "Operation running", "selected_count": 2, "model_name_plural": "books"},
            "Operation running",
        ),
        (
            "queued",
            {"task_name": "task-1", "progress_url": "/progress/", "modal_id": "bulkModal"},
            "Bulk Operation Queued",
        ),
        (
            "queued",
            {
                "task_name": "task-1",
                "progress_url": "/progress/",
                "submission_message": "Waiting to submit after the database commits.",
            },
            "Waiting to submit after the database commits.",
        ),
    ],
)
def test_bulk_outcomes_component_renders_shared_async_progress_handler(mode, context, expected):
    """Queued outcome markup should use the one shared progress response handler."""
    rendered = render_to_string(
        "powercrud/daisyUI/partial/bulk_outcomes.html",
        {"bulk_outcome": mode, **context},
    )

    assert expected in rendered, "The selected bulk outcome should render its supplied feedback."
    if context.get("submission_message"):
        assert "Bulk Operation Queued" not in rendered, "Unconfirmed submissions must use neutral wording."
    if mode == "queued":
        assert 'hx-get="/progress/"' in rendered and '"task_name": "task-1"' in rendered, (
            "Queued outcomes should retain declarative progress polling context."
        )
        assert 'hx-swap="none"' in rendered and "PowerCRUDAsyncProgress" in rendered, (
            "Queued outcomes should render JSON through the shared safe progress handler without swapping response text."
        )


@pytest.mark.django_db
def test_bulk_field_info_uses_configured_field_labels(rf):
    """Bulk edit metadata should preserve configured field labels exactly."""
    request = make_htmx_request(rf)
    view = HarnessView(request)
    view.field_labels = {"author": "DDMS Execution Owner"}

    field_info = view._get_bulk_field_info(["author"])

    assert field_info["author"]["verbose_name"] == "DDMS Execution Owner", (
        "Bulk field metadata should use configured field_labels without title-casing."
    )


def test_bulk_edit_template_renders_nullable_charfield_choices_without_leaked_tags(rf):
    """Render nullable choice fields as one select without leaking template source."""
    request = rf.get("/bulk-edit/")
    rendered = render_to_string(
        "powercrud/daisyUI/bulk_edit_form.html#full_form",
        {
            "request": request,
            "selected_count": 2,
            "selected_ids": ["1", "2"],
            "bulk_fields": ["uptick_target_pattern"],
            "enable_bulk_update": True,
            "enable_bulk_delete": False,
            "model_name_plural": "ddm cases",
            "field_info": {
                "uptick_target_pattern": {
                    "type": "CharField",
                    "is_relation": False,
                    "is_m2m": False,
                    "verbose_name": "Uptick Target Pattern",
                    "null": True,
                    "blank": True,
                    "choices": [
                        ("task_and_remarks", "Task & Remarks"),
                        ("remarks_only", "Remarks only"),
                    ],
                    "searchable_select": False,
                }
            },
            "modal_target": "powercrudModalContent",
        },
        request=request,
    )

    assert "{% elif info.type ==" not in rendered, (
        "Bulk edit template tags should be parsed, not emitted into the modal."
    )
    assert 'name="uptick_target_pattern"' in rendered, (
        "Nullable CharField choices should render a select control for the bulk field."
    )
    assert '<option value="null">-- None --</option>' in rendered, (
        "Nullable choice fields should offer an explicit null option."
    )
    assert '<option value="task_and_remarks">Task &amp; Remarks</option>' in rendered, (
        "Bulk edit choice selects should include the model field choices."
    )
    assert 'type="number" name="uptick_target_pattern"' not in rendered, (
        "Choice fields should not fall through into the numeric field branch."
    )


def test_bulk_edit_template_preserves_acronym_labels(rf):
    """Bulk edit template should not title-case resolved labels."""
    request = rf.get("/bulk-edit/")
    rendered = render_to_string(
        "powercrud/daisyUI/bulk_edit_form.html#full_form",
        {
            "request": request,
            "selected_count": 2,
            "selected_ids": ["1", "2"],
            "bulk_fields": ["designated_execution_owner"],
            "enable_bulk_update": True,
            "enable_bulk_delete": False,
            "model_name_plural": "ddm cases",
            "field_info": {
                "designated_execution_owner": {
                    "type": "CharField",
                    "is_relation": False,
                    "is_m2m": False,
                    "verbose_name": "DDMS Execution Owner",
                    "null": False,
                    "blank": False,
                    "choices": None,
                    "searchable_select": False,
                }
            },
            "modal_target": "powercrudModalContent",
        },
        request=request,
    )

    assert "DDMS Execution Owner" in rendered, (
        "Bulk edit labels should render acronym labels exactly."
    )
    assert "Ddms Execution Owner" not in rendered, (
        "Bulk edit labels should not apply the title filter to acronym labels."
    )


def test_bulk_edit_template_hides_update_controls_when_update_denied(rf):
    """Delete-only bulk modals should not render field update controls."""
    request = rf.get("/bulk-edit/")
    rendered = render_to_string(
        "powercrud/daisyUI/bulk_edit_form.html#full_form",
        {
            "request": request,
            "selected_count": 2,
            "selected_ids": ["1", "2"],
            "bulk_fields": ["author"],
            "enable_bulk_update": False,
            "enable_bulk_delete": True,
            "model_name_plural": "books",
            "field_info": {
                "author": {
                    "type": "CharField",
                    "is_relation": False,
                    "is_m2m": False,
                    "verbose_name": "Author",
                    "null": False,
                    "blank": False,
                    "choices": None,
                    "searchable_select": False,
                }
            },
            "modal_target": "powercrudModalContent",
        },
        request=request,
    )

    assert "Select which fields to update" not in rendered
    assert 'name="fields_to_update"' not in rendered
    assert "Apply Changes" not in rendered
    assert "Delete All Selected Items" in rendered


def test_bulk_edit_template_hides_delete_controls_when_delete_denied(rf):
    """Update-only bulk modals should not render delete controls."""
    request = rf.get("/bulk-edit/")
    rendered = render_to_string(
        "powercrud/daisyUI/bulk_edit_form.html#full_form",
        {
            "request": request,
            "selected_count": 2,
            "selected_ids": ["1", "2"],
            "bulk_fields": ["author"],
            "enable_bulk_update": True,
            "enable_bulk_delete": False,
            "model_name_plural": "books",
            "field_info": {
                "author": {
                    "type": "CharField",
                    "is_relation": False,
                    "is_m2m": False,
                    "verbose_name": "Author",
                    "null": False,
                    "blank": False,
                    "choices": None,
                    "searchable_select": False,
                }
            },
            "modal_target": "powercrudModalContent",
        },
        request=request,
    )

    assert "Select which fields to update" in rendered
    assert 'name="fields_to_update"' in rendered
    assert "Apply Changes" in rendered
    assert "Delete All Selected Items" not in rendered
    assert 'data-powercrud-bulk-delete-submit' not in rendered


@pytest.mark.django_db
def test_bulk_choices_apply_static_field_queryset_filters(rf):
    request = make_htmx_request(rf)
    view = StaticBulkHarnessView(request)
    author_alpha = Author.objects.create(name="Alpha")
    author_beta = Author.objects.create(name="Beta")
    field = Book._meta.get_field("author")

    qs = view.get_bulk_choices_for_field("author", field)
    author_names = list(qs.values_list("name", flat=True))

    assert author_names == [
        "Alpha"
    ], "Bulk relation choices should apply static field queryset filters from field_queryset_dependencies."
    assert (
        author_beta.name not in author_names
    ), "Bulk relation choices should exclude rows that fail the declared static field queryset filters."


@pytest.mark.django_db
def test_bulk_choices_use_dependency_ordering_when_present(rf):
    request = make_htmx_request(rf)
    view = StaticBulkHarnessView(request)
    Author.objects.create(name="Aardvark")
    Author.objects.create(name="Alpha")
    field = Book._meta.get_field("author")

    qs = view.get_bulk_choices_for_field("author", field)
    author_names = list(qs.values_list("name", flat=True))

    assert author_names == [
        "Aardvark",
        "Alpha",
    ], "Bulk declarative field queryset ordering should be applied after static filtering."


@pytest.mark.django_db
def test_bulk_choices_override_can_bypass_static_field_queryset_filters(rf):
    class OverrideBulkHarnessView(StaticBulkHarnessView):
        def get_bulk_choices_for_field(self, field_name, field):
            return field.related_model.objects.order_by("name")

    request = make_htmx_request(rf)
    view = OverrideBulkHarnessView(request)
    Author.objects.create(name="Alpha")
    Author.objects.create(name="Beta")
    field = Book._meta.get_field("author")

    qs = view.get_bulk_choices_for_field("author", field)
    author_names = list(qs.values_list("name", flat=True))

    assert author_names == [
        "Alpha",
        "Beta",
    ], "Overridden get_bulk_choices_for_field should retain full control over bulk relation choices instead of reapplying declarative static filters."


@pytest.mark.django_db
@pytest.mark.parametrize("operation", ["update", "delete"])
@pytest.mark.parametrize("rule", ["permission", "workflow"])
def test_bulk_row_decision_precedes_conflict(rf, fake_render, operation, rule):
    """The row decision stops a batch before consulting conflict state."""
    author = Author.objects.create(name="Selected author")
    book = Book.objects.create(
        title="Selected record", author=author, published_date=date(2024, 1, 1),
        isbn="4433882211000", pages=10,
    )
    data = {"bulk_submit": "1", "selected_ids[]": [book.pk]}
    if operation == "delete":
        data["delete_selected"] = "1"
    request = make_htmx_request(rf, method="post", data=data)
    view = HarnessView(request)
    view.get_conflict_checking_enabled = lambda: True

    def unexpected_call(*args, **kwargs):
        """Fail if the request passes the required early refusal."""
        pytest.fail("The row decision must precede conflict checks and persistence")

    view._check_for_conflicts = unexpected_call
    view.persist_bulk_update = unexpected_call
    view._perform_bulk_delete = unexpected_call
    view._handle_async_bulk_operation = unexpected_call
    if rule == "permission":
        setattr(view, f"has_power_{operation}_permission", lambda _request, _obj: False)
        setattr(view, f"can_{operation}_object", unexpected_call)
    else:
        setattr(view, f"can_{operation}_object", lambda _obj, _request: False)
        setattr(view, f"get_{operation}_disabled_reason", lambda _obj, _request: "Record is closed.")

    response = view.bulk_edit(request)
    assert "1 selected records" in response.context_data["error"], "Report the blocked count"
    assert ("Record is closed." in response.context_data["error"]) == (
        rule == "workflow"
    ), "Only a permitted row may expose its workflow reason"


@pytest.mark.django_db
def test_bulk_selection_review_preserves_other_saved_records(rf, fake_render):
    """Reviewing an unavailable selection preserves the independent saved selection."""
    author = Author.objects.create(name="Selection author")
    available, other = [
        Book.objects.create(
            title=f"Record {number}", author=author, published_date=date(2024, 1, 1),
            isbn=f"55443322110{number:02d}", pages=10,
        )
        for number in range(2)
    ]
    request = make_htmx_request(
        rf, data={"selected_ids[]": [available.pk, "unavailable"]},
    )
    view = HarnessView(request)
    view.save_selected_ids_to_session(request, [available.pk, other.pk, "unavailable"])

    response = view.bulk_edit(request)

    assert response.context_data["review_ids"] == [str(available.pk)], (
        "Review must use the remaining submitted records"
    )
    assert view.get_selected_ids_from_session(request) == [
        str(available.pk), str(other.pk)
    ], "The saved selection must retain unrelated records"


@pytest.mark.django_db
@pytest.mark.parametrize("source", ["query", "post", "json", "session"])
def test_bulk_open_uses_distinct_scoped_selection(rf, fake_render, source):
    """All opening transports pass through the view scope before rendering."""
    from django.db.models import Value

    author = Author.objects.create(name="Available author")
    book = Book.objects.create(
        title="Available record", author=author, published_date=date(2024, 1, 1),
        isbn="9944221100000", pages=10,
    )
    ids = [str(book.pk), str(book.pk)]
    if source == "query":
        request = make_htmx_request(rf, data={"selected_ids[]": ids})
    elif source == "post":
        request = make_htmx_request(rf, method="post", data={"selected_ids[]": ids})
    elif source == "json":
        request = rf.post("/", {"selected_ids": ids}, content_type="application/json")
        request.htmx = True
        SessionMiddleware(lambda req: None).process_request(request)
    else:
        request = make_htmx_request(rf)
    view = HarnessView(request)
    if source == "session":
        view.save_selected_ids_to_session(request, ids)
    view.get_queryset = lambda: Book.objects.filter(author=author).annotate(
        workflow_state=Value("open"),
    )

    response = view.bulk_edit(request)

    assert response.context_data["selected_ids"] == [str(book.pk)], (
        "The modal must carry the normalized selection for each transport"
    )
    assert response.context_data["selected_count"] == 1, (
        "Repeated IDs must count as one selected record"
    )


@pytest.fixture
def review_records(db):
    """Create two records for view and choice checks."""
    author = Author.objects.create(name="Primary")
    other = Author.objects.create(name="Secondary")
    return [
        Book.objects.create(
            title=owner.name, author=owner, published_date=date(2024, 1, 1),
            isbn=f"551133000000{number}", pages=10,
        )
        for number, owner in enumerate((author, other))
    ]


def forbid_bulk_execution(view, monkeypatch):
    """Make the write and queue boundaries fail immediately if reached."""
    def unexpected(*args, **kwargs):
        """Identify an invalid request that passed validation."""
        pytest.fail("The request reached the execution boundary")

    for method in ("persist_bulk_update", "_perform_bulk_delete", "_handle_async_bulk_operation"):
        monkeypatch.setattr(view, method, unexpected)


@pytest.mark.parametrize("operation", ["update", "delete"])
@pytest.mark.parametrize("mixed", [False, True])
@pytest.mark.parametrize("use_worker", [False, True])
def test_bulk_selection_eligibility(
    rf, fake_render, review_records, monkeypatch, operation, mixed, use_worker,
):
    """The full selection must be eligible before any execution."""
    eligible, unavailable = review_records
    ids = [eligible.pk, unavailable.pk] if mixed else [unavailable.pk]
    data = {"bulk_submit": "1", "selected_ids[]": ids}
    if operation == "delete":
        data["delete_selected"] = "1"
    else:
        data.update(fields_to_update=["author"], author=eligible.author_id)
    request = make_htmx_request(rf, method="post", data=data)
    view = HarnessView(request)
    view.get_queryset = lambda: Book.objects.filter(pk=eligible.pk)
    view.should_process_async = lambda count: use_worker
    forbid_bulk_execution(view, monkeypatch)

    response = view.bulk_edit(request)

    assert "no longer available" in response.context_data["error"], "Explain the selection refusal"
    assert response.context_data["review_ids"] == ([str(eligible.pk)] if mixed else []), (
        "Only eligible records may appear in the review form"
    )
    for record in review_records:
        assert Book.objects.get(pk=record.pk).author_id == record.author_id, (
            "Neither record may be deleted or updated"
        )


@pytest.mark.parametrize("field,action", [
    ("author", None), ("genres", "add"), ("genres", "remove"), ("genres", "replace"),
])
def test_bulk_relation_choices(rf, fake_render, review_records, monkeypatch, field, action):
    """Only offered choices pass the request validation boundary."""
    from sample.models import Genre

    book, other = review_records
    if action is None:
        offered, excluded = book.author, other.author
    else:
        offered = Genre.objects.create(name="Offered")
        excluded = Genre.objects.create(name="Excluded")
        if action == "remove":
            book.genres.add(excluded)

    data = {"bulk_submit": "1", "selected_ids[]": [book.pk], "fields_to_update": [field]}
    if action is not None:
        data[f"{field}_action"] = action

    request = make_htmx_request(rf, method="post", data={**data, field: excluded.pk})
    view = HarnessView(request)
    view.bulk_fields = [field]
    view.get_bulk_choices_for_field = lambda field_name, field: [offered]
    forbid_bulk_execution(view, monkeypatch)

    refused = view.bulk_edit(request)
    assert "Choose an available value" in refused.context_data["error"], "Show a choice error"

    request = make_htmx_request(rf, method="post", data={**data, field: offered.pk})
    reached = []
    def record_execution(**kwargs):
        """Capture the accepted request without persisting it."""
        reached.append(kwargs["field_data"])
        return {"success": True, "success_records": 1, "errors": []}

    monkeypatch.setattr(view, "persist_bulk_update", record_execution)
    assert view.bulk_edit(request).status_code == 200, "An offered value must succeed"
    assert len(reached) == 1, "The offered value must reach the persistence boundary"


@pytest.mark.parametrize("hook", ["has_power_update_permission", "can_update_object"])
def test_bulk_policy_exception(rf, fake_render, review_records, monkeypatch, hook):
    """An exception checking a row prevents the action."""
    book, _ = review_records
    request = make_htmx_request(rf, method="post", data={
        "bulk_submit": "1", "selected_ids[]": [book.pk],
        "fields_to_update": ["author"], "author": book.author_id,
    })
    view = HarnessView(request)

    def broken_rule(*args):
        """Simulate an application hook failure."""
        raise RuntimeError("Private hook details")

    setattr(view, hook, broken_rule)
    forbid_bulk_execution(view, monkeypatch)
    response = view.bulk_edit(request)
    assert "do not allow" in response.context_data["error"], "Show a generic refusal"
    assert "Private hook details" not in response.context_data["error"], "Keep exception details private"


@pytest.mark.parametrize("mode", ["override", "legacy_pack", "custom_fragment"])
def test_bulk_review_template_compatibility(rf, review_records, settings, mode):
    """Resolve the full fragment through Django's loaders."""
    from copy import deepcopy

    available, unavailable = review_records
    templates = deepcopy(settings.TEMPLATES)
    engine = templates[0]
    engine["APP_DIRS"] = False
    custom = {"custom/partial/bulk_edit_errors.html": "Existing error template"}
    if mode == "custom_fragment":
        custom["custom/partial/bulk_edit_errors.html"] = (
            "{% load powercrud_partials %}"
            "{% partialdef bulk_selection_review %}Custom review {{ error }}{% endpartialdef %}"
        )
    loaders = [
        ("django.template.loaders.locmem.Loader", custom),
        "django.template.loaders.app_directories.Loader",
    ]
    if django.VERSION < (6, 0):
        loaders = [("template_partials.loader.Loader", loaders)]
    engine["OPTIONS"]["loaders"] = loaders
    settings.TEMPLATES = templates
    request = make_htmx_request(rf, data={"selected_ids[]": [available.pk, unavailable.pk]})
    view = HarnessView(request)
    view.get_queryset = lambda: Book.objects.filter(pk=available.pk)
    if mode == "legacy_pack":
        view.templates_path = "custom"
    else:
        view.template_override_path = "custom"

    response = view.bulk_edit(request)
    assert response.status_code == 200, "An older template must still render a notice"
    assert b"no longer available" in response.content, "The reason must be rendered"
    if mode == "custom_fragment":
        assert b"Custom review" in response.content, "The project fragment takes precedence"
    else:
        assert b"Review remaining selection" in response.content, "Offer review for the remaining record"
        assert b'name="bulk_submit"' not in response.content, "Opening a review must not submit a mutation"
        assert (b'btn-sm btn-primary' in response.content) == (mode == "override"), (
            "Prefer the selected pack before the neutral fallback"
        )


def test_bulk_choices_failure_is_logged_and_field_is_omitted(
    rf, review_records, caplog, capsys, monkeypatch,
):
    """Report an unavailable field to the log while rendering the remaining form."""
    book, _ = review_records
    request = make_htmx_request(rf, data={"selected_ids[]": [book.pk]})
    view = HarnessView(request)
    view.bulk_fields = ["author", "title"]

    def broken_choices(field_name, field):
        """Simulate a downstream relation choices failure."""
        raise RuntimeError("Choices are temporarily unavailable")

    monkeypatch.setattr(view, "get_bulk_choices_for_field", broken_choices)
    response = view.bulk_edit(request)
    assert response.status_code == 200, "The bulk form should still open"
    assert b'value="title"' in response.content, "The working field should still be offered"
    assert b'value="author"' not in response.content, "The broken field should be omitted"

    records = [
        record for record in caplog.records
        if record.getMessage() == "Could not build bulk field author for HarnessView"
    ]
    assert len(records) == 1 and records[0].exc_info is not None, (
        "Log the field, view class and exception traceback"
    )
    assert capsys.readouterr().out == "", "Bulk field failures should use logging"


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("inside_transaction", [False, True])
@pytest.mark.parametrize("refusal", ["scope", "permission", "row_rule", "relation", "conflict"])
def test_async_refusal_leaves_no_launch_state(
    rf, fake_render, review_records, settings, monkeypatch, inside_transaction, refusal,
):
    """Refused requests create neither queued jobs nor coordinator launch state."""
    from contextlib import nullcontext

    from django.contrib.auth import get_user_model
    from django_q.models import OrmQ, Task
    from powercrud.task_coordinator.models import Execution, PendingAccess, Resource

    book, other = review_records
    alias = Book.objects.db
    settings.TASK_COORDINATOR_DATABASE_ALIAS = alias
    request = make_htmx_request(rf, method="post", data={
        "bulk_submit": "1", "selected_ids[]": [book.pk],
        "fields_to_update": ["author"], "author": other.author_id if refusal == "relation" else book.author_id,
    })
    request.user = get_user_model().objects.create_user(username="refused-bulk")
    view = HarnessView(request)
    view.should_process_async = lambda count: True
    view.get_conflict_checking_enabled = lambda: True
    view.get_bulk_choices_for_field = lambda field_name, field: [book.author]
    conflict_checks = []
    view._check_for_conflicts = lambda ids: conflict_checks.append(ids) or True
    if refusal == "scope":
        view.get_queryset = lambda: Book.objects.filter(pk=other.pk)
    elif refusal == "permission":
        view.has_power_update_permission = lambda request, obj: False
    elif refusal == "row_rule":
        view.can_update_object = lambda obj, request: False

    def unexpected_launch(*args, **kwargs):
        """Prevent any unexpected queue write while testing a refusal."""
        pytest.fail("A refused request must not dispatch a job")

    monkeypatch.setattr(AsyncManager, "launch_async_task", unexpected_launch)
    callbacks = []
    on_commit = transaction.on_commit

    def record_on_commit(callback, *args, **kwargs):
        """Observe registrations even when they are consumed at a real commit."""
        callbacks.append(callback)
        return on_commit(callback, *args, **kwargs)

    monkeypatch.setattr(transaction, "on_commit", record_on_commit)
    models = (Execution, PendingAccess, Resource, OrmQ, Task)
    before = [model.objects.using(alias).count() for model in models]
    guard = transaction.atomic(using=alias) if inside_transaction else nullcontext()
    with guard:
        response = view.bulk_edit(request)
        assert [model.objects.using(alias).count() for model in models] == before, (
            "The rejected request must leave no durable launch state inside the transaction"
        )
    assert response.status_code == 200, "A validation refusal should render in the bulk modal"
    assert not callbacks, "Refused requests must not register deferred submission"
    assert [model.objects.using(alias).count() for model in models] == before, (
        "No job, execution, pending submission or reservation may survive the refusal"
    )
    assert bool(conflict_checks) == (refusal == "conflict"), (
        "Conflict checking must follow successful scope, permission, row and relation checks"
    )
