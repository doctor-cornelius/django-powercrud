"""Regress repeated descendant locks through the real q2 execution path."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from multiprocessing import Value, get_context
import os
from queue import Queue
from threading import Event, current_thread
from time import monotonic
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest
from django.db import connection


@pytest.mark.django_db(transaction=True, databases=["default", "g2_read"])
@pytest.mark.parametrize("boundary", [
    "commit", "rollback", "savepoint", "uncertain", "rejected", "prepare_refusal",
    "prepare_commit_error", "replica", "foreign", "root_mismatch", "dependent_mismatch",
])
def test_database_bulk_post_defers_real_delivery(settings, monkeypatch, client, boundary, record_property):
    """Bind the routed bulk POST and poll to the committed pending submission."""
    from django.db import connections, router, transaction
    from django.db.backends.postgresql.psycopg_any import IsolationLevel
    from django.contrib.auth import get_user_model
    from django.middleware.csrf import get_token
    from django.test import Client, RequestFactory
    from django.urls import reverse
    from django_q.brokers import get_broker
    from django_q.signing import SignedPackage
    from django_q.signals import post_execute_in_worker, pre_execute
    from powercrud.async_manager import AsyncManager
    from sample.models import Author, Genre
    from sample.views import AuthorCRUDView
    from task_coordinator.config import CoordinatorConfig
    from task_coordinator.exceptions import SubmissionRejected
    from task_coordinator.models import CoordinationLock, Execution, PendingAccess, Resource

    if connection.vendor != "postgresql":
        pytest.skip("Database coordination requires PostgreSQL")
    record_property("postgresql_version", connection.pg_version)
    record_property("database_driver", f"{connection.Database.__name__} {connection.Database.__version__}")
    settings.TASK_COORDINATOR_DATABASE_ALIAS = "default"
    monkeypatch.setitem(connection.settings_dict, "OPTIONS", {"isolation_level": IsolationLevel.READ_COMMITTED})
    CoordinationLock.objects.get_or_create(pk=1)
    config = CoordinatorConfig(enabled=True, key_namespace="deferred-post", database_alias="default")
    manager = AsyncManager(coordination_config=config)
    monkeypatch.setattr(AuthorCRUDView, "get_async_manager", lambda self: manager)
    from powercrud import async_progress
    from powercrud import urls

    pattern = next(pattern for pattern in urls.urlpatterns if pattern.name == "async_progress")
    monkeypatch.setattr(pattern, "callback", async_progress.progress_view(manager_factory=lambda: manager))
    client.post(reverse("sample:demo-login", args=["manager"]))
    authors = [Author.objects.create(name=f"Deferred author {index}") for index in range(2)]
    genre = Genre.objects.create(name="Deferred genre")
    if boundary in {"replica", "foreign"}:
        original_read = router.db_for_read
        monkeypatch.setattr(router, "db_for_read", lambda model, **hints: (
            "g2_read" if model is Author else original_read(model, **hints)
        ))
    if boundary == "replica":
        get_bulk_field_info = AuthorCRUDView._get_bulk_field_info
        routed_reads = []

        def read_fields(self, *args, **kwargs):
            """Exercise a real routed application read during request handling."""
            queryset = Author.objects.filter(pk=authors[0].pk)
            assert queryset.db == "g2_read" and queryset.exists(), "Application data must be readable through the read alias"
            routed_reads.append(queryset.db)
            return get_bulk_field_info(self, *args, **kwargs)

        monkeypatch.setattr(AuthorCRUDView, "_get_bulk_field_info", read_fields)
    if boundary == "root_mismatch":
        original_write = router.db_for_write
        monkeypatch.setattr(router, "db_for_write", lambda model, **hints: (
            "g2_read" if model is Author else original_write(model, **hints)
        ))
    broker = get_broker()
    queue = broker.get_connection().filter(key=broker.list_key)
    initial_count = queue.count()
    if boundary == "commit":
        from powercrud.async_progress import requester, submission_access_key

        on_commit = transaction.on_commit
        outsider = get_user_model().objects.create_user(username="pending-outsider")
        pending_polls = []

        def register(callback, using=None, robust=False):
            """Observe the committed pending row from a second connection before promotion."""
            def run():
                """Poll the real endpoint before allowing the real callback to submit."""
                def poll():
                    """Read pending access with two identities on an independent connection."""
                    try:
                        owner_client = Client()
                        owner_client.cookies = client.cookies.copy()
                        outsider_client = Client()
                        outsider_client.force_login(outsider)
                        key = PendingAccess.objects.get(namespace=config.key_namespace).task_key
                        manager.cache.set(submission_access_key(manager, key), requester(outsider), 60)
                        url = reverse("powercrud:async_progress")
                        pending_polls.append((owner_client.get(url, {"task_name": key}), outsider_client.get(url, {"task_name": key})))
                    finally:
                        connections.close_all()

                with ThreadPoolExecutor(max_workers=1) as pool:
                    pool.submit(poll).result(timeout=10)
                observe = manager.get_task_observation

                def promote_during_observation(*args, **kwargs):
                    """Promote after the GET has checked pending access."""
                    monkeypatch.setattr(manager, "get_task_observation", observe)
                    callback()
                    return observe(*args, **kwargs)

                pending = PendingAccess.objects.get(namespace=config.key_namespace)
                monkeypatch.setattr(manager, "get_task_observation", promote_during_observation)
                promoted = client.get(reverse("powercrud:async_progress"), {"task_name": pending.task_key})
                assert promoted.status_code == 200 and "stop_target" in promoted.json(), "A GET crossing promotion must reauthorize the execution"

            on_commit(run, using=using, robust=robust)

        monkeypatch.setattr(transaction, "on_commit", register)

    if boundary in {"uncertain", "rejected"}:
        enqueue = type(broker).enqueue

        def fail_enqueue(self, payload):
            """Inject a known refusal or lose the response after insertion."""
            if boundary == "rejected":
                raise SubmissionRejected("deferred", "Broker refused before insertion.")
            enqueue(self, payload)
            raise OSError("Broker response lost after insertion.")

        monkeypatch.setattr(type(broker), "enqueue", fail_enqueue)
    if boundary in {"prepare_refusal", "prepare_commit_error"}:
        from task_coordinator import database_execution

        prepare = database_execution.prepare_execution

        def fail_prepare(*args, **kwargs):
            """Fail before preparation or after commit but before the adapter sees it."""
            if boundary == "prepare_commit_error":
                prepare(*args, **kwargs)
            raise OSError("Preparation did not return normally.")

        monkeypatch.setattr(database_execution, "prepare_execution", fail_prepare)

    with transaction.atomic(using="g2_read" if boundary == "foreign" else "default"):
        with transaction.atomic():
            response = client.post(
                reverse("sample:author-bulk-edit"),
                {"bulk_submit": "1", "selected_ids[]": [author.pk for author in authors],
                 "fields_to_update": ["genres"], "genres_action": "add", "genres": [genre.pk]},
                HTTP_HX_REQUEST="true",
            )
            pending = PendingAccess.objects.filter(namespace=config.key_namespace).first()
            if boundary in {"foreign", "root_mismatch"}:
                assert pending is None, "An incompatible transaction or root route must refuse deferral"
                assert not Execution.objects.filter(namespace=config.key_namespace).exists(), "Refusal must precede reservation"
                assert queue.count() == initial_count, "Refusal must precede enqueue"
                return
            assert pending is not None, f"The actual POST must persist pending access: {response.content!r}"
            assert queue.count() == initial_count, "A deferred request must not enqueue before commit"
            key = pending.task_key
            poll = client.get(reverse("powercrud:async_progress"), {"task_name": key})
            assert poll.status_code == 200 and "stop_target" not in poll.json(), "Pending access must exclude Stop"
            if boundary == "savepoint":
                transaction.set_rollback(True)
        if boundary == "rollback":
            transaction.set_rollback(True)
    execution = Execution.objects.filter(namespace=config.key_namespace, task_key=key).first()
    if boundary == "prepare_refusal":
        pending.refresh_from_db()
        assert pending.submission_issue == "rejected", "A pre-preparation refusal must stay on the pending row"
        assert execution is None and queue.count() == initial_count, "A refusal before preparation must never reach the broker"
        poll = client.get(reverse("powercrud:async_progress"), {"task_name": key})
        assert poll.status_code == 286 and poll.json()["reason"] == "submission_rejected", "The owner must see the durable refusal"
        return
    assert not PendingAccess.objects.filter(pk=pending.pk).exists(), "Commit or rollback must remove this pending row"
    if boundary in {"commit", "uncertain", "replica", "dependent_mismatch"}:
        assert execution is not None, "Commit must promote the submission"
        deliveries = [SignedPackage.loads(payload) for payload in queue.values_list("payload", flat=True)]
        assert sum(delivery["id"] == execution.pk for delivery in deliveries) == 1, "Commit must enqueue exactly once"
        delivery = next(delivery for delivery in deliveries if delivery["id"] == execution.pk)
        assert delivery["_coordinator_identity"]["execution"]["locator"]["subject"] == {
            "model": "sample.author", "operation": "update",
        }, "The signed subject must describe the managed worker and model"
        assert Resource.objects.filter(execution_id=execution.pk, generation=execution.evidence["resource_generation"]).count() == 2, "Both authors must be reserved"
        if boundary == "uncertain":
            poll = client.get(reverse("powercrud:async_progress"), {"task_name": key})
            assert poll.status_code == 200 and poll.json()["reason"] == "submission_uncertain", "Lost acknowledgement must stay pollable"
            worker = delivery["func"]
            pre_execute.send(sender=None, task=delivery, func=worker)
            result = worker(*delivery["args"], **delivery["kwargs"])
            delivery.update(result=result, success=True)
            post_execute_in_worker.send(sender=None, task=delivery, func=worker)
            execution.refresh_from_db()
            assert execution.claim_count == 1, "The actual uncertain delivery must admit its first attempt"
        if boundary == "dependent_mismatch":
            from task_coordinator.models import AttemptGate

            original_write = router.db_for_write
            through = Author.genres.through

            def route_through(model, **hints):
                """Route the second author's through write to an incompatible alias."""
                if model is through and getattr(hints.get("instance"), "pk", None) == authors[1].pk:
                    return "g2_read"
                return original_write(model, **hints)

            monkeypatch.setattr(router, "db_for_write", route_through)
            worker = delivery["func"]
            pre_execute.send(sender=None, task=delivery, func=worker)
            result = worker(*delivery["args"], **delivery["kwargs"])
            delivery.update(result=result, success=True)
            post_execute_in_worker.send(sender=None, task=delivery, func=worker)
            execution.refresh_from_db()
            assert result.status == "failed", "An incompatible through route must fail the bulk write"
            assert not through.objects.filter(author_id__in=[author.pk for author in authors]).exists(), "No earlier through changes may survive"
            assert AttemptGate.objects.get(pk=execution.current_attempt).committed_at is None, "The failed write must leave no commit marker"
        if boundary == "replica":
            assert routed_reads and set(routed_reads) == {"g2_read"}, "Request handling must complete an actual read on the read alias"
        if boundary == "commit":
            [(owner_poll, outsider_poll)] = pending_polls
            assert owner_poll.status_code == 200 and "stop_target" not in owner_poll.json(), "An independent owner must see pending access"
            assert outsider_poll.status_code == 404, "An independent outsider must receive no pending status"
            url = reverse("powercrud:async_progress")
            poll = client.get(url, {"task_name": key})
            assert poll.json()["stop_target"] == {"execution": execution.pk, "attempt": None}, "The owner must see the queued target"
            outsider_client = Client()
            outsider_client.force_login(outsider)
            assert outsider_client.get(url, {"task_name": key}).status_code == 404, "Cached access must not survive promotion as authority"
            delegate = Client(enforce_csrf_checks=True)
            delegate.force_login(get_user_model().objects.create_user(username="deferred-delegate"))
            assert delegate.get(url, {"task_name": key}).status_code == 404, "An ungranted user must receive no progress"
            payload = {"task_name": key, "action": "request_stop", "execution": execution.pk, "attempt": ""}
            monkeypatch.setattr(manager, "grant_async_task_access", lambda request, identity, action: action == "view_progress")
            assert delegate.get(url, {"task_name": key}).status_code == 200, "A progress delegate must be able to poll"
            assert delegate.post(url, payload).status_code == 403, "Stop must enforce CSRF"
            csrf_request = RequestFactory().get(url)
            payload["csrfmiddlewaretoken"] = get_token(csrf_request)
            delegate.cookies["csrftoken"] = csrf_request.META["CSRF_COOKIE"]
            assert delegate.post(url, payload).status_code == 404, "Progress delegation must confer no Stop grant"
            monkeypatch.setattr(manager, "grant_async_task_access", lambda request, identity, action: action == "request_stop")
            for target in ({"execution": "stale"}, {"attempt": "stale"}):
                assert delegate.post(url, {**payload, **target}).json()["stop_disposition"] == "stale", "A stale target must never cancel the execution"
            response = delegate.post(url, payload)
            assert response.json() == {"stop_disposition": "accepted", "lifecycle_status": "cancelled"}, "Stop-only delegation must expose only disposition and status"
    elif boundary in {"rejected", "prepare_commit_error"}:
        assert execution is not None and execution.claim_count == 0, "Refusal must retain the prepared zero-claim execution"
        assert queue.count() == initial_count, "Definite refusal must leave no delivery"
        assert not Resource.objects.filter(execution_id=execution.pk).exists(), "Refusal must release the exact reservation"
        poll = client.get(reverse("powercrud:async_progress"), {"task_name": key})
        assert poll.status_code == 286 and poll.json()["reason"] == "submission_rejected", "Definite refusal must be terminal"
    else:
        assert execution is None and queue.count() == initial_count, "Rollback must discard admission and delivery"


