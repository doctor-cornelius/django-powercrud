import importlib
import json
import os
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

import pytest
from django.contrib.sessions.middleware import SessionMiddleware
from django.http import HttpResponse
from django.test import RequestFactory
from django.urls import include, path, reverse
from neapolitan.views import CRUDView, Role

from sample.models import Author, Book


def _assert_q2_absent():
    """Prove both the package and its installed distribution are unavailable."""
    from importlib.metadata import PackageNotFoundError, distribution
    from importlib.util import find_spec

    assert find_spec("django_q") is None, "The isolated interpreter must not see django_q."
    with pytest.raises(PackageNotFoundError):
        distribution("django-q2")


@pytest.fixture
def synchronous_edit_urls(settings):
    """Mount a plain PowerCRUD view with the test project's own base template."""
    from powercrud.mixins import PowerCRUDMixin

    class AuthorEditView(PowerCRUDMixin, CRUDView):
        """Edit one field through the ordinary synchronous PowerCRUD form."""

        model = Author
        fields = ["name"]
        form_fields = ["name"]
        base_template_path = "minimal_base.html"
        namespace = "minimal"
        url_base = "author"
        use_htmx = False
        use_modal = False
        use_crispy = False

    urlconf = ModuleType("minimal_powercrud_urls")
    urlconf.urlpatterns = [path("", include((AuthorEditView.get_urls(), "minimal")))]
    settings.ROOT_URLCONF = urlconf
    settings.MIDDLEWARE = [*settings.MIDDLEWARE, "django_htmx.middleware.HtmxMiddleware"]
    templates = {**settings.TEMPLATES[0], "APP_DIRS": False}
    templates["OPTIONS"] = {
        **templates["OPTIONS"],
        "loaders": [
            ("django.template.loaders.locmem.Loader", {"minimal_base.html": "{% block content %}{% endblock %}"}),
            "django.template.loaders.app_directories.Loader",
        ],
    }
    settings.TEMPLATES = [templates]


@pytest.mark.django_db
def test_routed_synchronous_edit_persists(client, synchronous_edit_urls):
    """Render, submit, and persist an edit with the minimal project settings."""
    if os.environ.get("POWERCRUD_TEST_REQUIRE_Q2_ABSENT") == "1":
        _assert_q2_absent()

    author = Author.objects.create(name="Original author")
    url = reverse("minimal:author-update", args=[author.pk])
    form = client.get(url)
    assert form.status_code == 200, "The normal edit form must render."
    assert b"Original author" in form.content, "The form must display the saved field value."

    response = client.post(url, {"name": "Renamed author"})
    assert response.status_code == 302, "The valid form should save and redirect."
    author.refresh_from_db()
    assert author.name == "Renamed author", "The synchronous POST must persist its update."


def test_explicit_launch_reports_missing_q2_without_task_state(settings, tmp_path):
    """Explicit launch in the isolated environment fails before retaining work."""
    if os.environ.get("POWERCRUD_TEST_REQUIRE_Q2_ABSENT") != "1":
        pytest.skip("This case requires the isolated environment without django-q2.")
    _assert_q2_absent()

    from task_coordinator.q2 import Q2Adapter
    from powercrud.async_manager import AsyncConfigurationError, AsyncManager

    settings.POWERCRUD_SETTINGS = {"ASYNC_ENABLED": True}
    settings.CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.filebased.FileBasedCache",
            "LOCATION": tmp_path / "async-cache",
        },
    }
    manager = AsyncManager()
    task_key = "missing-django-q2"
    conflicts = {Author._meta.label: {1}}
    with patch.object(Q2Adapter, "submit") as submit:
        with pytest.raises(AsyncConfigurationError, match="django-q2 is not installed"):
            manager.launch_async_task(str, task_key=task_key, conflict_ids=conflicts)
        submit.assert_not_called()
    assert manager.get_task_identity(task_key) is None, "Failed validation must not retain an identity."
    assert manager.get_progress(task_key) is None, "Failed validation must not create progress."
    assert not manager.is_active_task(task_key), "Failed validation must not register active work."
    assert not manager.check_conflict(conflicts), "Failed validation must leave the resource unreserved."


