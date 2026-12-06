"""Prove PowerCRUD relationship writes participate in database coordination."""

import pytest
from django.db import connection, transaction
from django.urls import reverse


@pytest.fixture
def protected_relationships(settings, monkeypatch, client, record_property):
    """Enable the normal PowerCRUD factory and the sample relationship graph."""
    from django.db.backends.postgresql.psycopg_any import IsolationLevel
    from task_coordinator.models import CoordinationLock

    if connection.vendor != "postgresql":
        pytest.skip("Database coordination requires PostgreSQL")
    record_property("postgresql_version", connection.pg_version)
    record_property("database_driver", f"{connection.Database.__name__} {connection.Database.__version__}")
    monkeypatch.setitem(connection.settings_dict, "OPTIONS", {"isolation_level": IsolationLevel.READ_COMMITTED})
    settings.TASK_COORDINATOR_DATABASE_ALIAS = "default"
    settings.TASK_COORDINATOR_PROTECTED_RELATIONSHIPS = {
        "powercrud": (
            ("sample.Book", "author"),
            ("sample.Profile", "author"),
            ("sample.Profile", "favorite_genre"),
            ("sample.Author_genres", "author"),
            ("sample.Author_genres", "genre"),
            ("sample.Book_genres", "book"),
            ("sample.Book_genres", "genre"),
        ),
    }
    CoordinationLock.objects.get_or_create(pk=1)
    client.post(reverse("sample:demo-login", args=["manager"]))


@pytest.mark.django_db(transaction=True)
def test_protected_ordinary_delete_cascades_through_and_set_null(protected_relationships, client):
    """Use the actual delete POST and inspect the collector's committed mutations."""
    from datetime import date
    from sample.models import Author, Book, Genre, Profile

    author = Author.objects.create(name="Cascade parent")
    genre = Genre.objects.create(name="Cascade genre")
    book = Book.objects.create(author=author, title="Cascade book", isbn="1111111111", published_date=date.today(), pages=20)
    book.genres.add(genre)
    profile = Profile.objects.create(author=author, nickname="Cascade profile", favorite_genre=genre)

    removed_genre = client.post(reverse("sample:genre-delete", args=[genre.pk]))
    assert removed_genre.status_code == 302, f"The guarded genre delete must succeed: {removed_genre.content!r}"
    profile.refresh_from_db()
    assert profile.favorite_genre_id is None, "The collector must apply the declared SET_NULL"
    assert not Book.genres.through.objects.filter(book_id=book.pk).exists(), "Fast-deleted through rows must be covered"
    book.genres.add(Genre.objects.create(name="Intermediate parent genre"))
    removed_author = client.post(reverse("sample:author-delete", args=[author.pk]))
    assert removed_author.status_code == 302, f"The guarded author delete must succeed: {removed_author.content!r}"
    assert not Book.objects.filter(pk=book.pk).exists(), "The intermediate Book must cascade"
    assert not Book.genres.through.objects.filter(book_id=book.pk).exists(), "The Book's through rows must cascade"
    assert not Profile.objects.filter(pk=profile.pk).exists(), "The Profile must cascade"


@pytest.mark.django_db(transaction=True)
def test_protected_delete_refuses_owned_child_and_undeclared_targets(protected_relationships, settings, client):
    """Keep the real POST from mutating any row when protection cannot be established."""
    from datetime import date
    from django.utils import timezone
    from powercrud.async_manager import AsyncManager
    from sample.models import Author, Book
    from task_coordinator.database_execution import prepare_execution, request_stop
    from task_coordinator.database_resources import resource_key
    from task_coordinator.types import ExecutionRef, TaskIdentity

    author = Author.objects.create(name="Owned parent")
    book = Book.objects.create(author=author, title="Owned book", isbn="2222222222", published_date=date.today(), pages=20)
    manager = AsyncManager()
    config = manager.get_coordination_config()
    identity = TaskIdentity("owned-child", manager.get_manager_spec(), config.to_snapshot(), ExecutionRef(id="owned-child"))
    key = resource_key(manager.conflict_model_prefix, Book._meta.label_lower, book.pk)
    prepare_execution(
        "default", namespace=config.key_namespace, identity=identity, keys={key},
        queue_deadline=timezone.now(), envelope_deadline=timezone.now(),
    )
    response = client.post(reverse("sample:author-delete", args=[author.pk]), HTTP_HX_REQUEST="true")
    assert response.status_code == 200 and b"bulk operation" in response.content, "A reserved child must use the delete conflict response"
    assert Author.objects.filter(pk=author.pk).exists() and Book.objects.filter(pk=book.pk).exists(), "Contention must leave the graph intact"
    assert request_stop("default", identity.execution.id, None) == "cancelled", "The test must release the child reservation"
    settings.TASK_COORDINATOR_PROTECTED_RELATIONSHIPS = {}
    client.post(reverse("sample:author-delete", args=[author.pk]), HTTP_HX_REQUEST="true")
    assert Author.objects.filter(pk=author.pk).exists() and Book.objects.filter(pk=book.pk).exists(), "Undeclared relationships must leave the graph intact"