@pytest.mark.django_db(transaction=True, databases=["default", "g2_read"])
def test_database_coordinator_bypasses_read_router(settings, monkeypatch):
    """Fail when any coordinator read falls through to the application read router."""
    from datetime import timedelta
    from django.db import connections, router
    from django.db.backends.postgresql.psycopg_any import IsolationLevel
    from django.test.utils import CaptureQueriesContext
    from django.utils import timezone
    from powercrud.async_manager import AsyncManager
    from sample.models import Genre
    from task_coordinator import models
    from task_coordinator.database_execution import (
        StopRequested, claim_execution, guarded_attempt, prepare_execution, record_attempt_end,
        recover_expired_attempt, release_fenced_execution, request_stop, validate_database_alias,
    )
    from task_coordinator.types import ExecutionRef, TaskIdentity

    if connection.vendor != "postgresql":
        pytest.skip("Database coordination requires PostgreSQL")
    settings.TASK_COORDINATOR_DATABASE_ALIAS = "default"
    monkeypatch.setitem(connection.settings_dict, "OPTIONS", {"isolation_level": IsolationLevel.READ_COMMITTED})
    models.CoordinationLock.objects.using("default").get_or_create(pk=1)
    manager = AsyncManager()
    config = manager.get_coordination_config()
    mirror = connections["g2_read"]
    monkeypatch.setattr(router, "db_for_read", lambda model, **hints: "g2_read")
    deadline = timezone.now() + timedelta(minutes=2)
    tables = {model._meta.db_table.lower() for model in (
        models.Execution, models.Resource, models.Attempt, models.AttemptGate,
        models.PendingAccess, models.CoordinationLock,
    )}
    with CaptureQueriesContext(mirror) as queries:
        list(Genre.objects.values_list("pk", flat=True))
        validate_database_alias("default")
        for stopped in (True, False):
            key = f"read-route-{stopped}"
            identity = TaskIdentity(key, manager.get_manager_spec(), config.to_snapshot(), ExecutionRef(id=key))
            prepare_execution(
                "default", namespace=config.key_namespace, identity=identity, keys={key},
                queue_deadline=deadline, envelope_deadline=deadline,
            )
            assert manager.get_task_identity(key) == identity, "The normal identity reader must see the prepared execution"
            attempt = claim_execution("default", key, ttl=60, max_attempts=1)
            assert attempt is not None, "Claim must succeed on the coordinator writer"
            if stopped:
                assert request_stop("default", key, attempt.pk) == "accepted", "Stop must update the current attempt"
                with pytest.raises(StopRequested), guarded_attempt("default", key, attempt.pk):
                    pytest.fail("The guarded checkpoint must observe Stop")
            else:
                with guarded_attempt("default", key, attempt.pk):
                    pass
            assert record_attempt_end("default", key, attempt.pk, stop_rollback=stopped), "Attempt end must be retained"
            expected = "rolled_back" if stopped else "committed"
            assert recover_expired_attempt("default", key, attempt.pk) == expected, "Recovery must see writer evidence"
            assert release_fenced_execution("default", key, attempt.pk), "The exact reservation must be released"
    sql = [query["sql"].lower() for query in queries]
    assert any(Genre._meta.db_table in statement for statement in sql), "The read router must send actual application reads to the mirror"
    unexpected = [statement for statement in sql if any(table in statement for table in tables)]
    assert not unexpected, f"Coordinator tables must never be accessed on the read connection: {unexpected}"


