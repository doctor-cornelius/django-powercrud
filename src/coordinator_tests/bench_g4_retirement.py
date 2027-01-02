"""Opt-in measurement of the real database recovery and retirement pass."""

import json
import os
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from importlib.metadata import version
from multiprocessing import get_context
from queue import Empty, Queue
from threading import Event, current_thread
from time import perf_counter
from unittest.mock import patch
from uuid import uuid4

import pytest
from django.db import connection
from django.utils import timezone


def observe_worker_connection(**kwargs):
    """Hold a database-backed attempt long enough to renew its lease."""
    from time import sleep

    sleep(1.2)
    return connection.connection.info.backend_pid


def run_recycling_worker(database_name, deliveries, output, reconnect):
    """Run one real q2 recycle cycle and report the connections it opens."""
    import django
    from django.conf import settings
    from django.db import connections
    from django.db.backends.signals import connection_created

    settings.DATABASES["default"]["NAME"] = database_name
    settings.DATABASES["default"]["OPTIONS"]["application_name"] = f"powercrud-g4-{os.getpid()}"
    settings.DATABASES["default"]["CONN_MAX_AGE"] = 60
    settings.TASK_COORDINATOR_DATABASE_ALIAS = "default"
    django.setup()
    from django_q import signals
    from django_q.conf import Conf
    from django_q.signing import SignedPackage
    from django_q.worker import worker

    opened = []
    received = 0

    def observe(sender, connection, **kwargs):
        """Record actual PostgreSQL session IDs by connection role."""
        opened.append((connection.alias, current_thread().name, connection.connection.info.backend_pid))

    def disconnect(sender, **kwargs):
        """Close the worker connection between two deliveries."""
        nonlocal received
        received += 1
        if reconnect and received == 2:
            connection.close()

    incoming, outgoing = Queue(), Queue()
    for receipt, package in deliveries:
        incoming.put({**SignedPackage.loads(package), "ack_id": receipt})
    incoming.put("STOP")
    timer = get_context("spawn").Value("d", 0)
    connection_created.connect(observe, weak=False)
    signals.pre_execute.connect(disconnect, weak=False)
    try:
        with patch.multiple(Conf, RECYCLE=2, SYNC=False):
            worker(incoming, outgoing, timer)
        output.put((list(outgoing.queue), opened, timer.value))
    finally:
        connections.close_all()


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(os.getenv("POWERCRUD_G4") != "database", reason="Opt-in Phase G benchmark")
def test_g4_worker_connections(settings):
    """Compare reused and reconnected sessions through two recycle cycles."""
    from coordinator_tests.managers import CoordinatorAsyncManager
    from django_q.brokers import get_broker
    from django_q.monitor import monitor
    from powercrud.task_coordinator.config import CoordinatorConfig
    from powercrud.task_coordinator.models import CoordinationLock, Execution

    settings.TASK_COORDINATOR_DATABASE_ALIAS = "default"
    settings.TASK_COORDINATOR_TIMING = {"LEASE_DURATION": 3}
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_setting('server_version'), current_setting('transaction_isolation')")
        server_version, isolation = cursor.fetchone()
    print("G4_ENV " + json.dumps({
        "postgresql": server_version, "isolation": isolation, "driver": connection.Database.__version__,
        "django_q2": version("django-q2"),
    }))
    CoordinationLock.objects.get_or_create(pk=1)
    manager = CoordinatorAsyncManager(coordination_config=CoordinatorConfig(enabled=True, database_alias="default"))
    broker = get_broker()
    context = get_context("spawn")
    samples = []
    for reconnect in (False, True):
        deliveries = []
        for _ in range(2):
            manager.launch(observe_worker_connection, execution_options={"sync": False})
            deliveries.extend(broker.dequeue())
        output = context.Queue()
        process = context.Process(target=run_recycling_worker, args=(
            connection.settings_dict["NAME"], deliveries, output, reconnect,
        ))
        process.start()
        try:
            deadline = perf_counter() + 30
            peak = 0
            while True:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT count(*) FROM pg_stat_activity WHERE application_name = %s",
                        [f"powercrud-g4-{process.pid}"],
                    )
                    peak = max(peak, cursor.fetchone()[0])
                try:
                    results, opened, timer = output.get(timeout=0.1)
                    break
                except Empty:
                    if perf_counter() >= deadline or not process.is_alive():
                        raise
            process.join(10)
            assert process.exitcode == 0, "The real q2 worker must exit cleanly"
            assert timer == -2, "The worker must exit through its configured recycle threshold"
            assert len(results) == 2 and all(row["success"] for row in results), "Both jobs must complete"
            pids = [row["result"] for row in results]
            if reconnect:
                assert len(set(pids)) == 2, "The next job must reopen the deliberately closed session"
            else:
                assert len(set(pids)) == 1, "A warm worker must reuse its persistent session"
            queue = Queue()
            for result in results:
                queue.put(result)
            queue.put("STOP")
            monitor(queue, broker)
            manager.cleanup_completed_tasks()
            assert Execution.objects.filter(
                pk__in=[row["id"] for row in results], evidence__released=True,
            ).count() == 2, "Both jobs must settle through the real monitor and recovery pass"
            with connection.cursor() as cursor:
                cursor.execute("SELECT pid FROM pg_stat_activity WHERE pid = ANY(%s)", [[item[2] for item in opened]])
                retained = cursor.fetchall()
            assert not retained, "Recycled worker and heartbeat sessions must close"
            samples.append({
                "reconnect": reconnect, "job_pids": pids, "opened": opened,
                "sampled_peak": peak, "retained": retained,
            })
        finally:
            if process.is_alive():
                process.terminate()
                process.join()
            output.close()
    print("G4_CONNECTION " + json.dumps(samples))


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(os.getenv("POWERCRUD_G4") != "database", reason="Opt-in Phase G benchmark")
@pytest.mark.parametrize("overlap", [False, True])
def test_g4_ordinary_writer_contention(settings, overlap):
    """Measure submission while an independent ordinary writer owns 200 resources."""
    from coordinator_tests.managers import CoordinatorAsyncManager
    from django.db import connections
    from powercrud.task_coordinator.config import CoordinatorConfig
    from powercrud.task_coordinator.database_execution import request_stop
    from powercrud.task_coordinator.database_resources import initialize_resources, ordinary_write, resource_key
    from powercrud.task_coordinator.exceptions import SubmissionRejected
    from powercrud.task_coordinator.models import CoordinationLock, Execution, Resource

    settings.TASK_COORDINATOR_DATABASE_ALIAS = "default"
    CoordinationLock.objects.get_or_create(pk=1)
    config = CoordinatorConfig(enabled=True, database_alias="default")
    manager = CoordinatorAsyncManager(coordination_config=config)
    prefix = config.resolved_key_prefixes()["conflict_model_prefix"]
    writer_ids = set(range(1, 201))
    job_ids = writer_ids if overlap else set(range(201, 401))
    keys = {resource_key(prefix, "coordinator_testapp.Book", pk) for pk in writer_ids}
    initialize_resources("default", keys)
    samples = []
    with ThreadPoolExecutor(max_workers=1) as pool:
        for run in range(4):
            entered, release = Event(), Event()

            def hold():
                """Acquire ordinary-write locks on an independent connection."""
                try:
                    with ordinary_write("default", keys):
                        entered.set()
                        assert release.wait(15), "The caller must release the ordinary writer"
                finally:
                    connections.close_all()

            future = pool.submit(hold)
            try:
                assert entered.wait(15), "The ordinary writer must acquire its resources"
                start = perf_counter()
                args = {"conflict_ids": {"coordinator_testapp.Book": job_ids}, "execution_options": {"sync": False}}
                if overlap:
                    with pytest.raises(SubmissionRejected):
                        manager.launch(observe_worker_connection, **args)
                    elapsed = perf_counter() - start
                else:
                    key = manager.launch(observe_worker_connection, **args)
                    elapsed = perf_counter() - start
                    execution = Execution.objects.get(task_key=key)
                    assert Resource.objects.filter(execution_id=execution.pk).count() == 200, "Reserve the full disjoint batch"
                    assert request_stop("default", execution.pk, None) == "cancelled", "Release the disjoint test batch"
                if run:
                    samples.append(elapsed)
            finally:
                release.set()
            future.result(timeout=15)
    print("G4_CONTENTION " + json.dumps({"overlap": overlap, "seconds": samples}))


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(os.getenv("POWERCRUD_G4") != "database", reason="Opt-in Phase G benchmark")
@pytest.mark.parametrize("depth", [0, 100, 1000])
@pytest.mark.parametrize("scenario", ["future", "due", "blocked", "mixed"])
def test_g4_retirement_cost(settings, monkeypatch, request, depth, scenario):
    """Measure retirement at different queue depths and visibility states."""
    from coordinator_tests.managers import CoordinatorAsyncManager
    from django_q.brokers import get_broker
    from django_q.brokers.redis_broker import Redis
    from django_q.conf import Conf
    from django_q.models import OrmQ
    from django_q.signing import SignedPackage
    from powercrud.task_coordinator import retirement
    from powercrud.task_coordinator.config import CoordinatorConfig
    from powercrud.task_coordinator.models import CoordinationLock, Execution

    assert connection.vendor == "postgresql", "The measuring connection must be PostgreSQL"
    settings.TASK_COORDINATOR_DATABASE_ALIAS = "default"
    CoordinationLock.objects.get_or_create(pk=1)
    broker = get_broker()
    redis = None
    if scenario == "mixed":
        monkeypatch.setattr(Conf, "DJANGO_REDIS", None)
        monkeypatch.setattr(Conf, "REDIS", {"host": "redis", "db": 15, "password": os.environ["REDIS_PASSWORD"]})
        redis = Redis(list_key=f"g4-retirement-{uuid4().hex}")
        request.addfinalizer(redis.delete_queue)
    manager = CoordinatorAsyncManager(coordination_config=CoordinatorConfig(
        enabled=True, database_alias="default", key_namespace="g4",
    ))
    samples = []
    past = timezone.now() - timedelta(days=2)
    package_matches = retirement.package_matches
    lock_execution = retirement.lock_completion_execution
    for run in range(4):
        OrmQ.objects.using("default").filter(key=broker.list_key).delete()
        keys = {
            manager.launch("coordinator_tests.workers.tracked_progress_worker", "/unused",
                           conflict_ids={"coordinator_testapp.Book": set(range(index * 10, index * 10 + 10))},
                           execution_options={"sync": False, "broker": redis if index < 2 and redis else broker})
            for index in range(10)
        }
        original = list(OrmQ.objects.filter(key=broker.list_key).order_by("pk"))
        orm_receipts = {row.pk for row in original[:2]} if scenario == "blocked" else set()
        OrmQ.objects.filter(key=broker.list_key).exclude(pk__in=orm_receipts).delete()
        if orm_receipts:
            OrmQ.objects.filter(pk=original[1].pk).update(lock=timezone.now() + timedelta(minutes=1))
        decoy = SignedPackage.dumps({"id": "unrelated", "name": "unrelated"})
        OrmQ.objects.bulk_create([
            OrmQ(key=broker.list_key, lock=past, payload=decoy) for _ in range(depth)
        ])
        Execution.objects.filter(task_key__in=keys).update(queue_deadline=past, envelope_deadline=past)
        manager.cleanup_completed_tasks()
        if scenario != "future":
            Execution.objects.filter(task_key__in=keys).update(closed_at=past)
        counts = Counter()
        lock_starts, lock_seconds = [], []

        def count_sql(execute, sql, params, many, context):
            """Count queries on the measuring alias."""
            counts["statements"] += 1
            return execute(sql, params, many, context)

        def inspect(payload, identity):
            """Count all inspected ORM payloads."""
            counts["receipt_rows"] += 1
            return package_matches(payload, identity)

        def lock(*args, **kwargs):
            """Start the clock once the execution lock has been acquired."""
            row = lock_execution(*args, **kwargs)
            if row is not None:
                lock_starts.append(perf_counter())
                connection.on_commit(lambda start=lock_starts[-1]: lock_seconds.append(perf_counter() - start))
            return row

        with (connection.execute_wrapper(count_sql), patch.object(retirement, "package_matches", inspect),
              patch.object(retirement, "lock_completion_execution", lock)):
            start = perf_counter()
            summary = manager.cleanup_completed_tasks()
            elapsed = perf_counter() - start
        retired = sum(summary["cleaned"].get(key, {}).get("reason") == "retired" for key in keys)
        expected = {"future": 0, "due": 10, "blocked": 8, "mixed": 10}
        assert retired == expected[scenario], f"Unexpected retirement summary: {summary}"
        if redis:
            assert redis.queue_size() == (run + 1) * 2, "Retirement must leave queued Redis messages for late delivery"
        if run:
            samples.append({
                "seconds": elapsed, "counts": counts, "lock_seconds": sum(lock_seconds), "retired": retired,
            })
        Execution.objects.filter(task_key__in=keys).delete()
    print("G4_RETIRE " + json.dumps({"depth": depth, "scenario": scenario, "samples": samples}))
