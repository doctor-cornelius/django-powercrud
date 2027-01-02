from __future__ import annotations

import contextlib
from types import SimpleNamespace

import pytest
from django.core.exceptions import ValidationError
from django.test import override_settings

from powercrud.bulk_persistence import BulkUpdatePersistenceBackend
from powercrud import schedules, tasks, urls
from powercrud.async_outcomes import BusinessOutcome
from powercrud.task_coordinator.config import CoordinatorConfig
from powercrud.task_coordinator.reconstruction import current_binding


class DummyAsyncManager:
    def __init__(self):
        self.progress_updates = []

    def update_progress(self, task_name, message):
        self.progress_updates.append((task_name, message))


class DummyManagerConfig(DummyAsyncManager):
    def __init__(self, config=None):
        super().__init__()
        self.config = config

    def cleanup_completed_tasks(self):
        return {"cleaned": {"foo": {"reason": "done"}}}

    def validate_async_configuration(self):
        """Support async view preflight when reused as a test manager."""
        return None


class SnapshotWorkerManager(tasks.AsyncManager):
    """Exercise actual CRUD worker reconstruction through the public resolver."""

    def __init__(self, config=None):
        """Consume scoped coordination config and retain ordinary application config."""
        super().__init__()
        self.application_config = config


class DummyQueryset(list):
    def using(self, alias):
        """Keep the test rows on the requested database alias."""
        return self

    def order_by(self, field):
        """Return test rows in the worker's primary-key order."""
        return type(self)(sorted(self, key=lambda obj: getattr(obj, field)))

    def distinct(self):
        """Return the already distinct test records."""
        return self

    def count(self):
        return len(self)

    # emulate QuerySet.values_list used by bulk_edit_process_post
    def values_list(self, field_name, flat=False):
        return [getattr(obj, field_name) for obj in self]


class DummyModelManager:
    def __init__(self, items):
        self._items = items

    def filter(self, **kwargs):
        return DummyQueryset(self._items)


class DummyModel:
    _meta = SimpleNamespace(pk=SimpleNamespace(to_python=int))

    def __init__(self, items):
        self.objects = DummyModelManager(items)


class RecordingAsyncBulkBackend(BulkUpdatePersistenceBackend):
    """Test backend that records async worker delegation."""

    calls: list[dict] = []

    def persist_bulk_update(
        self,
        *,
        queryset,
        bulk_fields,
        fields_to_update,
        field_data,
        context,
        progress_callback=None,
    ):
        """Record the async worker payload and report progress once."""
        if progress_callback is not None:
            progress_callback(len(queryset), len(queryset))
        self.__class__.calls.append(
            {
                "config": self.config,
                "queryset": queryset,
                "bulk_fields": bulk_fields,
                "fields_to_update": fields_to_update,
                "field_data": field_data,
                "context": context,
            }
        )
        return {
            "success": True,
            "success_records": len(queryset),
            "errors": [],
        }