@pytest.mark.django_db(transaction=True, databases=["default", "g2_read"])
@pytest.mark.parametrize("reporting_failure", [False, True])
@pytest.mark.parametrize("alias", ["default", "g2_read"])
@pytest.mark.parametrize("legacy_app_installed", [False, True])
def test_database_coordinator_runs_builtin_bulk_update(settings, monkeypatch, client, reporting_failure, alias,
                                                       legacy_app_installed):
    """Run the actual PowerCRUD bulk callable beneath the q2 attempt gate."""
    from django.db.backends.postgresql.psycopg_any import IsolationLevel
    from django.db import connections, router
    from django.test.utils import CaptureQueriesContext
    from django.urls import reverse
    from django_q.brokers import get_broker
    from django_q.signals import post_execute_in_worker, pre_execute
    from django_q.signing import SignedPackage
    from powercrud.async_manager import AsyncManager
    from powercrud.tasks import bulk_update_task
    from sample.models import Genre
    from sample.views import GenreCRUDView
    from task_coordinator.config import CoordinatorConfig
    from task_coordinator.models import AttemptGate, CoordinationLock, Execution
    from task_coordinator.write_protection import APP_NAME
    from django.apps import apps

    if connection.vendor != "postgresql":
        pytest.skip("Database coordination requires PostgreSQL")
    if legacy_app_installed:
        is_installed = apps.is_installed
        monkeypatch.setattr(apps, "is_installed", lambda name: name == APP_NAME or is_installed(name))
    settings.TASK_COORDINATOR_DATABASE_ALIAS = alias
    writer = connections[alias]
    options = {**writer.settings_dict.get("OPTIONS", {}), "isolation_level": IsolationLevel.READ_COMMITTED}
    monkeypatch.setitem(writer.settings_dict, "OPTIONS", options)
    if alias != "default":
        original_write = router.db_for_write
        monkeypatch.setattr(router, "db_for_write", lambda model, **hints: (
            alias if model is Genre else original_write(model, **hints)
        ))
    CoordinationLock.objects.get_or_create(pk=1)
    genre = Genre.objects.create(name="Before database bulk update")
    manager = AsyncManager(coordination_config=CoordinatorConfig(
        enabled=True, key_namespace="database-powercrud-test", database_alias=alias,
    ))
    if reporting_failure:
        update_progress = AsyncManager.update_progress

        def fail_final_report(self, task_name, progress, *args, **kwargs):
            """Inject a failure after the built-in mutation returns."""
            if progress.startswith("completed update:"):
                assert not writer.in_atomic_block, "Final reporting must run outside the guarded write"
                raise RuntimeError("Final progress unavailable")
            return update_progress(self, task_name, progress, *args, **kwargs)

        monkeypatch.setattr(AsyncManager, "update_progress", fail_final_report)
    key = manager.launch_async_task(
        bulk_update_task, "sample.Genre", [genre.pk], None, ["name"], ["name"],
        [{"field": "name", "value": "After database bulk update", "info": {}}],
        conflict_ids={"sample.Genre": {genre.pk}},
        sync=False, ack_failure=True,
    )
    execution = Execution.objects.get(task_key=key)
    queued = manager.get_task_observation(key)
    assert queued["stop_target"] == {"execution": execution.pk, "attempt": None}, "Queued Stop must target the durable execution"
    monkeypatch.setattr(GenreCRUDView, "get_async_manager", lambda self: manager)
    for operation, expected in (("update", 200), ("inline-row", 423), ("delete", 200)):
        response = client.post(
            reverse(f"sample:genre-{operation}", args=[genre.pk]), {"name": "Competing edit"},
            HTTP_HX_REQUEST="true", HTTP_HX_TARGET="content",
        )
        assert response.status_code == expected, f"The {operation} POST must report the shared resource conflict"
        if operation == "inline-row":
            assert "inline-row-locked" in response["HX-Trigger"], "An overlapping inline edit must report a row lock"
        else:
            assert b"bulk operation" in response.content, f"The {operation} POST must explain the conflict"
    genre.refresh_from_db()
    assert genre.name == "Before database bulk update", "The competing requests must leave the reserved row untouched"
    broker = get_broker()
    delivery = next(
        value for payload in broker.get_connection().filter(key=broker.list_key).values_list("payload", flat=True)
        if (value := SignedPackage.loads(payload)).get("id") == execution.pk
    )
    worker = delivery["func"]
    pre_execute.send(sender=None, task=delivery, func=worker)
    with CaptureQueriesContext(writer) as executed:
        result = worker(*delivery["args"], **delivery["kwargs"])
    if alias != "default":
        updates = [entry["sql"].lower() for entry in executed if entry["sql"].lstrip().lower().startswith("update ")]
        assert any(Genre._meta.db_table in sql for sql in updates), "The named writer must execute the business update"
        assert any(AttemptGate._meta.db_table in sql and "committed_at" in sql for sql in updates), "The same named writer must execute the gate update"
    delivery.update(result=result, success=True)
    post_execute_in_worker.send(sender=None, task=delivery, func=worker)
    genre.refresh_from_db()
    execution.refresh_from_db()
    assert genre.name == "After database bulk update", f"The real bulk update must commit, got {result!r}"
    assert AttemptGate.objects.using(alias).get(pk=execution.current_attempt).committed_at, "Bulk commit must leave a marker"
    observed = manager.get_task_observation(key)
    assert observed["status"] == "success" and observed["terminal"], "Polling must report the durable commit"
    if reporting_failure:
        assert "Final progress unavailable" in result.value["reporting_error"], "Retain the failure as a reporting diagnostic"
    identity = manager.get_task_identity(key)
    assert manager.request_task_stop(identity, execution.pk, None) == "stale", "Queued Stop must never target a claimed execution"
    response = client.post(
        reverse("sample:genre-inline-row", args=[genre.pk]), {"name": "Edit after release"},
        HTTP_HX_REQUEST="true", HTTP_HX_TARGET="content",
    )
    genre.refresh_from_db()
    assert response.status_code == 204 and genre.name == "Edit after release", "Inline edit must write after release"


