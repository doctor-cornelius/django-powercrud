"""Prove PowerCRUD relationship writes participate in database coordination."""

import pytest
from django.db import connection, transaction
from django.urls import reverse


@pytest.fixture
def protected_relationships(settings, monkeypatch, client, record_property):
    """Enable the normal PowerCRUD factory and the sample relationship graph."""
    from django.apps import apps
    from django.db.backends.postgresql.psycopg_any import IsolationLevel
    from powercrud.task_coordinator.models import CoordinationLock

    if connection.vendor != "postgresql":
        pytest.skip("Database coordination requires PostgreSQL")
    record_property("postgresql_version", connection.pg_version)
    record_property("database_driver", f"{connection.Database.__name__} {connection.Database.__version__}")
    monkeypatch.setitem(connection.settings_dict, "OPTIONS", {"isolation_level": IsolationLevel.READ_COMMITTED})
    assert not apps.is_installed("powercrud.task_coordinator.write_guard"), "Replacement coverage must run with WriteGuard absent"
    with connection.cursor() as cursor:
        cursor.execute("SHOW transaction_isolation")
        isolation, = cursor.fetchone()
    assert isolation == "read committed", "Replacement coverage requires PostgreSQL Read Committed"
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
@pytest.mark.parametrize("scenario", ["late_pk", "alias", "stop", "stop_before_write", "stop_next_batch", "rollback"])
def test_scalar_source_lock_reuse(protected_relationships, client, monkeypatch, scenario):
    """Prove exact source coverage and preserve the guarded scalar failure paths."""
    from concurrent.futures import ThreadPoolExecutor
    from datetime import date
    from multiprocessing import Value
    from queue import Queue
    from types import SimpleNamespace

    from django.db import connections, router
    from django_q.brokers import get_broker
    from django_q.monitor import monitor
    from django_q.signing import SignedPackage
    from django_q.worker import worker
    from powercrud.mixins.bulk_mixin.operation_mixin import OperationMixin
    from sample.models import Author, Book
    from sample.views import BookCRUDView
    from powercrud.task_coordinator.context import get_current_task
    from powercrud.task_coordinator.database_execution import request_stop
    from powercrud.task_coordinator.models import AttemptGate, Execution
    from powercrud.task_coordinator.relationships import RelationshipGuard

    monkeypatch.setattr("sample.models.time", SimpleNamespace(sleep=lambda _: None))
    monkeypatch.setattr(BookCRUDView, "bulk_update_persistence_backend_path", None)
    author = Author.objects.create(name="Scalar batch")
    size = 501 if scenario == "stop_next_batch" else 2
    books = Book.objects.bulk_create([
        Book(author=author, title=str(index), isbn=f"{index:013}", published_date=date(2020, 1, 1),
             pages=99 if index == 2 and scenario == "late_pk" else 100)
        for index in range(1, size + 1)
    ])
    first, second = books[:2]
    ids = [book.pk for book in books]
    response = client.post(reverse("sample:bigbook-bulk-edit"), {
        "bulk_submit": "1", "selected_ids[]": ids, "fields_to_update": ["pages"], "pages": 250,
    }, HTTP_HX_REQUEST="true")
    assert response.status_code == 200, "The bulk edit must queue"
    execution = Execution.objects.get()
    fallback = []
    reached = []
    routed = []
    protect_changes, check_route = RelationshipGuard.protect_changes, RelationshipGuard.check_route
    selected_ids, perform = OperationMixin._get_bulk_update_selected_ids, OperationMixin._perform_bulk_update
    write_route, save = router.db_for_write, Book.save

    def independent(operation):
        """Commit the intervention on a separate connection."""
        def run():
            """Keep the helper connection out of the worker."""
            try:
                return operation()
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(run).result(timeout=5)

    def record_fallback(guard, instance, **kwargs):
        """Record rows explicitly protected by the per-row path."""
        fallback.append(instance.pk)
        return protect_changes(guard, instance, **kwargs)

    def select_then_expand(mixin, queryset):
        """Make the second row enter the filtered queryset after initial selection."""
        selected = selected_ids(mixin, queryset)
        if not reached:
            reached.append(selected)
            independent(lambda: Book.objects.filter(pk=second.pk).update(pages=100))
        return selected

    def stop_while_preparing(guard, model, *, instance=None):
        """Request Stop at the retained per-instance alias check."""
        check_route(guard, model, instance=instance)
        if instance is not None:
            routed.append(instance.pk)
        stop_at = first if scenario == "stop" else second
        if instance is not None and instance.pk == stop_at.pk and not reached:
            reached.append(instance.pk)
            attempt = get_current_task().lease.attempt
            assert independent(lambda: request_stop("default", execution.pk, attempt)) == "accepted", "Stop must commit"

    def fail_later_save(book, *args, **kwargs):
        """Fail the second save after the first row has been written."""
        if book.pk == second.pk:
            assert reached == [first.pk], "The first row must have been written before failure"
            raise RuntimeError("Later scalar save failed")
        result = save(book, *args, **kwargs)
        reached.append(book.pk)
        return result

    monkeypatch.setattr(RelationshipGuard, "protect_changes", record_fallback)
    if scenario == "late_pk":
        monkeypatch.setattr(OperationMixin, "_get_bulk_update_selected_ids", select_then_expand)
        monkeypatch.setattr(OperationMixin, "_perform_bulk_update", lambda mixin, queryset, *args, **kwargs:
                            perform(mixin, queryset.filter(pages=100), *args, **kwargs))
    elif scenario == "alias":
        monkeypatch.setattr(router, "db_for_write", lambda model, **hints:
                            "wrong" if isinstance(hints.get("instance"), Book) else write_route(model, **hints))
    elif scenario.startswith("stop"):
        monkeypatch.setattr(RelationshipGuard, "check_route", stop_while_preparing)
    else:
        monkeypatch.setattr(Book, "save", fail_later_save)

    broker = get_broker()
    [(receipt, package)] = broker.dequeue()
    incoming, outgoing = Queue(), Queue()
    incoming.put({**SignedPackage.loads(package), "ack_id": receipt})
    incoming.put("STOP")
    worker(incoming, outgoing, Value("d", 0))
    outgoing.put("STOP")
    monitor(outgoing, broker)
    execution.refresh_from_db()
    committed = AttemptGate.objects.get(pk=execution.current_attempt).committed_at
    pages = list(Book.objects.order_by("pk").values_list("pages", flat=True))
    if scenario == "late_pk":
        assert reached == [(first.pk,)], "Only the first PK must be in the initial lock set"
        assert fallback == [second.pk], "Only the late source needs per-row protection"
        assert committed and pages == [250, 250], "Both guarded updates must commit"
    else:
        assert committed is None and pages == [100] * size, "The complete scalar batch must roll back"
        if scenario == "stop":
            assert reached == [first.pk], "Stop was requested at the first preparation checkpoint"
        elif scenario.startswith("stop"):
            assert reached == [second.pk], "Stop must arrive after the first preparation check"
            assert routed == ids, "Preparation must reach the next batch boundary or the first write check"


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
@pytest.mark.parametrize("fail_later_batch", [False, True])
def test_protected_delete_batches_exact_links(protected_relationships, client, fail_later_batch):
    """Exercise actual Collector batches, signals and transaction rollback."""
    from datetime import date

    from django.db.models.signals import post_delete, pre_delete
    from sample.models import Author, Book, Genre

    selected = Author.objects.create(name="Selected")
    retained = Author.objects.create(name="Retained")
    book, other = Book.objects.bulk_create([
        Book(author=author, title=author.name, isbn=str(index), published_date=date.today(), pages=20)
        for index, author in enumerate((selected, retained))
    ])
    book_id, other_id = book.pk, other.pk
    genres = Genre.objects.bulk_create([Genre(name=f"Genre {n}") for n in range(501)])
    through = Book.genres.through
    through.objects.bulk_create([
        *(through(book=book, genre=genre) for genre in genres),
        through(book=other, genre=genres[0]),
    ])
    original = set(through.objects.values_list("pk", "book_id", "genre_id"))
    batches = []
    events = []

    def before(sender, instance, using, **kwargs):
        """Observe the selected Book before its cascade."""
        events.append(("pre", instance.pk, using))

    def after(sender, instance, using, **kwargs):
        """Observe the selected Book after its cascade."""
        events.append(("post", instance.pk, using))

    def observe(execute, sql, params, many, context):
        """Fail on the second link DELETE after the first has executed."""
        if sql.startswith("DELETE") and through._meta.db_table in sql:
            assert '"book_id"' in sql and '"id"' in sql, "The mutation must retain the parent predicate and verified IDs"
            batches.append(len(params))
            if fail_later_batch and len(batches) == 2:
                assert through.objects.filter(book_id=book_id).count() == 1, "The first batch must have executed"
                raise RuntimeError("Injected later batch failure")
        return execute(sql, params, many, context)

    pre_delete.connect(before, sender=Book)
    post_delete.connect(after, sender=Book)
    try:
        with connection.execute_wrapper(observe):
            url = reverse("sample:author-delete", args=[selected.pk])
            if fail_later_batch:
                with pytest.raises(RuntimeError, match="Injected later batch failure"):
                    client.post(url)
            else:
                response = client.post(url)
                assert response.status_code == 302, "The protected delete must succeed"
    finally:
        pre_delete.disconnect(before, sender=Book)
        post_delete.disconnect(after, sender=Book)

    assert batches == [501, 2], "Both bounded statements must count the original parent bind"
    expected = original if fail_later_batch else {row for row in original if row[1] == other_id}
    assert set(through.objects.values_list("pk", "book_id", "genre_id")) == expected, "Exactly the expected links must survive"
    expected_books = {book_id, other_id} if fail_later_batch else {other_id}
    assert set(Book.objects.values_list("pk", flat=True)) == expected_books, "Exactly the expected Books must survive"
    expected_events = [("pre", book_id, "default")]
    if not fail_later_batch:
        expected_events.append(("post", book_id, "default"))
    assert events == expected_events, "Only the selected Book may emit Collector signals in order"


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("relation", ["author", "favorite_genre", "book"])
def test_protected_delete_respects_pre_delete_reassignment(protected_relationships, client, relation):
    """Keep deferred operations scoped to rows still matching after pre_delete."""
    from datetime import date

    from django.db.models.signals import pre_delete
    from sample.models import Author, Book, Genre, Profile

    author, other_author = Author.objects.bulk_create([Author(name="First"), Author(name="Second")])
    genre, other_genre = Genre.objects.bulk_create([Genre(name="First"), Genre(name="Second")])
    book, other_book = Book.objects.bulk_create([
        Book(author=owner, title=owner.name, isbn=str(index), published_date=date.today(), pages=20)
        for index, owner in enumerate((author, other_author))
    ])
    profile = Profile.objects.create(author=author, nickname="Protected", favorite_genre=genre)
    link = Book.genres.through.objects.create(book=book, genre=genre)
    parent, replacement, child, route = {
        "author": (author, other_author, profile, "sample:author-delete"),
        "favorite_genre": (genre, other_genre, profile, "sample:genre-delete"),
        "book": (book, other_book, link, "sample:bigbook-delete"),
    }[relation]

    def reassign(sender, instance, using, **kwargs):
        """Move the verified child away before the deferred statement runs."""
        type(child).objects.using(using).filter(pk=child.pk).update(**{relation: replacement.pk})

    pre_delete.connect(reassign, sender=type(parent))
    try:
        response = client.post(reverse(route, args=[parent.pk]))
    finally:
        pre_delete.disconnect(reassign, sender=type(parent))
    assert response.status_code == 302, "The protected delete must succeed"
    child.refresh_from_db()
    assert getattr(child, f"{relation}_id") == replacement.pk, "The reassigned child must survive with its new parent"


