"""Opt-in q2 supervisor regression tests on the isolated Django test database."""

from datetime import date
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from uuid import uuid4


TIMING = {"LEASE_DURATION": 6, "UNRESOLVED_LIMIT": 15}
RELATIONSHIPS = {"powercrud": (("sample.Book_genres", "book"), ("sample.Book_genres", "genre"))}


def _hold_worker():
    """Signal the parent from inside the worker, then wait for the timeout."""
    control = Path(os.environ["POWERCRUD_HARD_KILL_READY"])
    control.touch()
    sleep(90)


def uncovered_write(ids, **kwargs):
    """Write within the gate without declaring covered rollback evidence."""
    from sample.models import Book

    Book.objects.filter(pk__in=ids).update(pages=321)
    _hold_worker()


def _run_cluster():
    """Start the real q2 supervisor with test-only worker barriers."""
    import django
    from django.conf import settings

    config = json.loads(os.environ["POWERCRUD_HARD_KILL_CLUSTER"])
    settings.DATABASES["default"]["NAME"] = config["database"]
    if settings.DATABASES["default"]["ENGINE"] == "django.db.backends.postgresql":
        from psycopg import IsolationLevel

        settings.DATABASES["default"].setdefault("OPTIONS", {})["isolation_level"] = IsolationLevel.READ_COMMITTED
    settings.Q_CLUSTER.update(config["cluster"])
    settings.TASK_COORDINATOR_DATABASE_ALIAS = "default"
    settings.TASK_COORDINATOR_TIMING = TIMING
    settings.TASK_COORDINATOR_PROTECTED_RELATIONSHIPS = RELATIONSHIPS
    django.setup()

    from django.core.management import call_command
    from sample.models import Book
    from powercrud.task_coordinator import q2
    from powercrud.task_coordinator.context import get_current_task
    from powercrud.task_coordinator.database_execution import DatabaseLeaseReservations

    case = config["case"]
    ready = Path(os.environ["POWERCRUD_HARD_KILL_READY"])
    save, finish, renew = Book.save, q2._finish_database_attempt, DatabaseLeaseReservations.renew

    def save_then_hold(book, *args, **kwargs):
        """Hold after the first covered write, while its gate is still locked."""
        result = save(book, *args, **kwargs)
        if case != "commit" and get_current_task():
            _hold_worker()
        return result

    def finish_after_commit(*args, **kwargs):
        """Hold after commit and before reporting the attempt end."""
        if case == "commit":
            _hold_worker()
        return finish(*args, **kwargs)

    def renew_until_write(reservations, *args):
        """Allow the live writer's lease to expire without ending the transaction."""
        if case == "live" and ready.exists():
            return False
        return renew(reservations, *args)

    Book.save = save_then_hold
    q2._finish_database_attempt = finish_after_commit
    DatabaseLeaseReservations.renew = renew_until_write
    call_command("qcluster")


if __name__ == "__main__":
    _run_cluster()