def _exercise_sync_bulk_views(model, alias, results):
    """Exercise normal synchronous update and delete responses on the routed alias."""
    from django.db import connections
    from django.test import RequestFactory
    from tests.test_bulk_view_mixin import DummyResponse, HarnessView

    class RoutedView(HarnessView):
        """Use the test model and built-in persistence."""

        bulk_fields = ["name"]

    RoutedView.model = model
    outcomes = []
    for delete, fail in ((False, True), (True, True), (False, False), (True, False)):
        model.objects.using(alias).all().delete()
        rows = model.objects.using(alias).bulk_create([model(name="First"), model(name="Second")])
        data = {"bulk_submit": "1", "selected_ids[]": [row.pk for row in rows]}
        data.update({"delete_selected": "1"} if delete else {"fields_to_update": ["name"], "name": "Changed"})
        request = RequestFactory().post("/", data)
        request.session = {}
        request.htmx = SimpleNamespace(target=None)
        request._dont_enforce_csrf_checks = True
        view = RoutedView(request)
        method = "delete" if delete else "save"
        original = getattr(model, method)
        observed = []
        before_failure = []

        def write(instance, *args, **kwargs):
            """Observe one successful statement before failing the next."""
            if fail and observed:
                before_failure.extend(model.objects.using(alias).values_list("name", flat=True))
                raise ValueError("Injected failure after the first routed write")
            result = original(instance, *args, **kwargs)
            observed.append(kwargs.get("using"))
            return result

        def render(request, template_name, context):
            """Expose the normal view error context without template fixtures."""
            return DummyResponse(template_name, context)

        def forbid_default_write(execute, sql, params, many, context):
            """Detect a write on the default connection."""
            assert not sql.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")), sql
            return execute(sql, params, many, context)

        with (
            connections["default"].execute_wrapper(forbid_default_write),
            patch.object(model, method, write),
            patch("powercrud.mixins.bulk_mixin.view_mixin.render", render),
        ):
            response = view.bulk_edit(request)
        connections[alias].close()
        names = list(model.objects.using(alias).order_by("pk").values_list("name", flat=True))
        if fail and delete:
            assert len(before_failure) == 1, "One deletion must be visible before the second fails"
        elif fail:
            assert before_failure.count("Changed") == 1, "One update must be visible before the second fails"
        outcomes.append((observed, "formError" in response.get("HX-Trigger", ""), names))
    results.put(outcomes)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("blocked", [False, True])