@pytest.mark.django_db(transaction=True)
def test_protected_delete_budgets_two_relationship_predicates(protected_relationships, monkeypatch):
    """Budget both FK predicates while preserving the verified union across batches."""
    from django.db import models
    from django.test.utils import isolate_apps
    from powercrud.async_manager import AsyncManager
    from sample.models import Book
    from powercrud.task_coordinator.relationships import RelationshipGuard, _GuardedCollector

    with isolate_apps():
        class LinkedBooks(models.Model):
            """Represent a child that the Collector can reach through either parent field."""

            first = models.ForeignKey(Book, models.CASCADE, related_name="+")
            second = models.ForeignKey(Book, models.CASCADE, related_name="+")

            class Meta:
                app_label = "sample"

        fields = [LinkedBooks._meta.get_field(name) for name in ("first", "second")]
        parents = [Book(pk=pk) for pk in range(1, 1001)]
        collector = _GuardedCollector(using="default")
        sources = collector.get_del_batches(parents, fields)
        assert [len(batch) for batch in sources] == [500, 500], "Each pair of IN lists must fit the source budget"
        querysets = [collector.related_objects(LinkedBooks, fields, batch) for batch in sources]
        ids = set(range(1, 502))
        guard = RelationshipGuard(AsyncManager())
        monkeypatch.setattr(type(querysets[0]), "values_list", lambda *args, **kwargs: ids)
        batches = list(guard._verified_batches(querysets, {LinkedBooks: ids}, fixed_binds=1))
        bind_counts = [len(batch.query.get_compiler(using="default").as_sql()[1]) for batch in batches]
        assert bind_counts == [1500, 1001] * 2, "Each mutation must retain its source predicate and fit the total budget"