@pytest.mark.django_db(transaction=True)
def test_cooperating_writer_moves_between_locked_parents(protected_relationships):
    """Use the same parent-lock API from a standalone persistence transaction."""
    from powercrud.async_manager import AsyncManager
    from sample.models import Author, Profile
    from task_coordinator.relationships import RelationshipGuard

    old = Author.objects.create(name="Old parent")
    new = Author.objects.create(name="New parent")
    profile = Profile.objects.create(author=old, nickname="Moving child")
    with transaction.atomic():
        RelationshipGuard(AsyncManager()).protect_changes(profile, foreign_keys={"author": new})
        profile.author = new
        profile.save(using="default")
    with transaction.atomic():
        RelationshipGuard(AsyncManager()).delete(Author, {old.pk})
    profile.refresh_from_db()
    assert profile.author_id == new.pk, "A later parent delete must discover the committed reparenting"


@pytest.mark.django_db(transaction=True)
def test_real_delete_and_create_posts_share_parent_lock(protected_relationships, client, monkeypatch):
    """Hold a real parent delete in flight and try creating its child from a second request."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from django.db import connections
    from django.db.models.deletion import Collector
    from django.test import Client
    from sample.models import Author, Profile

    def create(parent):
        """Submit the real profile creation route."""
        from sample.models import Profile

        return client.post(reverse("sample:profile-create"), {
            "author": parent.pk, "nickname": "Competing profile",
            "status": Profile.Status.ACTIVE, "priority_band": Profile.PriorityBand.MEDIUM,
        })

    edit_wins = Author.objects.create(name="Create wins")
    created = create(edit_wins)
    assert created.status_code == 302, f"The create POST must succeed: {created.content!r}"
    assert Profile.objects.filter(author=edit_wins).exists(), "The first writer must commit its relationship"
    client.post(reverse("sample:author-delete", args=[edit_wins.pk]))
    assert not Profile.objects.filter(author=edit_wins).exists(), "The later collector must see the committed relationship"

    delete_wins = Author.objects.create(name="Delete wins")
    entered = Event()
    proceed = Event()
    original_delete = Collector.delete

    def pause_delete(self):
        """Hold the transaction after verifying the collector."""
        if self.data.get(Author) and any(row.pk == delete_wins.pk for row in self.data[Author]):
            entered.set()
            if not proceed.wait(10):
                raise RuntimeError("Test did not release the delete")
        return original_delete(self)

    monkeypatch.setattr(Collector, "delete", pause_delete)

    def delete_request():
        """Use a separate HTTP client and PostgreSQL connection."""
        try:
            other = Client()
            other.cookies = client.cookies.copy()
            return other.post(reverse("sample:author-delete", args=[delete_wins.pk]))
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(delete_request)
        try:
            assert entered.wait(5), "The delete POST must get past discovery before the creator starts"
            refused = create(delete_wins)
            assert refused.status_code == 409, "Child creation must refuse the locked parent"
            assert not Profile.objects.filter(author=delete_wins).exists(), "The unsuccessful POST must not create a child"
        finally:
            proceed.set()
        assert pending.result(timeout=5).status_code == 302, "The winning delete must commit"


@pytest.mark.django_db(transaction=True)
def test_real_bulk_delete_commits_with_coordinator_marker(protected_relationships, client, monkeypatch):
    """Send a signed ORM broker package through the actual q2 worker and monitor."""
    from multiprocessing import Value
    from queue import Queue
    from django_q.brokers import get_broker
    from django_q.monitor import monitor
    from django_q.signing import SignedPackage
    from django_q.worker import worker
    from sample.models import Author, Profile
    from sample.views import AuthorCRUDView
    from task_coordinator.models import AttemptGate, Execution, Resource

    monkeypatch.setattr(AuthorCRUDView, "bulk_delete", True, raising=False)
    authors = [Author.objects.create(name=f"Bulk delete author {index}") for index in range(2)]
    ids = [author.pk for author in authors]
    for author in authors:
        Profile.objects.create(author=author, nickname="Bulk delete child")
    response = client.post(
        reverse("sample:author-bulk-edit"),
        {"bulk_submit": "1", "selected_ids[]": ids, "delete_selected": "1"},
        HTTP_HX_REQUEST="true",
    )
    execution = Execution.objects.first()
    assert execution is not None, f"The real bulk delete POST must enqueue: {response.content!r}"
    broker = get_broker()
    receipt, package = broker.dequeue()[0]
    task = SignedPackage.loads(package)
    assert task["id"] == execution.pk, "The ORM receipt must match durable execution identity"
    task["ack_id"] = receipt
    incoming, outgoing = Queue(), Queue()
    incoming.put(task)
    incoming.put("STOP")
    worker(incoming, outgoing, Value("d", 0))
    outgoing.put("STOP")
    monitor(outgoing, broker)
    execution.refresh_from_db()
    assert execution.evidence["outcome"]["status"] == "success", "Bulk delete must admit a successful outcome"
    assert AttemptGate.objects.get(pk=execution.current_attempt).committed_at, "The actual delete must leave its commit marker"
    assert not Author.objects.filter(pk__in=ids).exists(), "Both selected roots must be deleted"
    assert not Profile.objects.filter(author_id__in=ids).exists(), "Both declared children must cascade"
    assert not Resource.objects.filter(execution_id=execution.pk).exists(), "The completed delete must release its reservations"


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("outcome", ["stopped", "failed", "completed"])
def test_database_authors_stop_uses_durable_state(protected_relationships, client, monkeypatch, outcome):
    """Exercise Authors through the normal manager, broker, worker and HTTP Stop endpoint."""
    from concurrent.futures import ThreadPoolExecutor
    from multiprocessing import Value
    from queue import Queue
    from threading import Event
    from django.db import connections
    from django_q.brokers import get_broker
    from django_q.monitor import monitor
    from django_q.signing import SignedPackage
    from django_q.worker import worker
    from powercrud.async_manager import AsyncManager
    from sample.models import Author, Genre
    from task_coordinator.models import AttemptGate, Execution, Resource

    authors = [Author.objects.create(name=f"Stop boundary author {index}") for index in range(2)]
    genre = Genre.objects.create(name="Stop boundary genre")
    client.post(reverse("sample:author-bulk-edit"), {
        "bulk_submit": "1", "selected_ids[]": [author.pk for author in authors],
        "fields_to_update": ["genres"], "genres_action": "add", "genres": [genre.pk],
    }, HTTP_HX_REQUEST="true")
    execution = Execution.objects.get()
    url = reverse("powercrud:async_progress")
    queued = client.get(url, {"task_name": execution.task_key}).json()
    assert queued["stop_target"] == {"execution": execution.pk, "attempt": None}, "The normal factory must expose queued Stop"
    broker = get_broker()
    receipt, package = broker.dequeue()[0]
    entered, proceed = Event(), Event()
    save_author = Author.save

    def wait_for_stop():
        """Hold the worker at the selected boundary."""
        entered.set()
        if not proceed.wait(12):
            raise RuntimeError("The Stop request did not release the write barrier.")

    def pause_save(instance, *args, **kwargs):
        """Pause after the first covered write so Stop and an unrelated error can race."""
        result = save_author(instance, *args, **kwargs)
        if not entered.is_set():
            wait_for_stop()
            if outcome == "failed":
                raise ValueError("Unrelated Authors write error")
        return result

    def pause_marker(execute, sql, params, many, context):
        """Pause after the final checkpoint and marker write, before commit."""
        result = execute(sql, params, many, context)
        if 'UPDATE "task_coordinator_attemptgate"' in sql and '"committed_at" =' in sql:
            wait_for_stop()
        return result

    if outcome != "completed":
        monkeypatch.setattr(Author, "save", pause_save)

    def deliver():
        """Run the real worker and monitor on an independent PostgreSQL connection."""
        try:
            task = SignedPackage.loads(package)
            task["ack_id"] = receipt
            incoming, outgoing = Queue(), Queue()
            incoming.put(task)
            incoming.put("STOP")
            if outcome == "completed":
                with connections["default"].execute_wrapper(pause_marker):
                    worker(incoming, outgoing, Value("d", 0))
            else:
                worker(incoming, outgoing, Value("d", 0))
            outgoing.put("STOP")
            monitor(outgoing, broker)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        completed = pool.submit(deliver)
        try:
            assert entered.wait(8), "The actual worker must reach the write barrier"
            manager = AsyncManager()
            manager.cache.delete(f"{manager.progress_prefix}{execution.task_key}")
            running = client.get(url, {"task_name": execution.task_key}).json()
            assert running["status"] == "in_progress" and running["progress"] is None, "A missing display payload must not stop polling"
            payload = {"action": "request_stop", "task_name": execution.task_key}
            stale = client.post(url, {**payload, **queued["stop_target"], "attempt": ""}).json()
            assert stale["stop_disposition"] == "stale", "A stale queued target must lose to first claim"
            stopped = client.post(url, {**payload, **running["stop_target"]}).json()
            assert stopped["stop_disposition"] == "accepted", "Stop must proceed while the writer holds its gate"
            assert stopped["lifecycle_status"] == "stop_requested", "The UI must wait for transaction evidence"
        finally:
            proceed.set()
        completed.result(timeout=12)
    result = client.get(url, {"task_name": execution.task_key}).json()
    assert result["lifecycle_status"] == outcome, "The terminal lifecycle must match the transaction outcome"
    if outcome == "failed":
        assert result["reason"] == "confirmed_rollback", "The built-in bulk update declares full rollback evidence"
    assert genre.authors.count() == (2 if outcome == "completed" else 0), "The related rows must match commit or rollback"
    execution.refresh_from_db()
    gate = AttemptGate.objects.get(pk=execution.current_attempt)
    assert bool(gate.committed_at) == (outcome == "completed"), "The marker must agree with the actual guarded write"
    assert not Resource.objects.filter(execution_id=execution.pk).exists(), "Final results must release exact ownership"


@pytest.mark.django_db(transaction=True)
def test_undeclared_form_override_raises_configuration_error(protected_relationships, client, monkeypatch):
    """A permanent override misconfiguration must surface before calling persistence."""
    from powercrud.async_manager import AsyncConfigurationError
    from sample.models import Genre
    from sample.views import GenreCRUDView

    genre = Genre.objects.create(name="Before edit")

    def unmanaged_persistence(self, **kwargs):
        """Represent an undeclared application persistence hook."""
        pytest.fail("The unguarded persistence hook must never be called")

    monkeypatch.setattr(GenreCRUDView, "persist_single_object", unmanaged_persistence)
    with pytest.raises(AsyncConfigurationError, match="Custom form persistence requires"):
        client.post(reverse("sample:genre-update", args=[genre.pk]), {"name": "Unprotected edit"})
    genre.refresh_from_db()
    assert genre.name == "Before edit", "A configuration error must leave the row untouched"


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("operation", ["update", "inline-row"])
def test_ordinary_edit_wins_against_overlapping_reservation(protected_relationships, client, monkeypatch, operation):
    """Hold an actual edit transaction and submit overlapping and disjoint reservations."""
    from concurrent.futures import ThreadPoolExecutor
    from datetime import timedelta
    from threading import Event
    from django.db import connections
    from django.test import Client
    from django.utils import timezone
    from powercrud.async_manager import AsyncManager
    from sample.models import Genre
    from task_coordinator.database_execution import prepare_execution
    from task_coordinator.database_resources import ResourceContention, resource_key
    from task_coordinator.types import ExecutionRef, TaskIdentity

    first = Genre.objects.create(name="Before ordinary edit")
    second = Genre.objects.create(name="Disjoint")
    manager = AsyncManager()
    config = manager.get_coordination_config()
    ready, finish = Event(), Event()
    original_save = Genre.save

    def save(genre, *args, **kwargs):
        """Pause a successful save before its POST transaction can commit."""
        result = original_save(genre, *args, **kwargs)
        if genre.pk == first.pk:
            ready.set()
            if not finish.wait(10):
                raise RuntimeError("The edit was not released.")
        return result

    monkeypatch.setattr(Genre, "save", save)

    def submit(name, pk):
        """Use the coordinator's real reservation path on the main connection."""
        identity = TaskIdentity(name, manager.get_manager_spec(), config.to_snapshot(), ExecutionRef(id=name))
        deadline = timezone.now() + timedelta(minutes=1)
        return prepare_execution(
            "default", namespace=config.key_namespace, identity=identity,
            keys={resource_key(manager.conflict_model_prefix, Genre._meta.label_lower, pk)},
            queue_deadline=deadline, envelope_deadline=deadline,
        )

    def edit():
        """Execute the selected normal POST through a second connection."""
        try:
            other = Client()
            other.cookies = client.cookies.copy()
            headers = {"HTTP_HX_REQUEST": "true"} if operation == "inline-row" else {}
            return other.post(reverse(f"sample:genre-{operation}", args=[first.pk]), {"name": "After ordinary edit"}, **headers)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(edit)
        try:
            assert ready.wait(5), "The real POST must reach the guarded save"
            with pytest.raises(ResourceContention):
                submit("overlap", first.pk)
            assert submit("disjoint", second.pk).claim_count == 0, "An unrelated reservation must proceed"
        finally:
            finish.set()
        expected_status = 204 if operation == "inline-row" else 302
        assert result.result(timeout=6).status_code == expected_status, "The winning edit must commit normally"
    assert submit("after-edit", first.pk).claim_count == 0, "Reservation must proceed after the edit commits"
    first.refresh_from_db()
    assert first.name == "After ordinary edit", "The later execution must see the committed edit"