def test_two_books_share_a_genre_in_one_q2_job(blocked, settings, monkeypatch):
    """A shared genre is reentrant for its owner and remains exclusive to other jobs."""
    from django_q.brokers.orm import ORM
    from django_q.monitor import monitor
    from django_q.signing import SignedPackage
    from django_q.worker import worker
    from django.db.backends.postgresql.psycopg_any import IsolationLevel

    from powercrud.async_manager import AsyncManager
    from sample.models import Author, Book, Genre
    from task_coordinator.database_resources import resource_key
    from task_coordinator.models import CoordinationLock, Resource

    if connection.vendor != "postgresql":
        pytest.skip("Database-backed q2 relationship coverage uses PostgreSQL")
    settings.TASK_COORDINATOR_DATABASE_ALIAS = "default"
    monkeypatch.setitem(connection.settings_dict, "OPTIONS", {"isolation_level": IsolationLevel.READ_COMMITTED})
    CoordinationLock.objects.get_or_create(pk=1)
    manager = AsyncManager()
    broker = ORM()
    broker.list_key = uuid4().hex
    author = Author.objects.create(name="Shared genre author")
    genre = Genre.objects.create(name="Shared genre")
    original = Genre.objects.create(name="Original genre")
    books = [
        Book.objects.create(
            title=f"Book {index}", isbn=str(uuid4().int)[:13], author=author,
            pages=100, published_date=date(2020, 1, 1),
        )
        for index in range(2)
    ]
    for book in books:
        book.genres.add(original)
    blocker = uuid4().hex
    if blocked:
        Resource.objects.create(
            pk=resource_key(manager.conflict_model_prefix, "sample.genre", genre.pk),
            execution_id=blocker, generation=uuid4(),
        )
    try:
        task_key = manager.launch_async_task(
            "powercrud.tasks.bulk_update_task",
            "sample.Book", [book.pk for book in books], None, ["genres"], ["genres"],
            [{
                "field": "genres", "value": None, "m2m_action": "replace", "m2m_values": [genre.pk],
                "info": {"is_m2m": True, "verbose_name": "genres"},
            }],
            conflict_ids={"sample.book": {book.pk for book in books}}, broker=broker, sync=False,
        )
        receipt, package = broker.dequeue()[0]
        delivery = SignedPackage.loads(package)
        delivery["ack_id"] = receipt
        incoming, outgoing = Queue(), Queue()
        incoming.put(delivery)
        incoming.put("STOP")
        worker(incoming, outgoing, Value("d", 0))
        outgoing.put("STOP")
        monitor(outgoing, broker)
        observed = manager.get_task_observation(task_key)
        assert observed["status"] == ("failed" if blocked else "success"), "Report the persisted batch outcome"
        expected = original.pk if blocked else genre.pk
        assert all(list(book.genres.values_list("pk", flat=True)) == [expected] for book in books), (
            "Both genre changes must commit or both must be rolled back"
        )
        assert bool(manager.check_conflict({"sample.genre": [genre.pk]})) == blocked, (
            "Completion must release its own shared lock and preserve another owner's lock"
        )
    finally:
        broker.purge_queue()