@pytest.mark.django_db(transaction=True)
def test_protected_two_fk_delete_preserves_verified_union(settings):
    """A signal can move a verified row between selected source batches."""
    from django.db import models
    from django.db.models.signals import pre_delete
    from django.test.utils import isolate_apps
    from powercrud.async_manager import AsyncManager
    from powercrud.task_coordinator.models import CoordinationLock
    from powercrud.task_coordinator.relationships import RelationshipGuard

    if connection.vendor == "postgresql":
        from django.db.backends.postgresql.psycopg_any import IsolationLevel

        connection.settings_dict["OPTIONS"]["isolation_level"] = IsolationLevel.READ_COMMITTED
    elif settings.SETTINGS_MODULE != "tests.settings_sqlserver":
        pytest.skip("Requires the PostgreSQL or SQL Server acceptance database")
    settings.TASK_COORDINATOR_DATABASE_ALIAS = "default"
    CoordinationLock.objects.get_or_create(pk=1)

    with isolate_apps("sample"):
        class DeleteParent(models.Model):
            """Parent selected for a guarded bulk delete."""

            class Meta:
                app_label = "sample"

        class DeleteChild(models.Model):
            """A child with two routes to the same parent model."""

            first = models.ForeignKey(DeleteParent, models.CASCADE, related_name="+")
            second = models.ForeignKey(DeleteParent, models.CASCADE, related_name="+")

            class Meta:
                app_label = "sample"

        with connection.schema_editor() as editor:
            editor.create_model(DeleteParent)
            editor.create_model(DeleteChild)
        try:
            for _ in range(1001):
                DeleteParent.objects.create()
            *selected, retained = DeleteParent.objects.order_by("pk").values_list("pk", flat=True)
            moved = DeleteChild.objects.create(first_id=selected[0], second_id=retained)
            kept = DeleteChild.objects.create(first_id=retained, second_id=retained)

            def reassign(sender, instance, using, **kwargs):
                """Move the child into the other selected source batch."""
                if instance.pk == selected[0]:
                    DeleteChild.objects.using(using).filter(pk=moved.pk).update(first_id=selected[-1])

            guard = RelationshipGuard(AsyncManager())
            guard.fields = [DeleteChild._meta.get_field(name) for name in ("first", "second")]
            pre_delete.connect(reassign, sender=DeleteParent)
            try:
                with transaction.atomic():
                    assert guard.delete(DeleteParent, selected) == 1000, "All selected parents must be deleted"
            finally:
                pre_delete.disconnect(reassign, sender=DeleteParent)
            assert list(DeleteParent.objects.values_list("pk", flat=True)) == [retained], "The unselected parent must survive"
            assert list(DeleteChild.objects.values_list("pk", flat=True)) == [kept.pk], "Only the unrelated child may survive"
        finally:
            with connection.schema_editor() as editor:
                editor.delete_model(DeleteChild)
                editor.delete_model(DeleteParent)


