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
        assert Resource.objects.filter(execution_id=execution.pk, generation=execution.evidence["resource_generation"]).count() == 2, "Both authors must be reserved"
        if boundary == "uncertain":
            poll = client.get(reverse("powercrud:async_progress"), {"task_name": key})
            assert poll.status_code == 200 and poll.json()["reason"] == "submission_uncertain", "Lost acknowledgement must stay pollable"
            delivery = next(delivery for delivery in deliveries if delivery["id"] == execution.pk)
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
            delivery = next(delivery for delivery in deliveries if delivery["id"] == execution.pk)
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


@pytest.mark.parametrize("backend", ["redis", "database"])
@pytest.mark.django_db(transaction=True)
def test_sustained_lease_renewal_failure_prevents_stale_bulk_writes(
    backend, monkeypatch, settings
):
    """A lost lease rolls back its open bulk transaction and preserves a replacement."""
    from django.db import connections
    from django.test.utils import override_settings

    from task_coordinator.cache_operations import ConditionalCache
    from task_coordinator.config import CoordinatorConfig
    from task_coordinator.lease import WorkerLease
    from task_coordinator.manager import TaskCoordinator as AsyncManager
    from task_coordinator.context import get_current_task, task_context
    from task_coordinator.reservations import ReservationError, Reservations
    from powercrud.mixins.bulk_mixin.operation_mixin import OperationMixin
    from sample.models import Genre

    if connection.vendor != "postgresql":
        pytest.skip("C5.4 acceptance requires PostgreSQL for application data and DatabaseCache")

    if backend == "redis":
        password = os.environ.get("REDIS_PASSWORD")
        redis_url = os.environ.get("C5_REDIS_URL")
        if not password and not redis_url:
            pytest.skip("Redis settings are unavailable in this test environment")
        cache_config = {
            "BACKEND": "django_redis.cache.RedisCache",
            "LOCATION": redis_url or "redis://redis:6379/15",
            "OPTIONS": {"PASSWORD": password} if password else {},
            "KEY_PREFIX": f"c5-lease-{uuid4().hex}",
        }
    else:
        cache_table = f"c5_lease_cache_{uuid4().hex[:16]}"
        cache_config = {
            "BACKEND": "django.core.cache.backends.db.DatabaseCache",
            "LOCATION": cache_table,
        }

    cache_alias = f"c5_lease_{uuid4().hex[:8]}"
    namespace = uuid4().hex
    cache_settings = {**settings.CACHES, cache_alias: cache_config}
    if backend == "database":
        with connection.cursor() as cursor:
            cursor.execute(
                f"CREATE TABLE {connection.ops.quote_name(cache_table)} "
                "(cache_key varchar(255) PRIMARY KEY, value text NOT NULL, "
                "expires timestamp with time zone NOT NULL)"
            )

    old_task, replacement_task = f"old-{uuid4().hex}", f"new-{uuid4().hex}"
    old_execution, replacement_execution = uuid4().hex, uuid4().hex
    old_lease = replacement_lease = None
    continue_old = Event()
    first_write = Event()
    renewed = Event()
    outage = Event()
    renewal_failures = []
    old_progress = []

    class BulkUpdateHarness(OperationMixin):
        """Run the same protected bulk-update method used by PowerCRUD views."""

        bulk_fields = ["name"]

    harness = BulkUpdateHarness()
    genres = [Genre.objects.create(name=f"Original {index}") for index in range(2)]
    resource_ids = {"sample.genre": {genre.pk for genre in genres}}

    def perform_update(task, lease, value, progress_callback=None):
        """Run a protected bulk update inside the supplied async task context."""
        with task_context(task, manager=manager):
            get_current_task().lease = lease
            return harness._perform_bulk_update(
                Genre.objects.filter(pk__in=[genre.pk for genre in genres]).order_by("pk"),
                bulk_fields=["name"],
                fields_to_update=["name"],
                field_data=[{
                    "field": "name",
                    "value": value,
                    "info": {"type": "CharField", "is_relation": False, "is_m2m": False},
                }],
                progress_callback=progress_callback,
            )

    try:
        with override_settings(CACHES=cache_settings):
            manager = AsyncManager(coordination_config=CoordinatorConfig(
                enabled=True,
                cache_name=cache_alias,
                key_namespace=namespace,
                conflict_ttl=4,
            ))
            reservations = Reservations(manager)
            reservations.prepare(old_task, old_execution)
            assert manager.add_conflict_ids(old_task, resource_ids), (
                "The original worker must reserve every bulk-updated row"
            )
            old_state, old_attempt = reservations.claim(
                old_task, old_execution, retry=False, max_attempts=0
            )
            assert old_state == "claimed", "The original worker must claim a real lease attempt"
            old_lease = WorkerLease(manager, old_task, old_attempt, monotonic())

            original_read = ConditionalCache._read
            original_renew = Reservations.renew

            def fail_cache_reads_during_outage(_store, _key):
                """Model a cache connection failure at the conditional-read boundary."""
                if outage.is_set():
                    raise OSError("Injected coordination-cache connection failure")
                return original_read(_store, _key)

            def observe_renewal(store, task, attempt):
                """Record failed renewals and signal a confirmed backend renewal."""
                try:
                    result = original_renew(store, task, attempt)
                except OSError:
                    if task == old_task and outage.is_set():
                        renewal_failures.append(monotonic())
                    raise
                if task == old_task and result:
                    renewed.set()
                return result

            monkeypatch.setattr(ConditionalCache, "_read", fail_cache_reads_during_outage)
            monkeypatch.setattr(Reservations, "renew", observe_renewal)

            def pause_after_first_write(current, total):
                """Hold the application transaction open after its first row save."""
                old_progress.append((current, total))
                if current == 1:
                    first_write.set()
                    if not continue_old.wait(15):
                        raise AssertionError("The old worker was not released after lease handover")

            def run_old_worker():
                """Run the old worker and release its thread-local database connection."""
                try:
                    return perform_update(
                        old_task, old_lease, "Stale write", pause_after_first_write
                    )
                finally:
                    connections.close_all()

            def check_old_ownership():
                """Exercise the worker checkpoint while cache reads are failing."""
                try:
                    old_lease.check()
                except ReservationError:
                    return True
                finally:
                    connections.close_all()
                return False

            with ThreadPoolExecutor(max_workers=2) as pool:
                old_future = pool.submit(run_old_worker)
                assert first_write.wait(5), "The old bulk update must pause after its first write"
                assert renewed.wait(8), "The real backend must confirm a renewal before the outage"
                outage.set()
                ownership_future = pool.submit(check_old_ownership)
                old_lease.thread.join(timeout=10)
                assert not old_lease.thread.is_alive(), "The renewal thread must exit during the outage"
                assert len(renewal_failures) >= 2, "The renewal thread must retry failed cache reads"
                assert old_lease.lost.is_set() and monotonic() >= old_lease.cutoff, (
                    "Sustained cache failures must reach the lease cutoff"
                )
                assert ownership_future.result(timeout=2), (
                    "A worker ownership check must fail when renewal cannot be confirmed"
                )
                outage.clear()

                reservations.prepare(replacement_task, replacement_execution)
                assert not manager.add_conflict_ids(replacement_task, resource_ids), (
                    "The replacement must wait while the unguarded writer can still commit"
                )
                continue_old.set()
                old_result = old_future.result(timeout=10)
                assert old_result["success"] is False and old_result["success_records"] == 0, (
                    "The stale bulk update must report failure after rolling back"
                )
                assert old_result["errors"] == [
                    ("general", ["The background task lost its reservation."]),
                ], "The old bulk update must fail because it lost its lease"
                assert old_progress == [(1, 2)], "The old worker must stop after its first save"
                reservations.stop(old_task, old_attempt, retryable=False)
                assert reservations.close(old_task, execution=old_execution), "The matching end report permits release"
                assert manager.add_conflict_ids(replacement_task, resource_ids), "The replacement may now acquire the resources"
                replacement_state, replacement_attempt = reservations.claim(
                    replacement_task, replacement_execution, retry=False, max_attempts=0
                )
                assert replacement_state == "claimed", "The replacement must claim its own attempt"
                replacement_lease = WorkerLease(
                    manager, replacement_task, replacement_attempt, monotonic()
                )
                def replacement_owns_both_rows():
                    """Check that both reservations still belong to the replacement."""
                    return all(
                        reservations.owner("sample.genre", genre.pk) == replacement_task
                        for genre in genres
                    )

                assert replacement_owns_both_rows(), "The replacement must own both expired resources"
                assert not reservations.renew(old_task, old_attempt), (
                    "The expired attempt cannot renew after replacement, even before cleanup"
                )
                manager.remove_conflict_ids(old_task)
                assert replacement_owns_both_rows(), "Closing the old task must preserve both reservations"

                assert list(
                    Genre.objects.filter(pk__in=resource_ids["sample.genre"])
                    .order_by("pk").values_list("name", flat=True)
                ) == [genre.name for genre in genres], (
                    "Both original names must remain before the replacement writes"
                )
                assert replacement_owns_both_rows(), "The stale worker must leave both reservations intact"

                replacement_result = perform_update(
                    replacement_task, replacement_lease, "Replacement write"
                )
                assert replacement_result["success"] is True, (
                    "The replacement worker must commit after the old transaction rolls back"
                )
                assert list(Genre.objects.order_by("pk").values_list("name", flat=True)) == [
                    "Replacement write", "Replacement write",
                ], "Only the replacement's two writes should remain committed"
    finally:
        continue_old.set()
        outage.clear()
        if "manager" in locals():
            with override_settings(CACHES=cache_settings):
                for lease in (old_lease, replacement_lease):
                    if lease is not None:
                        lease.close()
                        lease.thread.join(timeout=5)
                manager.remove_conflict_ids(old_task)
                manager.remove_conflict_ids(replacement_task)
                if backend == "redis" and "reservations" in locals():
                    logical_keys = [
                        reservations.registry,
                        reservations._task_key(old_task),
                        reservations._task_key(replacement_task),
                        *(
                            reservations.resource_key(model, pk)
                            for model, ids in resource_ids.items()
                            for pk in ids
                        ),
                    ]
                    for logical_key in logical_keys:
                        client, redis_key = reservations.store._redis(logical_key)
                        client.delete(redis_key)
        connections.close_all()
        if backend == "database":
            with connection.cursor() as cursor:
                cursor.execute(f"DROP TABLE IF EXISTS {connection.ops.quote_name(cache_table)}")