def _exercise_routed_write(path, app_name, results, *, rollback=False, sync_view=False):
    """Exercise the optional app on a separate configured Django database."""
    import django
    from django.conf import settings
    from django.db import connections, transaction
    from django.test import override_settings

    django.setup()
    from task_coordinator.context import get_current_task, task_context
    from powercrud.async_write_protection import bulk_write_transaction, validate_write_protection
    from sample.models import Genre

    class RoutedWrites:
        """Send this application's writes to the isolated test database."""

        def db_for_write(self, model, **hints):
            """Select the non-default alias regardless of the default database."""
            return "protected_writes"

        def db_for_read(self, model, **hints):
            """Route the view's response rendering to the isolated test database."""
            return "protected_writes" if sync_view else None

    connections.databases["protected_writes"] = {
        **connections.databases["default"],
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": path,
        "OPTIONS": {},
    }
    alias = "protected_writes"
    installed = [name for name in settings.INSTALLED_APPS if name != app_name]
    if not rollback:
        installed.append(app_name)
    with override_settings(INSTALLED_APPS=installed, DATABASE_ROUTERS=[RoutedWrites()]):
        if rollback:
            from django.db import models
            from powercrud.mixins.bulk_mixin import BulkMixin
            from task_coordinator.config import CoordinatorConfig

            class RoutedRecord(models.Model):
                """An isolated model for proving the non-default write route."""

                name = models.CharField(max_length=100)

                class Meta:
                    app_label = "f4_routed_test"

            with connections[alias].schema_editor() as editor:
                editor.create_model(RoutedRecord)
            if sync_view:
                _exercise_sync_bulk_views(RoutedRecord, alias, results)
                return
            RoutedRecord.objects.using(alias).bulk_create([RoutedRecord(name="First"), RoutedRecord(name="Second")])
            queryset = RoutedRecord.objects.order_by("pk")
            effects = []
            lease = SimpleNamespace(
                attempt=uuid4().hex, check=lambda **kwargs: None,
                reservations=SimpleNamespace(
                    record_effects=lambda *args, **kwargs: effects.append(args[-1]),
                    stop_requested=lambda *args: False,
                ),
            )

            def fail_after_first(current, total):
                """Fail after confirming the first write took effect within the transaction."""
                if current == 1:
                    raise RuntimeError("Injected failure after the first routed write")

            outcomes = []
            config = CoordinatorConfig()
            harness = BulkMixin()
            for delete, fail in ((False, True), (True, True), (False, False), (True, False)):
                callback = fail_after_first if fail else None
                with task_context("routed-rollback", coordination_config=config):
                    get_current_task().lease = lease
                    if delete:
                        result = harness._perform_bulk_delete(queryset, progress_callback=callback)
                    else:
                        result = harness._perform_bulk_update(
                            queryset, bulk_fields=["name"], fields_to_update=["name"],
                            field_data=[{"field": "name", "value": "Changed", "info": {"type": "CharField"}}],
                            progress_callback=callback,
                        )
                connections[alias].close()
                outcomes.append((result["success_records"], list(queryset.using(alias).values_list("name", flat=True))))
            with task_context("routed-outer-commit", coordination_config=config):
                get_current_task().lease = lease
                with transaction.atomic(using=alias):
                    with bulk_write_transaction(RoutedRecord, (), using=alias):
                        RoutedRecord.objects.using(alias).create(name="Outer commit")
                    assert len(effects) == 4, "Completing the inner write block must not record an outer commit"
            results.put((outcomes, effects))
            return
        from task_coordinator.write_guard.models import WriteGuard

        with connections[alias].schema_editor() as editor:
            editor.create_model(Genre)
            editor.create_model(WriteGuard)
        genre = Genre.objects.using(alias).create(name="Before")
        validate_write_protection(Genre)
        attempt = uuid4().hex
        with task_context("routed"):
            get_current_task().lease = SimpleNamespace(attempt=attempt, check=lambda **kwargs: None)
            with bulk_write_transaction(Genre, [genre.pk], using=alias):
                Genre.objects.using(alias).filter(pk=genre.pk).update(name="After")
        genre.refresh_from_db(using=alias)
        results.put((genre.name, WriteGuard.objects.using(alias).get().attempt == attempt))
        connections[alias].close()