@pytest.mark.django_db(transaction=True)
def test_protected_delete_refuses_owned_child_and_undeclared_targets(protected_relationships, settings, client):
    """Keep the real POST from mutating any row when protection cannot be established."""
    from datetime import date
    from django.utils import timezone
    from powercrud.async_manager import AsyncManager
    from sample.models import Author, Book
    from powercrud.task_coordinator.database_execution import prepare_execution, request_stop
    from powercrud.task_coordinator.database_resources import resource_key
    from powercrud.task_coordinator.types import ExecutionRef, TaskIdentity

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
    from powercrud.task_coordinator.relationships import RelationshipGuard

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
    from powercrud.task_coordinator.models import AttemptGate, Execution, Resource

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
@pytest.mark.parametrize("cache_fault", ["evicted", "stale_done"])
def test_database_authors_stop_uses_durable_state(protected_relationships, client, monkeypatch, outcome, cache_fault):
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
    from powercrud.task_coordinator.models import AttemptGate, Execution, Resource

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
            progress_key = f"{manager.progress_prefix}{execution.task_key}"
            if cache_fault == "evicted":
                manager.cache.delete(progress_key)
            else:
                manager.cache.set(progress_key, (execution.pk, manager.STATUSES.SUCCESS))
            before_poll = Execution.objects.values_list("state", "evidence").get(pk=execution.pk)
            running = client.get(url, {"task_name": execution.task_key}).json()
            assert running["status"] == "in_progress" and running["progress"] is None, "Display cache must not determine lifecycle"
            assert Execution.objects.values_list("state", "evidence").get(pk=execution.pk) == before_poll, "Polling must leave lifecycle state unchanged"
            payload = {"action": "request_stop", "task_name": execution.task_key}
            stale = client.post(url, {**payload, **queued["stop_target"], "attempt": ""}).json()
            assert stale["stop_disposition"] == "stale", "A stale queued target must lose to first claim"
            stopped = client.post(url, {**payload, **running["stop_target"]}).json()
            assert stopped["stop_disposition"] == "accepted", "Stop must proceed while the writer holds its gate"
            assert stopped["lifecycle_status"] == "stop_requested", "The UI must wait for transaction evidence"
        finally:
            proceed.set()
        completed.result(timeout=12)
    if cache_fault == "stale_done":
        manager.cache.set(progress_key, (execution.pk, "updating: 1/2"))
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
    from powercrud.task_coordinator.database_execution import prepare_execution
    from powercrud.task_coordinator.database_resources import ResourceContention, resource_key
    from powercrud.task_coordinator.types import ExecutionRef, TaskIdentity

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
    from powercrud.task_coordinator.database_resources import ResourceContention
    from powercrud.task_coordinator.relationships import RelationshipGuard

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
    from powercrud.task_coordinator.models import AttemptGate, Execution, Resource
    from powercrud.task_coordinator.relationships import RelationshipGuard

    authors = Author.objects.bulk_create([Author(name=f"M2M author {index}") for index in range(size)])
    old = Genre.objects.create(name="Existing link")
    new = Genre.objects.create(name="Proposed link")
    proposed = old if action == "remove" else new
    chosen = proposed
    originals = [old] * size
    if size > 500:
        from powercrud.task_coordinator.database_resources import resource_key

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
@pytest.mark.parametrize("mixed", [False, True], ids=["fk", "mixed"])
@pytest.mark.parametrize("scenario", ["old", "new", "busy", "reparent", "stop_preparing", "stop_writing", "alias", "rollback"])
def test_bulk_foreign_key_preparation_guards_writes(protected_relationships, client, monkeypatch, scenario, mixed):
    """Exercise the real worker against overlapping FK and mixed writes and Stop."""
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import nullcontext
    from datetime import date
    from multiprocessing import Value
    from queue import Queue
    from types import SimpleNamespace

    from django.db import connections, router
    from django_q.brokers import get_broker
    from django_q.monitor import monitor
    from django_q.signing import SignedPackage
    from django_q.worker import worker
    from sample.models import Author, Book, Genre
    from sample.views import BookCRUDView
    from sample.async_manager import SampleAsyncManager
    from powercrud.task_coordinator.models import AttemptGate, Execution, Resource
    from powercrud.task_coordinator.relationships import RelationshipGuard

    monkeypatch.setattr("sample.models.time", SimpleNamespace(sleep=lambda _: None))
    monkeypatch.setattr(BookCRUDView, "bulk_update_persistence_backend_path", None)
    old, new, competing = Author.objects.bulk_create([Author(name=name) for name in ("Old", "New", "Competing")])
    books = Book.objects.bulk_create([
        Book(author=old, title=f"Book {i}", isbn=f"{i:013}", pages=100, published_date=date(2020, 1, 1))
        for i in range(2)
    ])
    fields = {"fields_to_update": ["author"], "author": new.pk}
    if mixed:
        original_genre = Genre.objects.create(name="Original")
        target_genre = Genre.objects.create(name="Replacement")
        for book in books:
            book.genres.add(original_genre)
        fields.update(fields_to_update=["author", "genres"], genres_action="replace", genres=[target_genre.pk])
    client.post(reverse("sample:bigbook-bulk-edit"), {
        "bulk_submit": "1", "selected_ids[]": [book.pk for book in books],
        **fields,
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
    completed_first_write = []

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
    elif scenario == "alias":
        route = router.db_for_write
        monkeypatch.setattr(router, "db_for_write", lambda model, **hints:
                            "wrong" if isinstance(hints.get("instance"), Book) else route(model, **hints))
    elif scenario == "rollback":
        def fail_second_save(book, *args, **kwargs):
            """Fail after the first row and its through updates."""
            if book.pk == books[1].pk:
                if mixed:
                    completed_first_write.extend(books[0].genres.values_list("pk", flat=True))
                raise RuntimeError("Second relationship save failed")
            return save(book, *args, **kwargs)

        monkeypatch.setattr(Book, "save", fail_second_save)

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

    if mixed and scenario == "rollback":
        assert completed_first_write == [target_genre.pk], "First through update must precede failure"
    if mixed:
        assert all(
            list(book.genres.values_list("pk", flat=True)) == [original_genre.pk] for book in books
        ), "Failed mixed edits must preserve the original through links"


@pytest.mark.django_db(transaction=True)
def test_fk_batch_protects_old_parent_when_clearing_nullable_field(protected_relationships):
    """Clearing a nullable FK still requires protection of its existing target."""
    from sample.async_manager import SampleAsyncManager
    from sample.models import Author, Genre, Profile
    from powercrud.task_coordinator.relationships import RelationshipGuard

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


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("scenario", ["union", "stop-between-chunks", "later-target-conflict"])
def test_mixed_batch_combines_targets_after_chunked_discovery(protected_relationships, scenario):
    """Collect both relationship shapes once and observe Stop between source chunks."""
    from datetime import date

    from sample.async_manager import SampleAsyncManager
    from sample.models import Author, Book, Genre
    from powercrud.task_coordinator.database_execution import StopRequested
    from powercrud.task_coordinator.database_resources import ResourceContention
    from powercrud.task_coordinator.relationships import RelationshipGuard

    old, new = Author.objects.bulk_create([Author(name=name) for name in ("Old", "New")])
    existing, proposed = Genre.objects.bulk_create([Genre(name=name) for name in ("Existing", "Proposed")])
    books = Book.objects.bulk_create([
        Book(author=old, title=str(i), isbn=f"{i:013}", pages=100, published_date=date(2020, 1, 1))
        for i in range(501)
    ])
    for book in (books[0], books[-1]):
        book.genres.add(existing, proposed)
    proposed_ids = [proposed.pk]
    if scenario == "later-target-conflict":
        proposed_ids.extend(genre.pk for genre in Genre.objects.bulk_create([Genre(name=f"Fanout {i}") for i in range(500)]))
    protected = []
    checks = 0

    def checkpoint():
        """Interrupt the second FK source chunk when requested."""
        nonlocal checks
        checks += 1
        if scenario == "stop-between-chunks" and checks == 2:
            raise StopRequested("between source chunks")

    def protect(label, ids):
        """Record the order and deduplicated target sets."""
        protected.append((label, set(ids)))
        if scenario == "later-target-conflict" and len(protected) == 3:
            raise ResourceContention("later target chunk")

    guard = RelationshipGuard(SampleAsyncManager(), protect=protect)
    with transaction.atomic():
        if scenario == "stop-between-chunks":
            with pytest.raises(StopRequested, match="between source chunks"):
                guard.protect_foreign_keys_batch(
                    Book, books, {"author": new.pk}, many_to_many={"genres": proposed_ids},
                    checkpoint=checkpoint,
                )
            assert not protected, "Stop during discovery must precede target protection"
        elif scenario == "later-target-conflict":
            with pytest.raises(ResourceContention, match="later target chunk"):
                guard.protect_foreign_keys_batch(
                    Book, books, {"author": new.pk}, many_to_many={"genres": proposed_ids},
                    checkpoint=checkpoint,
                )
            assert [len(ids) for _, ids in protected] == [2, 500, 2], "The later chunk must abort the whole preparation"
        else:
            assert guard.protect_foreign_keys_batch(
                Book, books, {"author": new.pk}, many_to_many={"genres": proposed_ids},
                checkpoint=checkpoint,
            ), "Supported FK and M2M changes must use the combined path"
            assert protected == [
                ("sample.author", {old.pk, new.pk}),
                ("sample.genre", {existing.pk, proposed.pk}),
            ], "The union must include old, existing and proposed targets in model order"


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("held_key", "keys", "expected_queries"),
    [
        ("a", "abcdef", 1),
        ("c", "abcdef", 2),
        ("f", "abcdef", 3),
        (None, "abcdef", 3),
        (None, "", 0),
    ],
    ids=["first", "middle", "last", "unheld", "empty"],
)
def test_bulk_launch_preflight_respects_resource_bind_budget(monkeypatch, held_key, keys, expected_queries):
    """Bound the launch query, including the EXISTS projection, and short-circuit."""
    from powercrud.mixins.async_mixin import _has_held_bulk_resources
    from powercrud.task_coordinator import database_resources
    from powercrud.task_coordinator.models import Resource

    monkeypatch.setattr(database_resources, "RESOURCE_STATEMENT_BINDS", 3)
    Resource.objects.bulk_create([
        Resource(pk=key, execution_id="held" if key == held_key else None) for key in keys
    ])
    binds = []

    def record(execute, sql, params, many, context):
        """Capture the actual parameter count before execution."""
        binds.append(len(params))
        return execute(sql, params, many, context)

    with connection.execute_wrapper(record):
        assert _has_held_bulk_resources("default", reversed(keys)) is (held_key is not None), "Any held key must block launch"
    assert binds == [3] * expected_queries, "Only chunks up to the first hit should be queried within budget"