def test_bulk_workers_reconstruct_manager_under_snapshot(monkeypatch):
    """Both CRUD workers bind snapshot config before invoking the legacy resolver."""
    snapshot = CoordinatorConfig(cache_name="worker-cache").to_snapshot()
    scopes = []
    inside_scope = {"active": False}
    manager = DummyAsyncManager()

    @contextlib.contextmanager
    def capture_scope(config, executor):
        scopes.append((config, executor))
        inside_scope["active"] = True
        try:
            yield
        finally:
            inside_scope["active"] = False

    def resolve(cls, manager_class_path=None, config=None):
        assert inside_scope["active"], "CRUD manager resolution must run inside the snapshot scope"
        return manager

    class StubBulkMixin:
        def _perform_bulk_delete(self, queryset, progress_callback=None):
            return {"success": True, "success_records": len(queryset), "errors": []}

    class StubBackend:
        def persist_bulk_update(self, **kwargs):
            return {"success": True, "success_records": len(kwargs["queryset"]), "errors": []}

    monkeypatch.setattr(tasks, "construction_scope", capture_scope)
    monkeypatch.setattr(tasks.AsyncManager, "resolve_manager", classmethod(resolve))
    monkeypatch.setattr(tasks, "apps", SimpleNamespace(get_model=lambda path: DummyModel([SimpleNamespace(pk=1)])))
    monkeypatch.setattr(tasks, "BulkMixin", StubBulkMixin)
    monkeypatch.setattr(tasks, "resolve_bulk_update_persistence_backend", lambda path, config=None: StubBackend())

    deleted = tasks.bulk_delete_task(
        "sample.Book", [1], 1, task_key="delete-key", _coordinator_config=snapshot
    )
    updated = tasks.bulk_update_task(
        "sample.Book", [1], 1, [], [], [], task_key="update-key",
        _coordinator_config=snapshot,
    )
    assert isinstance(deleted, BusinessOutcome) and deleted.status == "success", "Bulk delete should return an explicit successful business outcome"
    assert updated.status == "success", "Bulk update should return an explicit successful business outcome"
    assert [config.cache_name for config, _executor in scopes] == [
        "worker-cache", "worker-cache"
    ], "Each worker must reconstruct the supplied coordinator cache configuration"
    assert all(executor is not None for _config, executor in scopes), "Snapshot scopes must bind a q2 adapter"


@pytest.mark.parametrize("worker,args", [
    (tasks.bulk_delete_task, ("sample.Book", [1], 1)),
    (tasks.bulk_update_task, ("sample.Book", [1], 1, [], [], [])),
])
@pytest.mark.parametrize("with_snapshot", [False, True])
def test_crud_worker_actual_resolver_location_and_legacy_arguments(monkeypatch, worker, args, with_snapshot):
    """Actual public resolution must honor snapshots while preserving snapshot-free calls."""
    resolved = []
    public_resolve = tasks.AsyncManager.resolve_manager
    config = CoordinatorConfig(cache_name="default", key_namespace="crud-worker-snapshot", progress_ttl=43)
    application_config = ("worker", frozenset({1, 2}))
    path = f"{SnapshotWorkerManager.__module__}.{SnapshotWorkerManager.__qualname__}"

    def resolve(cls, manager_class_path, config=None):
        """Observe the legacy resolver arguments without replacing its behavior."""
        manager = public_resolve(manager_class_path, config=config)
        resolved.append((manager_class_path, config, manager, current_binding()))
        return manager

    class StubBulkMixin:
        """Keep delete business work separate from reconstruction verification."""

        def _perform_bulk_delete(self, queryset, progress_callback=None):
            """Return the existing successful operation payload."""
            return {"success": True, "success_records": 1, "errors": []}

    class StubBackend:
        """Keep update persistence separate from reconstruction verification."""

        def persist_bulk_update(self, **kwargs):
            """Return the existing successful persistence payload."""
            return {"success": True, "success_records": 1, "errors": []}

    monkeypatch.setattr(tasks.AsyncManager, "resolve_manager", classmethod(resolve))
    monkeypatch.setattr(tasks, "apps", SimpleNamespace(get_model=lambda path: DummyModel([SimpleNamespace(pk=1)])))
    monkeypatch.setattr(tasks, "BulkMixin", StubBulkMixin)
    monkeypatch.setattr(tasks, "resolve_bulk_update_persistence_backend", lambda path, config=None: StubBackend())
    kwargs = {"task_key": "worker-location", "manager_class": path, "manager_config": application_config}
    if with_snapshot:
        kwargs["_coordinator_config"] = config.to_snapshot()
    assert worker(*args, **kwargs).status == "success", "Both CRUD workers must report an explicit successful business outcome"
    assert len(resolved) == 1, "Each worker must resolve its manager exactly once"
    selected_path, selected_config, manager, binding = resolved[0]
    assert selected_path == path and selected_config is application_config, "Both worker modes must retain the legacy resolver argument shape"
    assert manager.application_config is application_config, "Reconstruction must retain supported Python application config"
    if with_snapshot:
        assert manager.get_coordination_config().to_snapshot() == config.to_snapshot(), "Worker progress must use the supplied coordination location"
        assert binding is not None, "Snapshot-bearing resolution must run under a real construction scope"
    else:
        assert binding is None, "Snapshot-free calls must keep their established resolver route"
        assert manager.get_coordination_config().key_namespace == "powercrud", "Snapshot-free calls must use public defaults"
    assert manager.get_progress("worker-location").startswith("completed"), "Actual progress must be written in the reconstructed location"
    assert current_binding() is None, "CRUD worker reconstruction must reset its binding"