def test_explicit_async_use_reports_missing_coordinator():
    """Fail before constructing a manager or accessing any task state."""
    if os.environ.get("POWERCRUD_TEST_BLOCK_ASYNC_IMPORTS") != "1":
        pytest.skip("This case requires blocked imports for the optional distributions.")

    from powercrud.async_manager import AsyncConfigurationError, AsyncManager

    with pytest.raises(AsyncConfigurationError, match=r"install django-powercrud\[async\]"):
        AsyncManager().launch_async_task(str)
    assert "task_coordinator" not in sys.modules, "Sync startup must work without the coordinator."
    assert "django_q" not in sys.modules, "Sync startup must work without django-q2."


def _reload_powercrud_mixins():
    """
    Remove cached mixin modules so imports see the current settings.
    """
    for name in list(sys.modules.keys()):
        if name == "powercrud.mixins" or name.startswith("powercrud.mixins."):
            sys.modules.pop(name, None)
    return importlib.import_module("powercrud.mixins")


def test_powercrud_mixin_imports_without_async_stack():
    """
    Smoke-test that importing PowerCRUDMixin does not require async dependencies
    such as django_q or POWERCRUD_SETTINGS. When run under tests.settings_minimal
    this simulates a minimal project that has not enabled async at all.
    """
    mixins_module = _reload_powercrud_mixins()
    assert hasattr(mixins_module, "PowerCRUDMixin")


def test_builtin_template_pack_resolves_without_powercrud_settings():
    """The dormant default declaration must not require optional project configuration."""
    from powercrud.template_packs import get_selected_template_pack

    template_pack = get_selected_template_pack()

    assert template_pack.identity == "daisyui", (
        "Minimal projects without POWERCRUD_SETTINGS should select the compatible pack."
    )


def _attach_session(request):
    SessionMiddleware(lambda req: None).process_request(request)
    request.session.save()
    return request


def _build_non_async_view_class():
    from powercrud.mixins import PowerCRUDMixin

    class _ShowFormTerminal:
        def show_form(self, request, *args, **kwargs):
            return HttpResponse("show-form-ok")

    class NonAsyncPowerCRUDView(PowerCRUDMixin, _ShowFormTerminal, CRUDView):
        model = Book
        fields = ["id", "title", "author", "published_date"]
        form_fields = ["title", "author", "published_date"]
        bulk_fields = ["author"]
        bulk_delete = True
        use_htmx = True
        use_modal = True
        templates_path = "powercrud/daisyUI"
        base_template_path = "powercrud/base.html"
        namespace = "sample"
        url_base = "book"
        template_name_suffix = "_form"
        role = Role.UPDATE

        def __init__(self, request):
            self.request = request
            self.kwargs = {}
            self._object = None

        def get_object(self):
            return self._object

    return NonAsyncPowerCRUDView


@pytest.mark.django_db
def test_show_form_sync_view_does_not_require_async_conflict_hooks():
    author = Author.objects.create(name="No Async")
    book = Book.objects.create(
        title="Sync Edit",
        author=author,
        published_date="2024-01-01",
        bestseller=False,
        isbn="8888888888888",
        pages=11,
    )
    request = _attach_session(RequestFactory().get("/"))
    request.htmx = SimpleNamespace(target=None)

    view_cls = _build_non_async_view_class()
    view = view_cls(request)
    view._object = book

    response = view.show_form(request)
    assert response.content == b"show-form-ok"


@pytest.mark.django_db
def test_bulk_delete_sync_view_does_not_require_async_processing_hooks():
    author = Author.objects.create(name="No Async")
    book = Book.objects.create(
        title="Sync Bulk",
        author=author,
        published_date="2024-01-01",
        bestseller=False,
        isbn="9999999999999",
        pages=12,
    )
    request = _attach_session(
        RequestFactory().post(
            "/",
            {"bulk_submit": "1", "delete_selected": "1", "selected_ids[]": [book.pk]},
        )
    )
    request.htmx = SimpleNamespace(target=None)

    view_cls = _build_non_async_view_class()
    view = view_cls(request)

    response = view.bulk_edit(request)
    assert json.loads(response["HX-Trigger"]) == {
        "bulkEditSuccess": True,
        "refreshTable": True,
    }