else:
    import pytest

    if os.environ.get("POWERCRUD_Q2_HARD_KILL_TESTS") != "1":
        pytest.skip("Real q2 supervisor test is opt-in.", allow_module_level=True)

    from django.conf import settings
    from django.db import connection
    from django.test import TransactionTestCase
    from django.urls import reverse
    from django_q.brokers.orm import ORM
    from django_q.models import OrmQ
    from sample.async_manager import SampleAsyncManager
    from sample.models import AsyncTaskRecord, Author, Book
    from sample.tests.test_async_samples import _login_sample_manager
    from powercrud.task_coordinator.database_execution import read_execution_evidence, request_stop
    from powercrud.task_coordinator.models import Attempt, AttemptGate, CoordinationLock, Execution, Resource
    from unittest.mock import patch

    class UncoveredTimeoutManager(SampleAsyncManager):
        """Allow one test callable with the standalone guarded write boundary."""

        def validate_guarded_callable(self, func, args, kwargs, alias):
            """Keep production validation for every other callable."""
            if func not in (uncovered_write, "sample.tests.test_q2_hard_timeout.uncovered_write"):
                super().validate_guarded_callable(func, args, kwargs, alias)

    class TestQ2HardTimeout(TransactionTestCase):
        """Exercise supervisor kills and recovery with the real ORM broker."""

        def _run_case(self, case):
            """Run one independently queued job through timeout and recovery."""
            if connection.vendor not in {"postgresql", "microsoft"}:
                self.skipTest("This probe requires the PostgreSQL or SQL Server test database.")
            if connection.vendor == "postgresql":
                from psycopg import IsolationLevel

                self.enterContext(patch.dict(connection.settings_dict, {
                    "OPTIONS": {**connection.settings_dict["OPTIONS"], "isolation_level": IsolationLevel.READ_COMMITTED},
                }))
            CoordinationLock.objects.get_or_create(pk=1)
            broker = ORM()
            broker.list_key = uuid4().hex
            self.addCleanup(broker.purge_queue)
            cluster = {**settings.Q_CLUSTER, "cluster_name": broker.list_key, "workers": 1,
                       "sync": False, "timeout": 15, "retry": 30, "poll": 0.1}
            self.enterContext(self.settings(
                Q_CLUSTER=cluster, TASK_COORDINATOR_DATABASE_ALIAS="default",
                TASK_COORDINATOR_TIMING=TIMING, TASK_COORDINATOR_PROTECTED_RELATIONSHIPS=RELATIONSHIPS,
            ))
            author = Author.objects.create(name="Timeout probe author")
            ids = [Book.objects.create(title=f"Timeout probe {index}", author=author,
                   isbn=str(uuid4().int)[:13], published_date=date(2024, 1, 7), pages=113).pk for index in range(2)]
            manager = SampleAsyncManager()
            if case == "uncovered":
                manager = UncoveredTimeoutManager()
                key = manager.launch(uncovered_write, ids, conflict_ids={"sample.Book": ids},
                                     execution_options={"broker": broker})
            else:
                original_launch = SampleAsyncManager.launch_async_task

                def launch_on_probe_queue(instance, *args, **kwargs):
                    """Use the real launch path with this test's private queue."""
                    return original_launch(instance, *args, broker=broker, **kwargs)

                _login_sample_manager(self.client)
                with patch.object(SampleAsyncManager, "launch_async_task", launch_on_probe_queue):
                    response = self.client.post(reverse("sample:powerfield-book-bulk-edit"), {
                        "bulk_submit": "1", "selected_ids[]": ids,
                        "fields_to_update": ["pages"], "pages": "321",
                    }, HTTP_HX_REQUEST="true")
                key = AsyncTaskRecord.objects.get().task_name
                self.assertContains(response, key)
            execution = Execution.objects.get(task_key=key)
            queue = OrmQ.objects.filter(key=broker.list_key)
            payload = queue.get().payload

            def until(check, seconds=25):
                """Wait a bounded time for a supervisor or broker event."""
                deadline = monotonic() + seconds
                while monotonic() < deadline:
                    if check():
                        return
                    sleep(0.2)
                self.fail(f"Supervisor probe deadline exceeded in {case}.")

            with TemporaryDirectory() as directory:
                ready = Path(directory) / "ready"
                log = Path(directory) / "cluster.log"
                env = {**os.environ, "POWERCRUD_HARD_KILL_CLUSTER": json.dumps({
                    "database": connection.settings_dict["NAME"], "cluster": cluster, "case": case,
                }), "POWERCRUD_HARD_KILL_READY": str(ready),
                    "PYTHONPATH": os.pathsep.join(sys.path), "Q_CLUSTER_NAME": broker.list_key}
                with log.open("w") as stream:
                    process = subprocess.Popen([sys.executable, __file__], env=env,
                                               stdout=stream, stderr=subprocess.STDOUT, start_new_session=True)
                    try:
                        until(ready.exists)
                        if case == "live":
                            until(lambda: read_execution_evidence("default", execution.pk)[2], 10)
                            self.assertIn("gate could not be acquired", manager.cleanup_completed_tasks()["uncertain"][key])
                            execution.refresh_from_db()
                            attempt = Attempt.objects.get(pk=execution.current_attempt)
                            self.assertNotIn("recovery_settlement", attempt.evidence)
                            self.assertEqual(Resource.objects.filter(execution_id=execution.pk).count(), 2)
                        until(lambda: "after timeout" in log.read_text())
                        until(lambda: read_execution_evidence("default", execution.pk)[2], 12)
                        execution.refresh_from_db()
                        if case == "late-stop":
                            self.assertEqual(request_stop("default", execution.pk, execution.current_attempt), "accepted")
                        summary = manager.cleanup_completed_tasks()
                        execution.refresh_from_db()
                        attempt = Attempt.objects.get(pk=execution.current_attempt)
                        self.assertIsNone(attempt.ended_at)
                        if case == "uncovered":
                            self.assertIn("Attempt end still requires", summary["uncertain"][key])
                            self.assertNotIn("recovery_settlement", attempt.evidence)
                            self.assertEqual(Resource.objects.filter(execution_id=execution.pk).count(), 2)
                            return
                        self.assertIn(key, summary["cleaned"])
                        self.assertIn("recovery_settlement", attempt.evidence)
                        gate = AttemptGate.objects.get(pk=attempt.pk)
                        self.assertIsNotNone(gate.barred_at)
                        print(
                            f"{case}: settled_at={attempt.evidence['recovery_settlement']['settled_at']} "
                            f"barred_at={gate.barred_at.isoformat()} lease_expires_at={attempt.lease_expires_at.isoformat()}",
                            flush=True,
                        )
                        self.assertFalse(Resource.objects.filter(execution_id=execution.pk).exists())
                        self.assertIsNone(execution.retry_deadline)
                        expected = "success" if case == "commit" else "failed"
                        self.assertEqual(AsyncTaskRecord.objects.get(task_name=key).status, expected)
                        pages = 321 if case == "commit" else 113
                        self.assertEqual(Book.objects.filter(pk__in=ids, pages=pages).count(), 2)
                        if case == "replay":
                            broker.enqueue(payload)
                            until(lambda: not queue.exists(), 35)
                            execution.refresh_from_db()
                            self.assertEqual(execution.claim_count, 1)
                            self.assertEqual(Book.objects.filter(pk__in=ids, pages=113).count(), 2)
                    finally:
                        if process.poll() is None:
                            os.killpg(process.pid, signal.SIGKILL)
                        process.wait(timeout=10)
                        print(log.read_text(), flush=True)

        def test_pre_commit_kill(self):
            """Settle rollback after the supervisor kills a guarded writer."""
            self._run_case("rollback")

        def test_late_stop(self):
            """Keep a late Stop distinct from a cooperative stop outcome."""
            self._run_case("late-stop")

        def test_post_commit_kill(self):
            """Recover the commit even without a worker-end report."""
            self._run_case("commit")

        def test_live_writer(self):
            """Keep protection while an expired writer still holds the gate."""
            self._run_case("live")

        def test_uncovered_callable(self):
            """Keep protection when rollback coverage is absent."""
            self._run_case("uncovered")

        def test_late_replay(self):
            """Dispose of the matching ORM receipt without rerunning the write."""
            self._run_case("replay")