@pytest.fixture(autouse=True)
def no_transaction_atomic(monkeypatch):
    """
    OperationMixin wraps work in transaction.atomic(); this fixture makes it a no-op
    so the tests can run without touching the real database transaction machinery.
    """

    monkeypatch.setattr(
        "powercrud.mixins.bulk_mixin.operation_mixin.transaction.atomic",
        lambda: contextlib.nullcontext(),
    )


def test_bulk_delete_task_happy_path(monkeypatch):
    dummy_manager = DummyAsyncManager()

    monkeypatch.setattr(
        tasks.AsyncManager,
        "resolve_manager",
        classmethod(lambda cls, manager_class_path=None, config=None: dummy_manager),
    )

    items = [SimpleNamespace(pk=1, delete=lambda: None)]
    dummy_model = DummyModel(items)
    monkeypatch.setattr(
        tasks, "apps", SimpleNamespace(get_model=lambda path: dummy_model)
    )

    class DummyBulkMixin:
        def _perform_bulk_delete(self, queryset, progress_callback=None):
            for idx, _ in enumerate(queryset, start=1):
                progress_callback(idx, len(queryset))
            return {"success": True, "success_records": len(queryset), "errors": []}

    monkeypatch.setattr(tasks, "BulkMixin", DummyBulkMixin)

    result = tasks.bulk_delete_task(
        model_path="sample.Book",
        selected_ids=[1],
        user_id=99,
        task_key="task-123",
    )

    assert result.status == "success"
    assert ("task-123", "starting delete") in dummy_manager.progress_updates
    assert ("task-123", "deleting: 1/1") in dummy_manager.progress_updates
    assert (
        "task-123",
        "completed delete: 1 processed",
    ) in dummy_manager.progress_updates


def test_bulk_delete_task_handles_errors(monkeypatch):
    dummy_manager = DummyAsyncManager()

    monkeypatch.setattr(
        tasks.AsyncManager,
        "resolve_manager",
        classmethod(lambda cls, manager_class_path=None, config=None: dummy_manager),
    )

    def failing_delete():
        raise RuntimeError("boom")

    items = [SimpleNamespace(pk=1, delete=failing_delete)]
    dummy_model = DummyModel(items)
    monkeypatch.setattr(
        tasks, "apps", SimpleNamespace(get_model=lambda path: dummy_model)
    )

    class FailingBulkMixin:
        def _perform_bulk_delete(self, queryset, progress_callback=None):
            raise RuntimeError("delete failed")

    monkeypatch.setattr(tasks, "BulkMixin", FailingBulkMixin)

    result = tasks.bulk_delete_task(
        model_path="sample.Book",
        selected_ids=[1],
        user_id=99,
        task_name="human-friendly",
    )
    assert isinstance(result, BusinessOutcome) and result.status == "failed"
    # Failure path still reports the error to the manager
    assert any(
        "failed delete" in message for _, message in dummy_manager.progress_updates
    )