@pytest.mark.parametrize("backend", ["redis", "database"])
@pytest.mark.django_db(transaction=True)
def test_force_close_and_terminal_admission_are_ordered_on_supported_backends(
    backend, settings
):
    """Recover a result admitted between public force cleanup's read and close."""
    from django.test.utils import override_settings

    from task_coordinator.config import CoordinatorConfig
    from task_coordinator.manager import TaskCoordinator as AsyncManager
    from task_coordinator.reservations import Reservations
    from task_coordinator.state import get_terminal_record
    from task_coordinator.types import Completion, ExecutionRef, ResultLookup, TaskIdentity

    if connection.vendor != "postgresql":
        pytest.skip("C6 backend race acceptance requires PostgreSQL for DatabaseCache")
    if backend == "redis":
        password = os.environ.get("REDIS_PASSWORD")
        redis_url = os.environ.get("C5_REDIS_URL")
        if not password and not redis_url:
            pytest.skip("Redis settings are unavailable in this test environment")
        cache_config = {
            "BACKEND": "django_redis.cache.RedisCache",
            "LOCATION": redis_url or "redis://redis:6379/15",
            "OPTIONS": {"PASSWORD": password} if password else {},
            "KEY_PREFIX": f"c6-race-{uuid4().hex}",
        }
    else:
        cache_table = f"c6_race_cache_{uuid4().hex[:16]}"
        cache_config = {
            "BACKEND": "django.core.cache.backends.db.DatabaseCache",
            "LOCATION": cache_table,
        }
        with connection.cursor() as cursor:
            cursor.execute(
                f"CREATE TABLE {connection.ops.quote_name(cache_table)} "
                "(cache_key varchar(255) PRIMARY KEY, value text NOT NULL, "
                "expires timestamp with time zone NOT NULL)"
            )

    cache_alias = f"c6_race_{uuid4().hex[:8]}"
    namespace = uuid4().hex
    cache_settings = {**settings.CACHES, cache_alias: cache_config}
    try:
        with override_settings(CACHES=cache_settings):
            manager = AsyncManager(coordination_config=CoordinatorConfig(
                enabled=True, cache_name=cache_alias, key_namespace=namespace, conflict_ttl=30,
            ))
            reservations = Reservations(manager)

            lease_task, lease_execution = f"lease-race-{uuid4().hex}", uuid4().hex
            reservations.prepare(lease_task, lease_execution)
            assert manager.add_conflict_ids(lease_task, {"app.Book": {"lease-resource"}}), (
                "The running lease must own its resource before the expiry race"
            )
            claimed, attempt = reservations.claim(lease_task, lease_execution, retry=False, max_attempts=0)
            assert claimed == "claimed", "The expiry race must start from a claimed running attempt"
            lease_key = reservations._task_key(lease_task)
            reservations.store.change(lease_key, lambda job: ({**job, "deadline": 0}, None))
            lease_job = reservations.store.get(lease_key)
            resource_key = reservations.resource_key("app.Book", "lease-resource")
            owner = (lease_task, lease_job["owner"], lease_job["resources"][resource_key])
            stale_expiry_read, renewed = Event(), Event()
            original_get = reservations.store.get
            original_live = Reservations._live

            def pause_expiry_read(key):
                """Let renewal commit after a read has captured the old deadline."""
                job = original_get(key)
                if key == lease_key and current_thread().name.endswith("_0"):
                    stale_expiry_read.set()
                    assert renewed.wait(5), "Renewal must commit before the stale read returns"
                return job

            def allow_controlled_renewal(job):
                """Allow only the competing renewal to proceed from the injected deadline."""
                if current_thread().name.endswith("_1"):
                    return bool(job and job.get("state") == "running")
                return original_live(job)

            with (
                patch.object(reservations.store, "get", side_effect=pause_expiry_read),
                patch.object(Reservations, "_live", staticmethod(allow_controlled_renewal)),
            ):
                def expire_observed_owner():
                    """Observe ownership from a snapshot taken before renewal commits."""
                    from django.db import connections

                    try:
                        return reservations._owner_live(owner)
                    finally:
                        connections.close_all()

                def renew_before_expiry_write():
                    """Commit renewal before the earlier read returns."""
                    from django.db import connections

                    assert stale_expiry_read.wait(5), "Expiry must first observe the old deadline"
                    try:
                        return reservations.renew(lease_task, attempt)
                    finally:
                        renewed.set()
                        connections.close_all()

                with ThreadPoolExecutor(max_workers=2, thread_name_prefix="c6") as pool:
                    expiry_future = pool.submit(expire_observed_owner)
                    renewal_future = pool.submit(renew_before_expiry_write)
                    assert renewal_future.result(timeout=8), "The live attempt's renewal must commit"
                    assert expiry_future.result(timeout=8), "A stale lease snapshot cannot release a managed resource"
            assert reservations._owner_live(owner), "A fresh read must see the renewed owner"
            renewed_job = reservations.store.get(lease_key)
            assert renewed_job["state"] == "running" and renewed_job["deadline"] > 0, (
                "A renewal committed before expiration must leave the reservation running"
            )

            task = f"race-{uuid4().hex}"
            execution = uuid4().hex
            resource = uuid4().hex
            identity = TaskIdentity(
                task,
                manager.get_manager_spec(),
                manager.get_coordination_config().to_snapshot(),
                ExecutionRef("q2", execution, {"lease_managed": True}),
            )
            manager.put_task_identity(identity)
            reservations.prepare(task, execution)
            assert manager.add_conflict_ids(task, {"app.Book": {resource}}), (
                "The race task must own the resource before force cleanup starts"
            )
            completion = Completion(
                task, identity.execution, success=True, result={"winner": "result"},
                finished_at=manager._current_timestamp(), finality=True,
            )
            force_has_read, result_admitted = Event(), Event()
            begin_close = Reservations.begin_close

            def pause_before_close(instance, task_key, **kwargs):
                """Pause the public force path after its first reservation read."""
                force_has_read.set()
                assert result_admitted.wait(5), "Result admission must commit before force closes"
                return begin_close(instance, task_key, **kwargs)

            def admit_without_publishing():
                """Simulate a publisher stopping immediately after admission."""
                from django.db import connections

                try:
                    assert force_has_read.wait(5), "Force must first read the reservation without a result"
                    return reservations.accept_terminal(task, execution, completion)
                finally:
                    result_admitted.set()
                    connections.close_all()

            with patch.object(Reservations, "begin_close", autospec=True, side_effect=pause_before_close):
                with ThreadPoolExecutor(max_workers=1) as pool:
                    admission = pool.submit(admit_without_publishing)
                    outcome = manager.force_cleanup_task(task, reason="controlled race")
                    assert admission.result(timeout=8) == completion, "The result must win admission"

            assert outcome["status"] == "cleaned" and not outcome["execution_unknown"], (
                "Public force cleanup must report the admitted result even when its initial read missed it"
            )
            assert outcome["conflict_lock_keys"] == 1, "Force cleanup must count its actual deletion"
            retained = get_terminal_record(manager.get_coordination_config(), identity)
            assert retained is not None and retained["details"]["value"] == {"winner": "result"}, (
                "Public force cleanup must publish the result admitted before close"
            )
            assert not manager.check_conflict({"app.Book": [resource]}), "The closed owner must release its resource"

            for sweep in (False, True):
                late_task = f"late-result-{uuid4().hex}"
                late_identity = TaskIdentity(
                    late_task, manager.get_manager_spec(), manager.get_coordination_config().to_snapshot(),
                    ExecutionRef("q2", uuid4().hex, {"lease_managed": True}),
                )
                manager.put_task_identity(late_identity)
                reservations.prepare(late_task, late_identity.execution.id)
                assert manager.add_conflict_ids(late_task, {"app.Book": {resource}}), (
                    "The lookup race task must acquire the resource before force cleanup"
                )
                late_completion = Completion(late_task, late_identity.execution, success=True, finality=True)
                new_task = f"new-owner-{uuid4().hex}"
                new_execution = uuid4().hex

                def lookup(ref, *, wait_ms):
                    """Force-close after result lookup and before its admission."""
                    if ref.id != late_identity.execution.id:
                        return ResultLookup(kind="missing")
                    forced = manager.force_cleanup_task(late_task, reason="operator won lookup race")
                    assert forced["conflict_lock_keys"] == 1, "Force closure must release exactly one owned resource"
                    reservations.prepare(new_task, new_execution)
                    assert manager.add_conflict_ids(new_task, {"app.Book": {resource}}), (
                        "A replacement must be able to acquire the released resource"
                    )
                    return ResultLookup(kind="found", completion=late_completion)

                with patch.object(manager._q2_adapter, "lookup", side_effect=lookup):
                    if sweep:
                        result = manager.cleanup_completed_tasks()
                        assert late_task in result["uncertain"], "The losing sweep must report uncertainty"
                    else:
                        result = manager.get_task_observation(late_task, cache_only=False)
                        assert not result["terminal"], "The losing poll must report no terminal result"
                assert get_terminal_record(manager.get_coordination_config(), late_identity) is None, (
                    "A fetched result must not publish once force closure wins"
                )
                assert reservations.owner("app.Book", resource) == new_task, (
                    "The losing path must preserve the replacement owner's lock"
                )
                assert reservations.close(new_task, execution=new_execution), "Release the replacement before the next case"

            old, old_execution = f"expired-{uuid4().hex}", uuid4().hex
            replacement, replacement_execution = f"replacement-{uuid4().hex}", uuid4().hex
            resource = uuid4().hex
            reservations.prepare(old, old_execution)
            assert manager.add_conflict_ids(old, {"app.Book": {resource}}), (
                "The expired reservation must initially own the replacement resource"
            )
            reservations.store.change(
                reservations._task_key(old),
                lambda job: ({**job, "deadline": 0}, None),
            )
            assert reservations.invalidate_expired_queued(old, old_execution), (
                "Conditional expiry must invalidate the queued owner"
            )
            assert reservations.release_closed(old, execution=old_execution)["released"] == 1, (
                "Expiry cleanup should count the resource deletion it performs"
            )
            reservations.prepare(replacement, replacement_execution)
            assert manager.add_conflict_ids(replacement, {"app.Book": {resource}}), (
                "A replacement should acquire after queued invalidation"
            )
            reservations.release_closed(old, execution=old_execution)
            assert reservations.owner("app.Book", resource) == replacement, (
                "Retrying the old release must preserve the replacement owner's lock"
            )
    finally:
        if backend == "database":
            with connection.cursor() as cursor:
                cursor.execute(f"DROP TABLE IF EXISTS {connection.ops.quote_name(cache_table)}")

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
@pytest.mark.parametrize("blocked", [False, True])
def test_two_books_share_a_genre_in_one_q2_job(blocked):
    """A shared genre is reentrant for its owner and remains exclusive to other jobs."""
    from django_q.brokers.orm import ORM
    from django_q.monitor import monitor
    from django_q.signing import SignedPackage
    from django_q.worker import worker

    from powercrud.async_manager import AsyncManager
    from sample.models import Author, Book, Genre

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
        assert manager.add_conflict_ids(blocker, {"sample.genre": {genre.pk}}), "Set up an independent genre owner"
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
        if blocked:
            manager.remove_conflict_ids(blocker)


