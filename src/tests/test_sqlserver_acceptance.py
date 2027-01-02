"""Manual database acceptance for the SQL Server Compose test project."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date
import re
from types import SimpleNamespace

import pytest
from django.db import DatabaseError, connection, connections, transaction


@pytest.fixture(autouse=True)
def sqlserver_settings(settings):
    """Keep the manual selection off in the regular suites."""
    if settings.SETTINGS_MODULE != "tests.settings_sqlserver":
        pytest.skip("Run with scripts/test_sqlserver.sh")
    from powercrud.task_coordinator.models import CoordinationLock

    settings.TASK_COORDINATOR_DATABASE_ALIAS = "default"
    CoordinationLock.objects.get_or_create(pk=1)


@pytest.mark.django_db(transaction=True)
def test_sqlserver_environment():
    """Report the live server, driver and package versions used for acceptance."""
    from importlib.metadata import version
    from platform import python_version

    import pyodbc

    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT SERVERPROPERTY('ProductVersion'), transaction_isolation_level "
            "FROM sys.dm_exec_sessions WHERE session_id = @@SPID"
        )
        server_version, isolation = cursor.fetchone()
    assert connection.vendor == "microsoft" and isolation == 2, "Acceptance requires SQL Server at Read Committed"
    assert connection.features.has_select_for_update_nowait, "The backend must advertise NOWAIT"
    packages = ", ".join(f"{name} {version(name)}" for name in ("django", "mssql-django", "pyodbc", "django-q2"))
    print(f"SQL Server {server_version}, ODBC {connection.connection.getinfo(pyodbc.SQL_DRIVER_VER)}, "
          f"Python {python_version()}, {packages}")


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("end_session", [False, True])
def test_gate_survives_savepoint_until_writer_exits(end_session):
    """Probe the real lock from an independent session."""
    from threading import Event

    from powercrud.task_coordinator.models import Attempt, AttemptGate, Execution

    execution = Execution.objects.create(id="gate-check", namespace="sqlserver", task_key="gate", state="running", identity={})
    attempt = Attempt.objects.create(id="gate-attempt", execution=execution)
    AttemptGate.objects.create(attempt=attempt)
    ready, release = Event(), Event()
    session_ids = []

    def hold():
        """Acquire inside a savepoint, then hold the outer transaction open."""
        try:
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SELECT @@SPID")
                    session_ids.append(int(cursor.fetchone()[0]))
                with transaction.atomic():
                    AttemptGate.objects.select_for_update(nowait=True).get(pk=attempt.pk)
                ready.set()
                assert release.wait(30), "The gate probe must release the writer"
                transaction.set_rollback(True)
        except DatabaseError:
            if not end_session:
                raise
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        writer = pool.submit(hold)
        try:
            assert ready.wait(10), "The writer must acquire the gate and leave the savepoint"
            with pytest.raises(DatabaseError, match="1222"), transaction.atomic():
                AttemptGate.objects.select_for_update(nowait=True).get(pk=attempt.pk)
            if end_session:
                with connection.cursor() as cursor:
                    cursor.execute(f"KILL {session_ids[0]}")
                with transaction.atomic():
                    AttemptGate.objects.select_for_update(nowait=True).get(pk=attempt.pk)
        finally:
            release.set()
        writer.result(timeout=10)
    with transaction.atomic():
        AttemptGate.objects.select_for_update(nowait=True).get(pk=attempt.pk)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("size", "links"), [(1000, 1500), (1000, 5000), (2500, 5000)])
def test_protected_book_delete_keeps_exact_survivors(settings, monkeypatch, size, links):
    """Measure real SQL Server statements and preserve the unselected data."""
    from powercrud.async_manager import AsyncManager
    from sample.models import Author, Book, Genre
    from powercrud.task_coordinator.database_resources import ResourceContention
    from powercrud.task_coordinator.models import Resource
    from powercrud.task_coordinator.relationships import RelationshipGuard

    settings.TASK_COORDINATOR_PROTECTED_RELATIONSHIPS = {
        "powercrud": (("sample.Book", "author"), ("sample.Book_genres", "book"), ("sample.Book_genres", "genre")),
    }
    monkeypatch.setattr("sample.models.time", SimpleNamespace(sleep=lambda _: None))
    author = Author.objects.create(name="SQL Server delete")
    Book.objects.bulk_create([
        Book(author=author, title=f"Book {index}", isbn=f"{index:013}", published_date=date(2020, 1, 1), pages=100)
        for index in range(size + 1)
    ])
    *selected, retained = Book.objects.order_by("pk").values_list("pk", flat=True)
    Genre.objects.bulk_create([Genre(name=f"Genre {index}") for index in range((links + size - 1) // size)])
    genres = list(Genre.objects.values_list("pk", flat=True))
    through = Book.genres.through
    through.objects.bulk_create([
        *(through(book_id=selected[index % size], genre_id=genres[index // size]) for index in range(links)),
        through(book_id=retained, genre_id=genres[0]),
    ])
    before = set(through.objects.values_list("pk", "book_id", "genre_id"))
    delete_counts = []
    statement_counts = []
    initial_resources = Resource.objects.count()

    def observe(execute, sql, params, many, context):
        """Capture the parameter counts passed to the live backend."""
        count = len(params or ())
        statement_counts.append(count)
        if re.search(r"\bDELETE\s+FROM\b", sql, flags=re.IGNORECASE):
            delete_counts.append(count)
        return execute(sql, params, many, context)

    try:
        with transaction.atomic(), connection.execute_wrapper(observe):
            RelationshipGuard(AsyncManager()).delete(Book, selected)
    except (DatabaseError, ResourceContention) as exc:
        if size <= 1000:
            raise
        assert set(Book.objects.values_list("pk", flat=True)) == set(selected) | {retained}, "Exploratory failure must roll back Books"
        assert set(through.objects.values_list("pk", "book_id", "genre_id")) == before, "Exploratory failure must roll back links"
        print(f"Exploratory delete {size}/{links}: {exc}")
        return
    maximum_delete_binds = max(delete_counts)
    resources = Resource.objects.count() - initial_resources
    print(f"Delete {size}/{links}: {resources} resource rows, maximum statement binds {max(statement_counts)}, "
          f"maximum DELETE binds {maximum_delete_binds}")
    assert maximum_delete_binds <= 2000, "The live DELETE statements must fit the bind budget"
    assert set(Book.objects.values_list("pk", flat=True)) == {retained}, "Only the unselected Book may survive"
    assert set(through.objects.values_list("pk", "book_id", "genre_id")) == {row for row in before if row[1] == retained}, "Only the unselected link may survive"


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("operation", ["mixed", "delete"])
def test_books_bulk_job_completes_through_orm_worker(settings, client, monkeypatch, operation):
    """Run the Books bulk POST and q2 worker and monitor at the selection cap."""
    from multiprocessing import Value
    from queue import Queue

    from django.db.backends.utils import CursorWrapper
    from django.urls import reverse
    from django_q.brokers import get_broker
    from django_q.monitor import monitor
    from django_q.signing import SignedPackage
    from django_q.worker import worker
    from sample.models import AsyncTaskRecord, Author, Book, Genre
    from powercrud.task_coordinator.models import AttemptGate, Execution, Resource

    # The form includes one field per selected Book plus its operation fields.
    settings.DATA_UPLOAD_MAX_NUMBER_FIELDS = 1100
    settings.TASK_COORDINATOR_PROTECTED_RELATIONSHIPS = {
        "powercrud": (
            ("sample.Book", "author"), ("sample.Book_genres", "book"), ("sample.Book_genres", "genre"),
            ("sample.Author_genres", "author"), ("sample.Author_genres", "genre"),
            ("sample.Profile", "author"), ("sample.Profile", "favorite_genre"),
        ),
    }
    monkeypatch.setattr("sample.models.time", SimpleNamespace(sleep=lambda _: None))
    original = Author.objects.create(name="Original author")
    target = Author.objects.create(name="Target author")
    old_genre = Genre.objects.create(name="Old genre")
    other_genre = Genre.objects.create(name="Other old genre")
    target_genre = Genre.objects.create(name="Target genre")
    target.genres.add(target_genre)
    Book.objects.bulk_create([
        Book(author=original, title=f"Book {index}", isbn=f"{index:013}", published_date=date(2020, 1, 1), pages=100)
        for index in range(1001)
    ])
    *selected, retained = Book.objects.order_by("pk").values_list("pk", flat=True)
    through = Book.genres.through
    through.objects.bulk_create([
        *(through(book_id=pk, genre=old_genre) for pk in [*selected, retained]),
        *(through(book_id=pk, genre=other_genre) for pk in selected[:500]),
    ])
    retained_links = set(through.objects.filter(book_id=retained).values_list("pk", "book_id", "genre_id"))
    client.post(reverse("sample:demo-login", args=["manager"]))
    post = {"bulk_submit": "1", "selected_ids[]": selected}
    if operation == "mixed":
        post.update(fields_to_update=["pages", "author", "genres"], pages="250", author=target.pk,
                    genres_action="replace", genres=[target_genre.pk])
    else:
        post["delete_selected"] = "1"

    phase = "launch"
    maximum = {}
    execute_with_wrappers = CursorWrapper._execute_with_wrappers

    def record_binds(cursor, sql, params, many, executor):
        """Measure actual Django SQL parameters, including worker thread queries."""
        count = max(map(len, params), default=0) if many else len(params or ())
        maximum[phase] = max(maximum.get(phase, 0), count)
        return execute_with_wrappers(cursor, sql, params, many, executor)

    with monkeypatch.context() as measurement:
        measurement.setattr(CursorWrapper, "_execute_with_wrappers", record_binds)
        response = client.post(reverse("sample:bigbook-bulk-edit"), post, HTTP_HX_REQUEST="true")
        assert response.status_code == 200, f"The bulk POST must succeed: {response.status_code}"
        assert Execution.objects.exists(), f"The bulk POST must enqueue a job: {response.content[:1000]!r}"
        execution = Execution.objects.get()
        broker = get_broker()
        deliveries = broker.dequeue()
        assert len(deliveries) == 1, f"Expected one real ORM delivery, got {len(deliveries)}"
        receipt, package = deliveries[0]
        task = SignedPackage.loads(package)
        assert task["id"] == execution.pk, "The delivery must match the POST's execution"
        incoming, outgoing = Queue(), Queue()
        incoming.put({**task, "ack_id": receipt})
        incoming.put("STOP")
        phase = "worker"
        worker(incoming, outgoing, Value("d", 0))
        outcome = outgoing.queue[0]
        assert outcome["success"], f"The worker must succeed: {outcome['result']!r}"
        outgoing.put("STOP")
        phase = "completion"
        monitor(outgoing, broker)
    print(f"Books bulk {operation} at 1000: maximum binds by phase {maximum}")

    execution.refresh_from_db()
    assert execution.evidence["outcome"]["status"] == "success", f"The durable outcome must be Success: {execution.evidence}"
    assert AttemptGate.objects.get(pk=execution.current_attempt).committed_at, "The job must retain commit evidence"
    assert AsyncTaskRecord.objects.get(task_name=execution.task_key).status == AsyncTaskRecord.STATUS.SUCCESS, "Job history must show Success"
    assert not Resource.objects.filter(execution_id=execution.pk).exists(), "The completed job must release every reservation"
    assert not broker.get_connection().filter(pk=receipt).exists(), "The monitor must acknowledge the ORM receipt"
    untouched = Book.objects.get(pk=retained)
    assert (untouched.pages, untouched.author_id) == (100, original.pk), "The unselected Book must be untouched"
    remaining_links = set(through.objects.values_list("pk", "book_id", "genre_id"))
    if operation == "mixed":
        expected = {(pk, 250, target.pk) for pk in selected} | {(retained, 100, original.pk)}
        assert set(Book.objects.values_list("pk", "pages", "author_id")) == expected, "Every selected Book must receive the scalar and FK changes"
        assert {(book, genre) for _, book, genre in remaining_links} == {
            *((pk, target_genre.pk) for pk in selected), (retained, old_genre.pk),
        }, "Every selected Book must receive the M2M replacement"
        assert {row for row in remaining_links if row[1] == retained} == retained_links, "The original unselected link must survive"
    else:
        assert set(Book.objects.values_list("pk", flat=True)) == {retained}, "Exactly the unselected Book must survive"
        assert remaining_links == retained_links, "Exactly the unselected link must survive"