def test_bulk_update_task_success(monkeypatch):
    """Report the first row, pace intermediates and always publish completion."""
    dummy_manager = DummyAsyncManager()
    monkeypatch.setattr(
        tasks.AsyncManager,
        "resolve_manager",
        classmethod(lambda cls, manager_class_path=None, config=None: dummy_manager),
    )

    items = [SimpleNamespace(pk=pk) for pk in range(1, 5)]
    times = iter((10.0, 10.5, 11.0, 11.1))
    monkeypatch.setattr(tasks, "monotonic", lambda: next(times))
    dummy_model = DummyModel(items)
    monkeypatch.setattr(
        tasks, "apps", SimpleNamespace(get_model=lambda path: dummy_model)
    )

    class DummyBackend:
        def persist_bulk_update(
            self,
            *,
            queryset,
            bulk_fields,
            fields_to_update,
            field_data,
            context,
            progress_callback=None,
        ):
            del bulk_fields, fields_to_update, field_data, context
            for idx, _ in enumerate(queryset, start=1):
                if progress_callback:
                    progress_callback(idx, len(queryset))
            return {"success": True, "success_records": len(queryset), "errors": []}

    monkeypatch.setattr(
        tasks,
        "resolve_bulk_update_persistence_backend",
        lambda backend_path, config=None: DummyBackend(),
    )

    result = tasks.bulk_update_task(
        "sample.Book",
        selected_ids=[1, 2, 3, 4],
        user_id=10,
        bulk_fields=["title"],
        fields_to_update=["title"],
        field_data=[{"field": "title", "value": "New", "info": {}}],
        task_key="task-789",
    )

    assert isinstance(result, BusinessOutcome) and result.status == "success", (
        "bulk_update_task should report success when the resolved bulk persistence backend returns a successful result."
    )
    assert dummy_manager.progress_updates == [
        ("task-789", "starting update"),
        ("task-789", "updating: 1/4"),
        ("task-789", "updating: 3/4"),
        ("task-789", "completed update: 4 processed"),
    ], "Completion must publish even immediately after a paced row report"


def test_bulk_update_task_uses_configured_persistence_backend(monkeypatch):
    dummy_manager = DummyAsyncManager()
    monkeypatch.setattr(
        tasks.AsyncManager,
        "resolve_manager",
        classmethod(lambda cls, manager_class_path=None, config=None: dummy_manager),
    )

    items = [SimpleNamespace(pk=1)]
    dummy_model = DummyModel(items)
    monkeypatch.setattr(
        tasks, "apps", SimpleNamespace(get_model=lambda path: dummy_model)
    )
    RecordingAsyncBulkBackend.calls.clear()

    result = tasks.bulk_update_task(
        "sample.Book",
        selected_ids=[1],
        user_id=10,
        bulk_fields=["title"],
        fields_to_update=["title"],
        field_data=[{"field": "title", "value": "New", "info": {}}],
        task_key="task-999",
        manager_class="sample.async_manager.SampleAsyncManager",
        bulk_update_persistence_backend_path=(
            "tests.test_powercrud_tasks_and_utils.RecordingAsyncBulkBackend"
        ),
        bulk_update_persistence_backend_config={"workflow": "revalidate"},
    )

    assert isinstance(result, BusinessOutcome) and result.status == "success", (
        "Async bulk update tasks should succeed when a configured persistence backend returns a successful result."
    )
    assert len(RecordingAsyncBulkBackend.calls) == 1, (
        "bulk_update_task should delegate to the configured bulk update persistence backend exactly once."
    )
    call = RecordingAsyncBulkBackend.calls[0]
    assert call["config"] == {"workflow": "revalidate"}, (
        "Configured async bulk persistence backends should receive the declared backend config."
    )
    assert call["bulk_fields"] == ["title"], (
        "Configured async bulk persistence backends should receive the bulk_fields allow-list."
    )
    assert call["fields_to_update"] == ["title"], (
        "Configured async bulk persistence backends should receive the selected fields_to_update list unchanged."
    )
    assert call["context"].mode == "async", (
        "Async bulk persistence backends should receive execution context marking the operation as async."
    )
    assert call["context"].task_name == "task-999", (
        "Async bulk persistence backends should receive the worker task identifier in the execution context."
    )
    assert call["context"].manager_class_path == "sample.async_manager.SampleAsyncManager", (
        "Async bulk persistence backends should receive the resolved manager class path in the execution context."
    )
    assert ("task-999", "updating: 1/1") in dummy_manager.progress_updates, (
        "Configured async bulk persistence backends should still report progress through the existing AsyncManager path."
    )


