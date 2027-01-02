"""Exercise coordinator backend configuration checks without live backends."""

from types import SimpleNamespace
from unittest.mock import PropertyMock, patch

import pytest
from django.core.checks import Error, Tags, Warning, registry
from django.db import OperationalError

from powercrud.task_coordinator.checks import check_coordinator_database
from powercrud.task_coordinator.config import database_timing


@pytest.mark.parametrize(
    ("vendor", "isolation", "locking", "nowait", "kind", "expected"),
    [
        ("postgresql", "psycopg", True, True, None, None),
        ("postgresql", None, True, True, Error, "IsolationLevel.READ_COMMITTED"),
        ("mysql", "read committed", True, True, Warning, "MySQL/MariaDB"),
        ("mysql", None, True, True, Error, "'read committed'"),
        ("mysql", "repeatable read", True, True, Error, "'read committed'"),
        ("microsoft", "READ COMMITTED", True, True, None, None),
        ("mssql", "READ COMMITTED", True, True, None, None),
        ("microsoft", None, True, True, Error, "'READ COMMITTED'"),
        ("oracle", None, True, True, Warning, "Oracle"),
        ("oracle", "serializable", True, True, Error, "Remove OPTIONS['isolation_level']"),
        ("sqlite", None, False, False, Error, "fail-fast row locking"),
        ("mysql", "read committed", True, False, Error, "fail-fast row locking"),
        ("mysql", "read committed", False, True, Error, "fail-fast row locking"),
        ("unknown", "read committed", True, True, Error, "does not recognise"),
    ],
)
def test_coordinator_database_check(settings, vendor, isolation, locking, nowait, kind, expected):
    """Report verified, unverified and invalid configurations with stable IDs."""
    settings.TASK_COORDINATOR_DATABASE_ALIAS = "writer"
    if isolation == "psycopg":
        from django.db.backends.postgresql.psycopg_any import IsolationLevel

        isolation = IsolationLevel.READ_COMMITTED
    connection = SimpleNamespace(
        vendor=vendor,
        features=SimpleNamespace(has_select_for_update=locking, has_select_for_update_nowait=nowait),
        settings_dict={"OPTIONS": {} if isolation is None else {"isolation_level": isolation}},
    )
    with patch("powercrud.task_coordinator.checks.connections", {"writer": connection}):
        messages = check_coordinator_database(databases=["writer"])
    if kind is None:
        assert messages == [], "A verified backend configuration must be silent"
        return
    assert len(messages) == 1 and isinstance(messages[0], kind), "The configured backend must report the expected severity"
    assert expected in messages[0].msg, "The message must identify the backend or setting to fix"
    assert messages[0].id == ("task_coordinator.W001" if kind is Warning else "task_coordinator.E002"), "Operators must have a stable check ID"
    if kind is Error:
        assert "POWERCRUD_SETTINGS['ASYNC_ENABLED'] = False" in messages[0].hint, "Explain the synchronous PowerCRUD option"
        if vendor == "mysql":
            assert "OPTIONS['isolation_level'] = 'read committed' explicitly" in messages[0].hint, "Tell MySQL operators how to configure explicit isolation"
    else:
        settings.SILENCED_SYSTEM_CHECKS = ["task_coordinator.W001"]
        assert messages[0].is_silenced(), "Deployments must be able to silence the unverified backend warning"


def test_coordinator_database_check_registered_and_opt_in(settings):
    """Run the registered database check only with an explicit coordinator alias."""
    settings.TASK_COORDINATOR_DATABASE_ALIAS = None
    assert check_coordinator_database in registry.registry.get_checks(), "App startup must register the check"
    assert Tags.database in check_coordinator_database.tags, "Migration and database checks must include the check"
    assert check_coordinator_database() == [], "An unset alias must preserve legacy mode"
    settings.TASK_COORDINATOR_DATABASE_ALIAS = "unknown"
    assert check_coordinator_database()[0].id == "task_coordinator.E001", "An unknown alias must receive a startup configuration error"


def test_live_features_follow_databases_argument(settings):
    """Skip live features for settings-only checks and warn on connection failures."""
    settings.TASK_COORDINATOR_DATABASE_ALIAS = "writer"

    class Writer:
        """Simulate a MySQL connection whose feature lookup needs a live server."""

        vendor = "mysql"
        settings_dict = {"OPTIONS": {"isolation_level": "read committed"}}

    with (
        patch("powercrud.task_coordinator.checks.connections", {"writer": Writer()}),
        patch.object(Writer, "features", create=True, new_callable=PropertyMock, side_effect=OperationalError),
    ):
        for databases in (None, ["reader"]):
            assert check_coordinator_database(databases=databases)[0].id == "task_coordinator.W001", "Settings-only checks must not touch the live feature"
        assert check_coordinator_database(databases=["writer"])[0].id == "task_coordinator.W002", "An unavailable live check must warn"
        settings.POWERCRUD_SETTINGS = {
            "CONFLICT_TTL": 7200, "CLEANUP_GRACE_PERIOD": 86400, "MAX_TASK_DURATION": 3600,
        }
        messages = check_coordinator_database(databases=["writer"])
        assert {message.id for message in messages} == {
            "task_coordinator.W002", "task_coordinator.W003",
        }, "A live connection failure must preserve the settings warnings"


def test_legacy_queue_wait_extends_default_delivery_window(settings):
    """Accommodate longer legacy waits unless a delivery window was explicitly set."""
    settings.TASK_COORDINATOR_DATABASE_ALIAS = "writer"
    settings.POWERCRUD_SETTINGS = {"CONFLICT_TTL": 7200}
    settings.TASK_COORDINATOR_TIMING = {}
    connection = SimpleNamespace(vendor="mysql", settings_dict={"OPTIONS": {"isolation_level": "read committed"}})
    with patch("powercrud.task_coordinator.checks.connections", {"writer": connection}):
        assert all(isinstance(message, Warning) for message in check_coordinator_database()), "A long legacy queue wait must pass startup validation"
        assert database_timing(7200)["DELIVERY_WINDOW"] == 8100, "The default delivery window must cover queue wait plus retry time"
        settings.TASK_COORDINATOR_TIMING = {"DELIVERY_WINDOW": 7200}
        assert check_coordinator_database()[0].id == "task_coordinator.E002", "An explicitly short delivery window must still fail"


@pytest.mark.parametrize(
    ("timing", "retry", "expected"),
    [
        ({"DELIVERY_WINDOW": 4500}, 61, None),
        ({"DELIVERY_WINDOW": 4499}, 61, "DELIVERY_WINDOW"),
        ({"LEASE_DURATION": 2}, 61, "LEASE_DURATION"),
        ({"LEASE_DURATION": 3}, 60, "strictly greater"),
    ],
)
def test_timing_constraints_at_startup(settings, timing, retry, expected):
    """Validate each timing relationship with a settings-only check."""
    settings.TASK_COORDINATOR_DATABASE_ALIAS = "writer"
    settings.TASK_COORDINATOR_TIMING = timing
    settings.Q_CLUSTER = {"orm": "writer", "timeout": 60, "retry": retry}
    connection = SimpleNamespace(vendor="mysql", settings_dict={"OPTIONS": {"isolation_level": "read committed"}})
    with patch("powercrud.task_coordinator.checks.connections", {"writer": connection}):
        message = check_coordinator_database()[0]
    if expected is None:
        assert message.id == "task_coordinator.W001", "An exact fit must pass timing validation"
    else:
        assert message.id == "task_coordinator.E002" and expected in message.msg, "Reject the specific invalid timing setting"
