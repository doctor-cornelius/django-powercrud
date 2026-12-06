"""Measure preparation through the real q2 worker on PostgreSQL."""

from collections import Counter
from contextlib import ExitStack
from multiprocessing import Value
from os import environ
from queue import Queue
from statistics import median
from time import perf_counter
from unittest.mock import patch

import pytest
from django.db import connection
from django.urls import reverse


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(environ.get("POWERCRUD_MEASURE_PREPARATION") != "1", reason="Opt-in q2 performance run")
@pytest.mark.parametrize("size,database", [(10, True), (200, True), (990, True), (990, False)])
def test_bulk_preparation_cost(client, settings, monkeypatch, size, database):
    """Measure three equivalent Authors edits, including the first save."""
    from django.db.backends.postgresql.psycopg_any import IsolationLevel
    from django_q.brokers import get_broker
    from django_q.monitor import monitor
    from django_q.signing import SignedPackage
    from django_q.worker import worker
    from sample.models import Author, Genre
    from task_coordinator.models import CoordinationLock
    from task_coordinator.relationships import RelationshipGuard
    from task_coordinator import write_protection

    if connection.vendor != "postgresql":
        pytest.skip("Preparation measurements require PostgreSQL")
    monkeypatch.setitem(connection.settings_dict, "OPTIONS", {"isolation_level": IsolationLevel.READ_COMMITTED})
    settings.TASK_COORDINATOR_DATABASE_ALIAS = "default" if database else None
    settings.TASK_COORDINATOR_PROTECTED_RELATIONSHIPS = {
        "powercrud": (("sample.Author_genres", "author"), ("sample.Author_genres", "genre")),
    }
    CoordinationLock.objects.get_or_create(pk=1)
    client.post(reverse("sample:demo-login", args=["manager"]))
    initial = Genre.objects.create(name="Original genre")
    target = Genre.objects.create(name="New genre")
    through = Author.genres.through
    authors = Author.objects.bulk_create([Author(name=f"Author {index}") for index in range(size)])
    save = Author.save
    samples = []

    for _ in range(3):
        through.objects.all().delete()
        through.objects.bulk_create([through(author=author, genre=initial) for author in authors[::2]])
        client.post(reverse("sample:author-bulk-edit"), {
            "bulk_submit": "1", "selected_ids[]": [author.pk for author in authors],
            "fields_to_update": ["genres"], "genres_action": "replace", "genres": [target.pk],
        }, HTTP_HX_REQUEST="true")
        broker = get_broker()
        [(receipt, package)] = broker.dequeue()
        task = SignedPackage.loads(package)
        incoming, outgoing = Queue(), Queue()
        incoming.put({**task, "ack_id": receipt})
        incoming.put("STOP")
        counts, timings = Counter(), Counter()
        phase = "other"
        first_save = None

        def measure(name, function):
            """Attribute nested calls to their outer preparation step."""
            def measured(*args, **kwargs):
                """Measure one guarded preparation operation."""
                nonlocal phase
                previous = phase
                started = perf_counter()
                phase = name
                try:
                    return function(*args, **kwargs)
                finally:
                    phase = previous
                    if previous != name:
                        timings[name] += perf_counter() - started
            return measured

        def count_sql(execute, sql, params, many, context):
            """Count worker-connection statements before the first completed save."""
            if first_save is None:
                counts[phase] += 1
                if phase == "relationships" and sql.lstrip().upper().startswith("SELECT"):
                    if through._meta.db_table in sql:
                        counts["link_reads"] += 1
            return execute(sql, params, many, context)

        def save_first(author, *args, **kwargs):
            """Record the first processed row with the normal demo delay intact."""
            nonlocal first_save
            result = save(author, *args, **kwargs)
            if first_save is None:
                first_save = perf_counter() - started
            return result

        with ExitStack() as stack:
            for name in ("lock", "protect_changes", "protect_many_to_many_batch"):
                if hasattr(RelationshipGuard, name):
                    stack.enter_context(patch.object(RelationshipGuard, name, measure("relationships", getattr(RelationshipGuard, name))))
            stack.enter_context(patch.object(write_protection, "_guard_resources", measure("write_guard", write_protection._guard_resources)))
            stack.enter_context(patch.object(Author, "save", save_first))
            stack.enter_context(connection.execute_wrapper(count_sql))
            started = perf_counter()
            worker(incoming, outgoing, Value("d", 0))
            elapsed = perf_counter() - started
        outgoing.put("STOP")
        monitor(outgoing, broker)
        assert first_save is not None, "The worker must reach its first write"
        assert target.authors.count() == size, "The worker must commit every link"
        samples.append((
            first_save, elapsed, counts["other"] + counts["relationships"] + counts["write_guard"],
            counts["relationships"], timings["relationships"], counts["write_guard"], timings["write_guard"],
            counts["link_reads"],
        ))
        if database and hasattr(RelationshipGuard, "protect_many_to_many_batch"):
            assert counts["link_reads"] == (size + 499) // 500, "Read existing links once per source batch"
    print(f"PREPARATION size={size} database={database} median={tuple(round(median(column), 4) for column in zip(*samples))}")