def _exercise_sync_bulk_views(model, alias, results):
    """Exercise normal synchronous update and delete responses on the routed alias."""
    from django.db import connections
    from django.test import RequestFactory
    from tests.test_bulk_view_mixin import DummyResponse, HarnessView

    class RoutedView(HarnessView):
        """Use the test model and built-in persistence."""

        bulk_fields = ["name"]

    RoutedView.model = model
    outcomes = []
    for delete, fail in ((False, True), (True, True), (False, False), (True, False)):
        model.objects.using(alias).all().delete()
        rows = model.objects.using(alias).bulk_create([model(name="First"), model(name="Second")])
        data = {"bulk_submit": "1", "selected_ids[]": [row.pk for row in rows]}
        data.update({"delete_selected": "1"} if delete else {"fields_to_update": ["name"], "name": "Changed"})
        request = RequestFactory().post("/", data)
        request.session = {}
        request.htmx = SimpleNamespace(target=None)
        request._dont_enforce_csrf_checks = True
        view = RoutedView(request)
        method = "delete" if delete else "save"
        original = getattr(model, method)
        observed = []
        before_failure = []

        def write(instance, *args, **kwargs):
            """Observe one successful statement before failing the next."""
            if fail and observed:
                before_failure.extend(model.objects.using(alias).values_list("name", flat=True))
                raise ValueError("Injected failure after the first routed write")
            result = original(instance, *args, **kwargs)
            observed.append(kwargs.get("using"))
            return result

        def render(request, template_name, context):
            """Expose the normal view error context without template fixtures."""
            return DummyResponse(template_name, context)

        def forbid_default_write(execute, sql, params, many, context):
            """Detect a write on the default connection."""
            assert not sql.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")), sql
            return execute(sql, params, many, context)

        with (
            connections["default"].execute_wrapper(forbid_default_write),
            patch.object(model, method, write),
            patch("powercrud.mixins.bulk_mixin.view_mixin.render", render),
        ):
            response = view.bulk_edit(request)
        connections[alias].close()
        names = list(model.objects.using(alias).order_by("pk").values_list("name", flat=True))
        if fail and delete:
            assert len(before_failure) == 1, "One deletion must be visible before the second fails"
        elif fail:
            assert before_failure.count("Changed") == 1, "One update must be visible before the second fails"
        outcomes.append((observed, "formError" in response.get("HX-Trigger", ""), names))
    results.put(outcomes)


@pytest.mark.django_db(transaction=True)
def test_optional_guard_and_bulk_write_share_transaction(settings):
    """A late ownership failure rolls back the guard and the application's write together."""
    from task_coordinator.context import get_current_task, task_context
    from task_coordinator.exceptions import ReservationError
    from powercrud.async_write_protection import APP_NAME, bulk_write_transaction, validate_write_protection
    from sample.models import Genre

    settings.INSTALLED_APPS = [*settings.INSTALLED_APPS, APP_NAME]
    from task_coordinator.write_guard.models import WriteGuard

    with pytest.raises(Exception, match="Run the task_coordinator_write_guard migration"):
        validate_write_protection(Genre)
    with connection.schema_editor() as editor:
        editor.create_model(WriteGuard)
    genre = Genre.objects.create(name="Original")
    try:
        validate_write_protection(Genre)

        def check(*, all_resources=False):
            """Model a lease lost exactly at the last checkpoint."""
            if all_resources:
                raise ReservationError("Lost before commit")

        with task_context("guarded"):
            get_current_task().lease = SimpleNamespace(attempt=uuid4().hex, check=check)
            with pytest.raises(ReservationError, match="Lost before commit"):
                with bulk_write_transaction(Genre, [genre.pk], using=connection.alias):
                    Genre.objects.filter(pk=genre.pk).update(name="Stale")
            assert not WriteGuard.objects.exists(), "The guard change must share the rollback"
            genre.refresh_from_db()
            assert genre.name == "Original", "The protected write must share the rollback"

        if connection.vendor != "sqlite":
            _check_guarded_handover(genre, WriteGuard)
    finally:
        with connection.schema_editor() as editor:
            editor.delete_model(WriteGuard)


def _check_guarded_handover(genre, guard_model):
    """Force another connection to seek the permit during the old commit window."""
    from django.db import connections

    from task_coordinator.context import get_current_task, task_context
    from powercrud.async_write_protection import bulk_write_transaction

    old, new = uuid4().hex, uuid4().hex
    entering, replaced = Event(), Event()

    def replacement():
        """Try to claim the guard from a second database connection."""
        db = connections[connection.alias]

        def observe(execute, sql, params, many, context):
            """Signal when the new worker first reaches its guard mutation."""
            if guard_model._meta.db_table in sql and sql.lstrip().upper().startswith(("UPDATE", "INSERT")):
                entering.set()
            return execute(sql, params, many, context)

        try:
            with task_context("replacement"), db.execute_wrapper(observe):
                get_current_task().lease = SimpleNamespace(attempt=new, check=lambda **kwargs: None)
                with bulk_write_transaction(type(genre), [genre.pk], using=db.alias):
                    replaced.set()
                    type(genre).objects.using(db.alias).filter(pk=genre.pk).update(name="Replacement")
        finally:
            db.close()

    with ThreadPoolExecutor(max_workers=1) as pool, task_context("original"):
        get_current_task().lease = SimpleNamespace(attempt=old, check=lambda **kwargs: None)
        with bulk_write_transaction(type(genre), [genre.pk], using=connection.alias):
            type(genre).objects.filter(pk=genre.pk).update(name="Original worker")
            future = pool.submit(replacement)
            assert entering.wait(5), "The replacement must reach the guard while the original is open"
            assert not replaced.is_set(), "The replacement cannot pass the guard before the original commits"
        future.result(timeout=5)
    genre.refresh_from_db()
    assert replaced.is_set() and genre.name == "Replacement", "The replacement commits after database handover"
    assert guard_model.objects.get().attempt == new, "The guard records the replacement as the new writer"