@pytest.mark.django_db(transaction=True)
def test_reparent_and_through_creation_refuse_a_locked_destination(protected_relationships):
    """Make standalone writers take the same lock as the delete path."""
    from concurrent.futures import ThreadPoolExecutor
    from django.db import connections
    from powercrud.async_manager import AsyncManager
    from sample.models import Author, Genre, Profile
    from task_coordinator.database_resources import ResourceContention
    from task_coordinator.relationships import RelationshipGuard

    source = Author.objects.create(name="Source parent")
    destination = Author.objects.create(name="Destination parent")
    genre = Genre.objects.create(name="Through endpoint")
    profile = Profile.objects.create(author=source, nickname="Do not move")
    through = Author.genres.through

    def compete():
        """Attempt both relationship mutations independently of the parent owner."""
        try:
            with pytest.raises(ResourceContention), transaction.atomic():
                RelationshipGuard(AsyncManager()).protect_changes(profile, foreign_keys={"author": destination})
                profile.author = destination
                profile.save(using="default")
            with pytest.raises(ResourceContention), transaction.atomic():
                row = through(author=destination, genre=genre)
                RelationshipGuard(AsyncManager()).protect_changes(
                    row, foreign_keys={"author": destination, "genre": genre},
                )
                row.save(using="default")
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            RelationshipGuard(AsyncManager()).lock(Author, {destination.pk})
            pool.submit(compete).result(timeout=8)
    profile.refresh_from_db()
    assert profile.author_id == source.pk, "A refused move must preserve the source parent"
    assert not through.objects.filter(author=destination).exists(), "A refused through write must leave no link"


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("action,size", [("add", 2), ("remove", 2), ("replace", 2), ("replace", 501)])
def test_real_bulk_m2m_change_rolls_back_on_parent_contention(protected_relationships, client, action, size):
    """The Authors bulk worker must acquire parent resources before any link mutation."""
    from concurrent.futures import ThreadPoolExecutor
    from multiprocessing import Value
    from queue import Queue
    from django.db import connections
    from django_q.brokers import get_broker
    from django_q.monitor import monitor
    from django_q.signing import SignedPackage
    from django_q.worker import worker
    from powercrud.async_manager import AsyncManager
    from sample.models import Author, Genre
    from task_coordinator.models import AttemptGate, Execution, Resource
    from task_coordinator.relationships import RelationshipGuard

    authors = Author.objects.bulk_create([Author(name=f"M2M author {index}") for index in range(size)])
    old = Genre.objects.create(name="Existing link")
    new = Genre.objects.create(name="Proposed link")
    proposed = old if action == "remove" else new
    chosen = proposed
    originals = [old] * size
    if size > 500:
        from task_coordinator.database_resources import resource_key

        originals = Genre.objects.bulk_create([Genre(name=f"Existing genre {index}") for index in range(size)])
        prefix = AsyncManager().conflict_model_prefix
        chosen = max([new, *originals], key=lambda genre: resource_key(prefix, "sample.genre", genre.pk))
    Author.genres.through.objects.bulk_create([
        Author.genres.through(author=author, genre=genre) for author, genre in zip(authors, originals)
    ])
    client.post(reverse("sample:author-bulk-edit"), {
        "bulk_submit": "1", "selected_ids[]": [author.pk for author in authors],
        "fields_to_update": ["genres"], "genres_action": action, "genres": [proposed.pk],
    }, HTTP_HX_REQUEST="true")
    execution = Execution.objects.get()
    broker = get_broker()
    receipt, package = broker.dequeue()[0]

    def deliver():
        """Drive q2 while the competing parent connection holds its lock."""
        try:
            task = SignedPackage.loads(package)
            task["ack_id"] = receipt
            incoming, outgoing = Queue(), Queue()
            incoming.put(task)
            incoming.put("STOP")
            worker(incoming, outgoing, Value("d", 0))
            outgoing.put("STOP")
            monitor(outgoing, broker)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            RelationshipGuard(AsyncManager()).lock(Genre, {chosen.pk})
            pool.submit(deliver).result(timeout=8)
    execution.refresh_from_db()
    assert execution.evidence["outcome"]["status"] == "failed", "Contended M2M writes must report failure"
    assert execution.claim_count == 1, "The conflict must finish without retry"
    assert AttemptGate.objects.get(pk=execution.current_attempt).committed_at is None, "The failed write must leave no marker"
    assert set(Author.genres.through.objects.values_list("author_id", "genre_id")) == {
        (author.pk, genre.pk) for author, genre in zip(authors, originals)
    }, "The entire batch must preserve its original links"
    assert not Resource.objects.filter(execution_id=execution.pk).exists(), "The rolled-back batch must release its ownership"


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("scenario", ["old", "new", "busy", "reparent", "stop_preparing", "stop_writing"])
def test_bulk_foreign_key_preparation_guards_writes(protected_relationships, client, monkeypatch, scenario):
    """Exercise the real worker against overlapping FK writes and Stop."""
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import nullcontext
    from datetime import date
    from multiprocessing import Value
    from queue import Queue
    from types import SimpleNamespace

    from django.db import connections
    from django_q.brokers import get_broker
    from django_q.monitor import monitor
    from django_q.signing import SignedPackage
    from django_q.worker import worker
    from sample.models import Author, Book
    from sample.views import BookCRUDView
    from sample.async_manager import SampleAsyncManager
    from task_coordinator.models import AttemptGate, Execution, Resource
    from task_coordinator.relationships import RelationshipGuard

    monkeypatch.setattr("sample.models.time", SimpleNamespace(sleep=lambda _: None))
    monkeypatch.setattr(BookCRUDView, "bulk_update_persistence_backend_path", None)
    old, new, competing = Author.objects.bulk_create([Author(name=name) for name in ("Old", "New", "Competing")])
    books = Book.objects.bulk_create([
        Book(author=old, title=f"Book {i}", isbn=f"{i:013}", pages=100, published_date=date(2020, 1, 1))
        for i in range(2)
    ])
    client.post(reverse("sample:bigbook-bulk-edit"), {
        "bulk_submit": "1", "selected_ids[]": [book.pk for book in books],
        "fields_to_update": ["author"], "author": new.pk,
    }, HTTP_HX_REQUEST="true")
    execution = Execution.objects.get()
    broker = get_broker()
    [(receipt, package)] = broker.dequeue()
    manager = SampleAsyncManager()

    def intervene():
        """Commit the competing change independently of the guarded write."""
        try:
            if scenario == "reparent":
                Book.objects.filter(pk=books[0].pk).update(author=competing)
            else:
                identity = manager.get_task_identity(execution.task_key)
                attempt = Execution.objects.get(pk=execution.pk).current_attempt
                assert manager.request_task_stop(identity, execution.pk, attempt) == "accepted", "Stop must win before commit"
        finally:
            connections.close_all()

    rows, save = RelationshipGuard.rows, Book.save

    def before_row_lock(guard, queryset):
        """Intervene after FK discovery and before the locked reread."""
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(intervene).result(timeout=5)
        return rows(guard, queryset)

    def after_save(book, *args, **kwargs):
        """Request Stop after the first write has happened."""
        result = save(book, *args, **kwargs)
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(intervene).result(timeout=5)
        return result

    if scenario in {"reparent", "stop_preparing"}:
        monkeypatch.setattr(RelationshipGuard, "rows", before_row_lock)
    if scenario == "stop_writing":
        monkeypatch.setattr(Book, "save", after_save)

    def deliver():
        """Deliver the queued edit through q2 and persist its result."""
        try:
            incoming, outgoing = Queue(), Queue()
            incoming.put({**SignedPackage.loads(package), "ack_id": receipt})
            incoming.put("STOP")
            worker(incoming, outgoing, Value("d", 0))
            outgoing.put("STOP")
            monitor(outgoing, broker)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic() if scenario in {"old", "new", "busy"} else nullcontext():
            if scenario in {"old", "new"}:
                RelationshipGuard(manager).lock(Author, {old.pk if scenario == "old" else new.pk})
            elif scenario == "busy":
                Book.objects.select_for_update().get(pk=books[0].pk)
            pool.submit(deliver).result(timeout=12)

    from sample.models import AsyncTaskRecord

    status = AsyncTaskRecord.objects.get(task_name=execution.task_key).status
    expected = "stopped" if scenario.startswith("stop") else "failed"
    assert status == expected, "The dashboard must distinguish Stop from a conflict"
    owners = list(Book.objects.order_by("pk").values_list("author_id", flat=True))
    assert owners == [competing.pk if scenario == "reparent" else old.pk, old.pk], "Only competing commits may persist"
    execution.refresh_from_db()
    assert AttemptGate.objects.get(pk=execution.current_attempt).committed_at is None, "Failed FK edits must not commit"
    assert not Resource.objects.filter(execution_id=execution.pk).exists(), "The worker must release its resources"


@pytest.mark.django_db(transaction=True)
def test_fk_batch_protects_old_parent_when_clearing_nullable_field(protected_relationships):
    """Clearing a nullable FK still requires protection of its existing target."""
    from sample.async_manager import SampleAsyncManager
    from sample.models import Author, Genre, Profile
    from task_coordinator.relationships import RelationshipGuard

    parent = Genre.objects.create(name="Original")
    author = Author.objects.create(name="Author")
    profile = Profile.objects.create(author=author, nickname="Profile", favorite_genre=parent)
    guard = RelationshipGuard(SampleAsyncManager())
    with transaction.atomic():
        guard.lock(Profile, {profile.pk})
        assert guard.protect_foreign_keys_batch(
            Profile, [profile], {"favorite_genre": None}, checkpoint=lambda: None,
        ), "A declared nullable FK must use batch preparation"
        Profile.objects.filter(pk=profile.pk).update(favorite_genre=None)
    profile.refresh_from_db()
    assert profile.favorite_genre_id is None, "The cleared value must persist"