@pytest.mark.django_db(transaction=True)
def test_guarded_handover_orders_two_powercrud_workers(settings, monkeypatch, client):
    """Release a guarded reservation while an old worker still holds the database lock."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from django.db import connections
    from django.urls import reverse
    from powercrud.async_manager import AsyncConfigurationError, AsyncManager
    from sample.models import Genre
    from sample.views import GenreCRUDView
    from task_coordinator import write_protection
    from task_coordinator.context import get_current_task
    from task_coordinator.reservations import Reservations

    if connection.vendor != "postgresql":
        pytest.skip("Guarded handover requires PostgreSQL")
    settings.INSTALLED_APPS = [*settings.INSTALLED_APPS, write_protection.APP_NAME]
    from task_coordinator.write_guard.models import WriteGuard

    manager = AsyncManager()
    settings.TASK_COORDINATOR_GUARDED_HANDOVER = {manager.conflict_model_prefix: "default"}
    with pytest.raises(AsyncConfigurationError, match="built-in PowerCRUD"):
        manager.launch_async_task("sample.tasks.custom_bulk_writer", sync=True)
    with connection.schema_editor() as editor:
        editor.create_model(WriteGuard)
    genre = Genre.objects.create(name="Original")
    old_key, new_key = uuid4().hex, uuid4().hex
    old_ready, old_continue, new_waiting, new_guarded = Event(), Event(), Event(), Event()
    original_check = write_protection.check_task_ownership
    original_guard = write_protection._guard_resources

    def check(*, all_resources=False):
        """Pause the old attempt after its final ownership checkpoint."""
        original_check(all_resources=all_resources)
        if all_resources and get_current_task().task_name == old_key:
            old_ready.set()
            assert old_continue.wait(10), "The test must let the old transaction commit"

    def guard(alias, lease, model, ids):
        """Observe the replacement enter database guard acquisition."""
        if get_current_task().task_name == new_key:
            new_waiting.set()
        original_guard(alias, lease, model, ids)
        if get_current_task().task_name == new_key:
            name = Genre.objects.using(alias).get(pk=genre.pk).name
            assert name == "Old worker", "The old transaction must have committed before the replacement gets its guard"
            new_guarded.set()

    def run(task_key, value):
        """Launch the normal guarded PowerCRUD worker on a separate connection."""
        try:
            return AsyncManager().launch_async_task(
                "powercrud.tasks.bulk_update_task", "sample.Genre", [genre.pk], None, ["name"], ["name"],
                [{"field": "name", "value": value, "info": {"is_m2m": False}}],
                task_key=task_key, conflict_ids={"sample.genre": {genre.pk}}, sync=True,
            )
        finally:
            connections.close_all()

    monkeypatch.setattr(write_protection, "check_task_ownership", check)
    monkeypatch.setattr(write_protection, "_guard_resources", guard)
    monkeypatch.setattr(GenreCRUDView, "get_bulk_async_enabled", lambda self: False)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            old = pool.submit(run, old_key, "Old worker")
            try:
                assert old_ready.wait(8), "The old worker must hold the database guard before handover"
                reservations = Reservations(manager)
                reservation_key = reservations._task_key(old_key)
                guarded = reservations.store.get(reservation_key)["write_guards"]
                reservations.store.change(reservation_key, lambda job: ({
                    **job, "deadline": 0, "write_guards": {**guarded, "resources": set()},
                }, None))
                incomplete = manager.cleanup_completed_tasks()
                assert old_key in incomplete["uncertain"], "Incomplete guard coverage must retain the reservation"
                assert manager.check_conflict({"sample.genre": [genre.pk]}), "The old reservation must remain held"
                reservations.store.change(reservation_key, lambda job: ({**job, "write_guards": guarded}, None))
                settings.TASK_COORDINATOR_GUARDED_HANDOVER = {manager.conflict_model_prefix: "another_alias"}
                wrong_alias = manager.cleanup_completed_tasks()
                assert old_key in wrong_alias["uncertain"], "A different deployment alias cannot authorize handover"
                settings.TASK_COORDINATOR_GUARDED_HANDOVER = {manager.conflict_model_prefix: "default"}
                released = manager.cleanup_completed_tasks()["cleaned"][old_key]
                assert released["conflict_lock_keys"] == 1, "Matching guard proof must allow release without an override"
                assert released["execution_unknown"], "Handover must preserve uncertainty about the old commit"
                assert manager.get_task_observation(old_key)["status"] == "unknown", (
                    "Guarded release must leave the original outcome unknown"
                )
                assert manager.check_conflict({"sample.genre": [genre.pk]}) == {genre.pk}, (
                    "The handover marker must remain visible to unguarded writers"
                )
                for operation, expected in (("update", 200), ("inline-row", 423), ("delete", 200)):
                    response = client.post(
                        reverse(f"sample:genre-{operation}", args=[genre.pk]),
                        {"name": "Single writer"}, HTTP_HX_REQUEST="true", HTTP_HX_TARGET="content",
                    )
                    assert response.status_code == expected, f"The {operation} route must report a handled conflict"
                    if operation == "inline-row":
                        assert "inline-row-locked" in response["HX-Trigger"], "Inline editing must report a row lock"
                    else:
                        assert b"bulk operation" in response.content, f"The {operation} response must explain the conflict"
                replacement = pool.submit(run, new_key, "Replacement")
                assert new_waiting.wait(8), "The replacement must acquire the same database guard"
                assert not new_guarded.wait(0.2), "The replacement cannot acquire the guard while the old writer holds it"
            finally:
                old_continue.set()
            old.result(timeout=10)
            replacement.result(timeout=10)
        genre.refresh_from_db()
        assert genre.name == "Replacement", "The replacement must write after the old transaction commits"
        assert manager.get_task_observation(old_key)["status"] == "success", "Late commit evidence must resolve the closed attempt"
        manager.cleanup_completed_tasks()
        assert not manager.check_conflict({"sample.genre": [genre.pk]}), "Matching effects evidence must clear the handover marker"
    finally:
        with connection.schema_editor() as editor:
            editor.delete_model(WriteGuard)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("outcome", ["commit", "rollback", "stop"])
def test_bulk_retry_requires_transaction_evidence(monkeypatch, outcome):
    """Retry a proved rollback and preserve completion after a reporting error."""
    from django_q.brokers.orm import ORM
    from django_q.models import OrmQ
    from django_q.monitor import monitor
    from django_q.signing import SignedPackage
    from django_q.worker import worker
    from django.utils import timezone
    from powercrud.async_manager import AsyncManager
    from sample.models import Genre

    update_progress = AsyncManager.update_progress
    save = Genre.save
    writes = []
    manager = AsyncManager()

    def report(self, task_name, progress_data):
        """Fail after the worker's protected transaction has returned."""
        if outcome == "commit" and progress_data.startswith("completed update"):
            raise RuntimeError("Injected post-commit reporting failure")
        return update_progress(self, task_name, progress_data)

    def save_then_check(self, *args, **kwargs):
        """Fail the first application write inside the transaction under test."""
        save(self, *args, **kwargs)
        if self.name == "Committed":
            writes.append(self.pk)
            if outcome == "rollback" and len(writes) == 1:
                raise RuntimeError("Injected rollback after writing")
            if outcome == "stop":
                target = manager.get_task_observation(task_key)["stop_target"]
                identity = manager.get_task_identity(task_key)
                assert manager.request_task_stop(identity, target["execution"], target["attempt"]) == "accepted", (
                    "Accept the matching stop while the real q2 worker has uncommitted writes"
                )

    monkeypatch.setattr(AsyncManager, "update_progress", report)
    monkeypatch.setattr(Genre, "save", save_then_check)
    broker = ORM()
    broker.list_key = uuid4().hex
    genre = Genre.objects.create(name="Before")

    def deliver(receipt, package):
        """Pass one receipt through the real q2 worker and monitor."""
        delivery = SignedPackage.loads(package)
        delivery["ack_id"] = receipt
        incoming, outgoing = Queue(), Queue()
        incoming.put(delivery)
        incoming.put("STOP")
        worker(incoming, outgoing, Value("d", 0))
        outgoing.put("STOP")
        monitor(outgoing, broker)

    try:
        task_key = manager.launch_async_task(
            "powercrud.tasks.bulk_update_task", "sample.Genre", [genre.pk], None, ["name"], ["name"],
            [{"field": "name", "value": "Committed", "info": {"is_m2m": False}}],
            conflict_ids={"sample.genre": {genre.pk}}, broker=broker, sync=False,
            ack_failure=False, safe_replay=outcome == "commit",
        )
        receipt, package = broker.dequeue()[0]
        deliver(receipt, package)
        if outcome == "stop":
            genre.refresh_from_db()
            assert genre.name == "Before", "The real worker must roll back its write"
            manager.remove_progress_key(task_key)
            assert manager.get_task_observation(task_key)["lifecycle_status"] == "stopped", "Report a safely released stop"
            assert not manager.check_conflict({"sample.genre": [genre.pk]}), "Release the stopped worker's resource"
            assert not OrmQ.objects.filter(pk=receipt).exists(), "Accepted stop must prevent a retry"
            return
        if outcome == "rollback":
            genre.refresh_from_db()
            assert genre.name == "Before", "The first attempt must actually roll back the write"
            assert OrmQ.objects.filter(pk=receipt).exists(), "Confirmed rollback permits another delivery"
            OrmQ.objects.filter(pk=receipt).update(lock=timezone.now())
            deliver(*broker.dequeue()[0])
        genre.refresh_from_db()
        assert genre.name == "Committed", "The reporting failure must preserve the committed changes"
        observation = manager.get_task_observation(task_key)
        assert observation["status"] == "success", "A confirmed commit must report completion"
        if outcome == "commit":
            assert "Injected post-commit reporting failure" in str(observation["details"]), "Keep the reporting error visible"
        assert len(writes) == (2 if outcome == "rollback" else 1), "Only the rolled back attempt may be repeated"
        assert not OrmQ.objects.filter(pk=receipt).exists(), "The committed attempt must not be retried"
    finally:
        broker.purge_queue()


@pytest.mark.django_db(transaction=True)
def test_optional_guard_and_bulk_write_share_transaction(settings):
    """A late ownership failure rolls back the guard and the application's write together."""
    from task_coordinator.context import get_current_task, task_context
    from task_coordinator.reservations import ReservationError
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
