"""Opt-in measurement through the normal PowerCRUD POST and q2 worker."""

import json
import os
from sys import _getframe
from collections import Counter
from datetime import date
from importlib.metadata import version
from multiprocessing import Value
from pathlib import Path
from queue import Queue
from time import perf_counter
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.db import connection
from django.urls import reverse


def worker_sql_source(sql):
    """Classify a worker statement by its innermost relevant call-site family."""
    frames = set()
    frame = _getframe(1)
    while frame is not None:
        frames.add((frame.f_globals.get("__name__"), frame.f_code.co_name))
        frame = frame.f_back
    names = {name for _, name in frames}
    if "update_progress" in names:
        source = "progress update"
    elif "protect_changes" in names:
        source = "scalar source re-lock"
    elif "check_write_checkpoint" in names:
        source = "write checkpoint"
    elif names & {"full_clean", "validate_unique", "validate_constraints"}:
        source = "full_clean/validation"
    elif "save" in names or "save_base" in names:
        source = "save"
    else:
        source = "other"
    if sql.lstrip().upper().startswith(("SAVEPOINT", "RELEASE SAVEPOINT", "ROLLBACK TO SAVEPOINT")):
        tag = "savepoints"
    else:
        tag = source
    return tag, source, "check_attempt" in names


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(os.getenv("POWERCRUD_G4") is None, reason="Opt-in Phase G benchmark")
@pytest.mark.parametrize("kind,size", [
    *((kind, size) for kind in ("scalar", "fk", "m2m") for size in (10, 200, 990)),
    ("mixed", 200), ("mixed", 990), ("delete", 200), ("delete", 990),
])
def test_g4_bulk_cost(client, settings, monkeypatch, request, kind, size):
    """Measure real q2 deliveries with optional call-site and progress probes."""
    from django.db.backends.postgresql.psycopg_any import IsolationLevel
    from django.core.cache import caches
    from django_q.brokers import get_broker
    from django_q.monitor import monitor
    from django_q.signing import SignedPackage
    from django_q.worker import worker
    from sample.models import Author, Book, Genre
    from sample.views import BookCRUDView
    from task_coordinator.manager import TaskCoordinator
    from redis import Redis
    import task_coordinator

    database = os.environ["POWERCRUD_G4"] == "database"
    root = Path(__file__).resolve().parents[2]
    assert Path(task_coordinator.__file__).resolve().is_relative_to(root), "Load code from the measured checkout"
    assert connection.vendor == "postgresql", "The G4 workload requires PostgreSQL"
    monkeypatch.setitem(connection.settings_dict, "OPTIONS", {"isolation_level": IsolationLevel.READ_COMMITTED})
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_setting('server_version'), current_setting('transaction_isolation')")
        server_version, isolation = cursor.fetchone()
        assert isolation == "read committed", "The benchmark requires Read Committed"
    settings.CACHES = {
        "default": settings.CACHES["default"],
        "powercrud_async": {
            "BACKEND": "django_redis.cache.RedisCache",
            "LOCATION": "redis://redis:6379/15",
            "KEY_PREFIX": f"g4-{uuid4().hex}",
            "OPTIONS": {"PASSWORD": os.environ["REDIS_PASSWORD"]},
        },
    }
    settings.TASK_COORDINATOR_DATABASE_ALIAS = "default" if database else None
    cache = caches["powercrud_async"]
    request.addfinalizer(lambda: cache.delete_pattern("*"))
    settings.TASK_COORDINATOR_PROTECTED_RELATIONSHIPS = {
        "powercrud": tuple(
            (label, field)
            for label, fields in (
                ("sample.Book", ("author",)), ("sample.Book_genres", ("book", "genre")),
                ("sample.Author_genres", ("author", "genre")), ("sample.Profile", ("author", "favorite_genre")),
            )
            for field in fields
        ),
    }
    if database:
        from task_coordinator.models import CoordinationLock

        CoordinationLock.objects.get_or_create(pk=1)
    monkeypatch.setattr("sample.models.time", SimpleNamespace(sleep=lambda _: None))
    monkeypatch.setattr(BookCRUDView, "bulk_update_persistence_backend_path", None)
    client.post(reverse("sample:demo-login", args=["manager"]))
    old, target = Author.objects.bulk_create([Author(name="Old"), Author(name="Target")])
    genre = Genre.objects.create(name="Target")
    field_values = {
        "scalar": {"fields_to_update": ["pages"], "pages": 250},
        "fk": {"fields_to_update": ["author"], "author": target.pk},
        "m2m": {"fields_to_update": ["genres"], "genres_action": "replace", "genres": [genre.pk]},
        "mixed": {"fields_to_update": ["author", "genres"], "author": target.pk,
                  "genres_action": "replace", "genres": [genre.pk]},
        "delete": {"delete_selected": "1"},
    }
    original_save = Book.save
    update_progress = TaskCoordinator.update_progress
    execute_redis = Redis.execute_command
    samples = []
    broker = get_broker()
    attribution = os.getenv("POWERCRUD_G4_ATTRIBUTE") == "1"
    suppress_child_progress = os.getenv("POWERCRUD_G4_ROW_PROGRESS_ONLY") == "1"
    for run in range(2 if attribution else 4):
        books = Book.objects.bulk_create([
            Book(author=old, title=f"Book {run}-{index}", isbn=f"{run * size + index:013}",
                 pages=100, published_date=date(2020, 1, 1))
            for index in range(size)
        ])
        ids = [book.pk for book in books]
        Book.genres.through.objects.bulk_create([
            Book.genres.through(book=book, genre=genre) for book in books[::2]
        ])
        timings, counts, max_params, redis_commands = {}, Counter(), Counter(), Counter()
        tags, checkpoints, savepoint_sources, operations = Counter(), Counter(), Counter(), Counter()
        progress_emitters = Counter()
        in_book_save = False
        phase = "launch"

        def measure_sql(execute, sql, params, many, context):
            """Count executed statements and observed bound parameters."""
            counts[phase] += 1
            max_params[phase] = max(max_params[phase], len(params) if params else 0)
            if attribution and phase == "worker":
                tag, source, checkpoint = worker_sql_source(sql)
                tags[tag] += 1
                if checkpoint:
                    checkpoints[source] += 1
                if tag == "savepoints":
                    savepoint_sources[source] += 1
                elif tag in {"progress update", "other"}:
                    import re

                    match = re.search(r'\b(?:FROM|UPDATE|INTO)\s+"([^"]+)"', sql, re.IGNORECASE)
                    if match:
                        operations[f"{tag}: {sql.split()[0]} {match[1]}"] += 1
            return execute(sql, params, many, context)

        def save_first(book, *args, **kwargs):
            """Observe the elapsed time to the first completed save."""
            nonlocal in_book_save
            previous = in_book_save
            in_book_save = True
            try:
                result = original_save(book, *args, **kwargs)
            finally:
                in_book_save = previous
            timings.setdefault("first_save", perf_counter() - started)
            return result

        def observe_progress(manager, task_name, progress_data):
            """Suppress nested display messages while keeping Book.save and its protection."""
            if in_book_save:
                if suppress_child_progress:
                    progress_emitters["child suppressed"] += 1
                    return None
                emitter = "child published"
            elif progress_data.startswith("updating: "):
                emitter = "bulk row"
            else:
                emitter = "task lifecycle"
            progress_emitters[emitter] += 1
            return update_progress(manager, task_name, progress_data)

        def count_cache(client, *args, **kwargs):
            """Count Redis commands in each delivery phase."""
            redis_commands[phase] += 1
            return execute_redis(client, *args, **kwargs)

        with monkeypatch.context() as patch, connection.execute_wrapper(measure_sql):
            patch.setattr(Book, "save", save_first)
            if attribution or suppress_child_progress:
                patch.setattr(TaskCoordinator, "update_progress", observe_progress)
            patch.setattr(Redis, "execute_command", count_cache)
            started = perf_counter()
            response = client.post(reverse("sample:bigbook-bulk-edit"), {
                "bulk_submit": "1", "selected_ids[]": ids, **field_values[kind],
            }, HTTP_HX_REQUEST="true")
            timings["launch"] = perf_counter() - started
            assert response.status_code == 200, "The normal bulk POST must accept the benchmark submission"
            phase = "broker"
            deliveries = broker.dequeue()
            assert deliveries and len(deliveries) == 1, f"Expected one broker delivery, got {deliveries!r}"
            receipt, package = deliveries[0]
            incoming, outgoing = Queue(), Queue()
            incoming.put({**SignedPackage.loads(package), "ack_id": receipt})
            incoming.put("STOP")
            phase = "worker"
            started = perf_counter()
            worker(incoming, outgoing, Value("d", 0))
            timings["worker"] = perf_counter() - started
            outcome = outgoing.queue[0]
            assert outcome["success"], f"Worker failed: {outcome['result']!r}"
            phase = "monitor"
            started = perf_counter()
            outgoing.put("STOP")
            monitor(outgoing, broker)
            timings["monitor"] = perf_counter() - started

        rows = Book.objects.filter(pk__in=ids)
        if kind == "delete":
            assert not rows.exists(), "The deletion must commit for the full batch"
        if kind == "scalar":
            assert rows.filter(pages=250).count() == size, "Every scalar mutation must commit"
        if kind in {"fk", "mixed"}:
            assert rows.filter(author=target).count() == size, "Every FK mutation must commit"
        if kind in {"m2m", "mixed"}:
            assert rows.filter(genres=genre).count() == size, "Every relationship mutation must commit"
        if suppress_child_progress and kind in {"scalar", "fk"}:
            assert 1 <= progress_emitters["bulk row"] <= size, "Keep the initial row report and count intermediate reports"
            assert progress_emitters["child suppressed"] == size * 3, "Suppress only the sample child updates"
            assert progress_emitters["task lifecycle"] == 2, "Keep starting and final progress"
        if run:
            samples.append({
                "seconds": timings, "statements": counts, "max_params": max_params,
                "redis_commands": redis_commands,
                "progress_emitters": progress_emitters,
            })
            if attribution:
                assert sum(tags.values()) == counts["worker"], "Every worker statement must have one tag"
                samples[-1].update(
                    tags=tags, checkpoint_sql=checkpoints, savepoint_sources=savepoint_sources,
                    operation_tables=operations,
                )
    print("G4_BULK " + json.dumps({
        "kind": kind, "size": size, "database": database, "samples": samples,
        "server": server_version, "isolation": isolation, "driver": connection.Database.__version__,
        "q2": version("django-q2"),
    }))