def test_bulk_update_task_reports_failure(monkeypatch):
    dummy_manager = DummyAsyncManager()
    monkeypatch.setattr(
        tasks.AsyncManager,
        "resolve_manager",
        classmethod(lambda cls, manager_class_path=None, config=None: dummy_manager),
    )

    dummy_model = DummyModel([SimpleNamespace(pk=1)])
    monkeypatch.setattr(
        tasks, "apps", SimpleNamespace(get_model=lambda path: dummy_model)
    )

    class FailingBulkMixin:
        def _perform_bulk_update(
            self,
            queryset,
            bulk_fields,
            fields_to_update,
            field_data,
            progress_callback=None,
        ):
            raise ValidationError("invalid data")

    monkeypatch.setattr(tasks, "BulkMixin", FailingBulkMixin)

    assert (
        tasks.bulk_update_task(
            "sample.Book",
            selected_ids=[1],
            user_id=1,
            bulk_fields=["title"],
            fields_to_update=["title"],
            field_data=[],
            task_name="named-task",
        )
        .status == "failed"
    )

    assert any(
        "failed update" in message for _, message in dummy_manager.progress_updates
    )


@override_settings(POWERCRUD_SETTINGS={"ASYNC_ENABLED": False})
def test_cleanup_async_artifacts_runs_when_launches_are_disabled(monkeypatch, caplog):
    called = []

    class DummyManager:
        def cleanup_completed_tasks(self):
            called.append(True)
            return {"active_tasks": 0, "cleaned": {}, "skipped": {}}

    monkeypatch.setattr("powercrud.async_manager.AsyncManager", lambda: DummyManager())
    schedules.cleanup_async_artifacts()
    assert called == [True], "Scheduled cleanup must run when new launches are disabled"
    assert "Skipping scheduled cleanup" not in caplog.text


@override_settings(POWERCRUD_SETTINGS={"ASYNC_ENABLED": True})
def test_cleanup_async_artifacts_runs_manager(monkeypatch, caplog):
    dummy = DummyManagerConfig(config={"foo": "bar"})

    class DummyAsyncModule:
        def __call__(self):
            return DummyManagerConfig(config={"foo": "bar"})

    monkeypatch.setattr(
        "powercrud.async_manager.AsyncManager",
        lambda: dummy,
    )

    caplog.set_level("INFO")
    schedules.cleanup_async_artifacts()
    assert ("Scheduled cleanup removed 1 task(s)") in caplog.text


def test_cleanup_async_artifacts_logs_uncertain_and_failed_tasks(monkeypatch, caplog):
    class DummyManager:
        def cleanup_completed_tasks(self):
            return {
                "active_tasks": 2,
                "cleaned": {},
                "uncertain": {"task-a": "result missing"},
                "failed": {"task-b": "cache unavailable"},
            }

    monkeypatch.setattr("powercrud.async_manager.AsyncManager", lambda: DummyManager())
    caplog.set_level("WARNING")

    schedules.cleanup_async_artifacts()

    assert "task task-a unresolved: result missing" in caplog.text, "Scheduled cleanup should log uncertain work"
    assert "task-b: cache unavailable" in caplog.text, "Scheduled cleanup should log failed cleanup"


def test_pcrud_help_command_success(monkeypatch, capsys):
    from powercrud.management.commands import pcrud_help

    opened = {}

    monkeypatch.setattr(
        pcrud_help.webbrowser, "open", lambda url: opened.setdefault("url", url)
    )

    command = pcrud_help.Command()
    command.handle()

    assert opened["url"] == "https://doctor-cornelius.github.io/django-powercrud/"
    out = capsys.readouterr().out
    assert "Opening powercrud documentation" in out


def test_pcrud_help_command_failure(monkeypatch, capsys):
    from powercrud.management.commands import pcrud_help

    def boom(url):
        raise RuntimeError("browser missing")

    monkeypatch.setattr(pcrud_help.webbrowser, "open", boom)

    command = pcrud_help.Command()
    command.handle()

    out = capsys.readouterr().out
    assert "Failed to open browser" in out
    assert "Please manually visit" in out


def test_urlpatterns_include_async_progress():
    pattern = urls.urlpatterns[0]
    assert pattern.name == "async_progress"
    assert "AsyncManager.as_view" in pattern.callback.__qualname__
    assert getattr(pattern.pattern, "_route", "") == "powercrud/async/progress/"
