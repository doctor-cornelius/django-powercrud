"""Exercise reservation races across independently connected processes."""

from contextlib import closing
from multiprocessing import get_context
import os
import sqlite3
from time import time
from unittest.mock import patch
from uuid import uuid4

import pytest


def _manager(cache_alias, namespace):
    """Construct a coordinator with an isolated test namespace."""
    from task_coordinator.config import CoordinatorConfig
    from task_coordinator.manager import TaskCoordinator as AsyncManager

    return AsyncManager(coordination_config=CoordinatorConfig(
        enabled=True, cache_name=cache_alias, key_namespace=namespace,
    ))


def _configure_database(path):
    """Point DatabaseCache at a persistent SQLite file shared by the children."""
    from django.db import connections

    connections.databases["c5_cache_database"] = {
        **connections.databases["default"],
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": path,
        "OPTIONS": {},
    }


class CacheRouter:
    """Route only the dedicated test cache table to its own database."""

    def db_for_write(self, model, **hints):
        """Select the cache database for the synthetic cache model."""
        if model._meta.db_table == "c5_test_cache":
            return "c5_cache_database"

    db_for_read = db_for_write


def _reserve(configuration, path, namespace, barrier, results, name):
    """Race another process for one resource while adding independent membership."""
    import django
    from django.test.utils import override_settings

    django.setup()
    if path:
        _configure_database(path)
    with override_settings(CACHES={"c5": configuration}, DATABASE_ROUTERS=[CacheRouter()]):
        manager = _manager("c5", namespace)
        barrier.wait(12)
        reserved = manager.add_conflict_ids(name, {"app.Book": {1}})
        registered = manager.add_active_task(name)
        if name == "first":
            assert manager.add_conflict_ids(name, {"app.Book": {2}}), "The first owner must acquire a distinct resource"
            assert manager.add_conflict_ids(name, {"app.Book": {2, 4}}), "The owner must be able to expand its reservation"
        barrier.wait(12)
        members = manager.get_active_tasks()
        barrier.wait(12)
        if name == "second":
            assert not manager.add_conflict_ids(name, {"app.Other": {3}, "app.Book": {2}}), (
                "A mixed batch must fail when its second resource belongs to another task"
            )
            assert not manager.check_conflict({"app.Other": [3]}), "Rollback must release the failed batch's first resource"
            future = time() + manager.conflict_ttl + 1
            with patch("task_coordinator.reservations.time", return_value=future):
                replacement = manager.add_conflict_ids("replacement", {"app.Book": {2}})
                assert replacement, "An expired claim must be replaceable"
        barrier.wait(12)
        if name == "first":
            manager.remove_active_task(name)
        barrier.wait(12)
        assert manager.check_conflict({"app.Book": [2]}) == {2}, "Old completion must preserve the replacement"
        assert not manager.check_conflict({"app.Book": [4]}), "Completion must release its other indexed resource"
        barrier.wait(12)
        if name == "second":
            manager.remove_conflict_ids("replacement")
        results.put((reserved, registered, members))


@pytest.mark.parametrize("backend", ["redis", "database"])
@pytest.mark.django_db(transaction=True)
def test_competing_launches_preserve_unrelated_membership(backend, tmp_path):
    """Only one process obtains the resource and both registry writes survive."""
    from django.test.utils import override_settings

    path = None
    if backend == "redis":
        password = os.environ.get("REDIS_PASSWORD")
        if not password and not os.environ.get("C5_REDIS_URL"):
            pytest.skip("Redis settings are unavailable in this test environment")
        configuration = {
            "BACKEND": "django_redis.cache.RedisCache",
            "LOCATION": os.environ.get("C5_REDIS_URL", "redis://redis:6379/15"),
            "OPTIONS": {"PASSWORD": password} if password else {},
        }
    else:
        path = str(tmp_path / "coordination.sqlite3")
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute(
                "CREATE TABLE c5_test_cache (cache_key varchar(255) PRIMARY KEY, value text, expires datetime)"
            )
        configuration = {
            "BACKEND": "django.core.cache.backends.db.DatabaseCache",
            "LOCATION": "c5_test_cache",
        }

    context = get_context("spawn")
    barrier, results = context.Barrier(2), context.Queue()
    namespace = uuid4().hex
    processes = [
        context.Process(target=_reserve, args=(configuration, path, namespace, barrier, results, name))
        for name in ("first", "second")
    ]
    try:
        for process in processes:
            process.start()
        observations = [results.get(timeout=22) for _ in processes]
        assert sum(reserved for reserved, _, _ in observations) == 1, "Precisely one worker must win the resource"
        assert all(registered and active == {"first", "second"} for _, registered, active in observations), (
            "Concurrent active membership updates must preserve both task names"
        )
        if path is None:
            with override_settings(CACHES={"c5": configuration}):
                manager = _manager("c5", namespace)
                for name in ("first", "second"):
                    manager.remove_active_task(name)
                assert not manager.check_conflict({"app.Book": [1]}), "Normal cleanup must release the winning lock"
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
            process.join(timeout=3)