def test_optional_guard_uses_the_non_default_write_database(tmp_path):
    """The guard and the application write must use the same routed alias."""
    from powercrud.async_write_protection import APP_NAME

    context = get_context("spawn")
    results = context.Queue()
    child = context.Process(
        target=_exercise_routed_write,
        args=(str(tmp_path / "protected.sqlite3"), APP_NAME, results),
    )
    child.start()
    try:
        assert results.get(timeout=12) == ("After", True), "Commit both records on the configured write database"
    finally:
        if child.is_alive():
            child.join(timeout=2)
        if child.is_alive():
            child.terminate()
            child.join(timeout=2)


def test_unguarded_bulk_operations_roll_back_on_the_write_alias(tmp_path):
    """A mid-operation failure must roll back managed update and delete on the routed database."""
    from powercrud.async_write_protection import APP_NAME

    context = get_context("spawn")
    results = context.Queue()
    child = context.Process(
        target=_exercise_routed_write,
        args=(str(tmp_path / "routed-rollback.sqlite3"), APP_NAME, results),
        kwargs={"rollback": True},
    )
    child.start()
    try:
        outcomes, effects = results.get(timeout=15)
        assert outcomes == [(0, ["First", "Second"])] * 2 + [(2, ["Changed", "Changed"]), (2, [])], (
            "Routed update and delete must roll back after failure and commit on successful runs"
        )
        assert effects == ["rolled_back", "rolled_back", "committed", "committed", "committed"], (
            "Each routed operation must record its actual transaction outcome"
        )
    finally:
        child.join(timeout=2)
        if child.is_alive():
            child.terminate()
            child.join(timeout=2)


def test_synchronous_bulk_views_use_the_routed_write_transaction(tmp_path):
    """The ordinary view must roll back a successful first statement on failure."""
    from powercrud.async_write_protection import APP_NAME

    context = get_context("spawn")
    results = context.Queue()
    child = context.Process(
        target=_exercise_routed_write, args=(str(tmp_path / "sync.sqlite3"), APP_NAME, results),
        kwargs={"rollback": True, "sync_view": True},
    )
    child.start()
    try:
        routed = "protected_writes"
        assert results.get(timeout=15) == [
            ([routed], True, ["First", "Second"]),
            ([routed], True, ["First", "Second"]),
            ([routed, routed], False, ["Changed", "Changed"]),
            ([routed, routed], False, []),
        ], "Both synchronous views must roll back failures and commit successful writes on the routed alias"
    finally:
        child.join(timeout=2)
        if child.is_alive():
            child.terminate()
            child.join(timeout=2)


@pytest.mark.django_db(transaction=True)
def test_related_bulk_writes_share_the_managed_transaction(monkeypatch):
    """Roll back through-table updates and cascades, and reject mismatched routing."""
    from django.db import models, router
    from powercrud.mixins.bulk_mixin import BulkMixin
    from sample.models import Author, Book, Genre
    from task_coordinator.context import get_current_task, task_context

    authors = [Author.objects.create(name=f"Related author {index}") for index in range(2)]
    genre = Genre.objects.create(name="Related genre")
    books = [
        Book.objects.create(
            title=f"Related book {index}", isbn=str(uuid4().int)[:13], author=author,
            pages=100, published_date=date(2020, 1, 1),
        )
        for index, author in enumerate(authors)
    ]
    through = Book.genres.through
    monkeypatch.setattr(Book, "save", models.Model.save)
    book_ids = [book.pk for book in books]
    links = through.objects.filter(book_id__in=book_ids)
    harness = BulkMixin()

    def fail(current, total):
        """Abort after the first affected object's related writes."""
        if current == 1:
            raise RuntimeError("Injected related-write failure")

    def update(callback=None):
        """Apply the same managed many-to-many change under the active router."""
        return harness._perform_bulk_update(
            Book.objects.filter(pk__in=book_ids).order_by("pk"),
            bulk_fields=["genres"], fields_to_update=["genres"],
            field_data=[{
                "field": "genres", "value": None, "m2m_action": "add", "m2m_values": [genre.pk],
                "info": {"is_m2m": True},
            }], progress_callback=callback,
        )

    with task_context("related-rollback"):
        get_current_task().lease = SimpleNamespace(attempt=uuid4().hex, check=lambda **kwargs: None)
        assert update(fail)["success_records"] == 0, "The failed related update must report zero committed rows"
        assert not links.exists(), "Rollback must remove the first through-table write"
        route = router.db_for_write
        with monkeypatch.context() as overrides:
            overrides.setattr(
                router, "db_for_write",
                lambda model, **hints: "outside_write_transaction" if model is through else route(model, **hints),
            )
            rejected = update()
            assert "single database" in str(rejected["errors"]), "The through-table alias must be rejected before writing"
        assert update()["success_records"] == 2, "The same-alias update must succeed"
        result = harness._perform_bulk_delete(
            Author.objects.filter(pk__in=[author.pk for author in authors]).order_by("pk"), progress_callback=fail,
        )
        assert result["success_records"] == 0, "A failed cascade must report zero committed deletes"
        assert Book.objects.filter(pk__in=book_ids).count() == 2, "Rollback must restore both related books"
        assert links.count() == 2, "Rollback must restore both through-table rows"
