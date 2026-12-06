"""Exercise coordinator backend configuration checks without live backends."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.core.checks import Error, Tags, Warning, registry

from task_coordinator.checks import check_coordinator_database


@pytest.mark.parametrize(
    ("vendor", "isolation", "locking", "nowait", "kind", "expected"),
    [
        ("postgresql", "psycopg", True, True, None, None),
        ("postgresql", None, True, True, Error, "IsolationLevel.READ_COMMITTED"),
        ("mysql", "read committed", True, True, Warning, "MySQL/MariaDB"),
        ("mysql", None, True, True, Error, "'read committed'"),
        ("mysql", "repeatable read", True, True, Error, "'read committed'"),
        ("microsoft", "READ COMMITTED", True, True, Warning, "SQL Server"),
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
    with patch("task_coordinator.checks.connections", {"writer": connection}):
        messages = check_coordinator_database()
    if kind is None:
        assert messages == [], "A verified PostgreSQL configuration must be silent"
        return
    assert len(messages) == 1 and isinstance(messages[0], kind), "The configured backend must report the expected severity"
    assert expected in messages[0].msg, "The message must identify the backend or setting to fix"
    assert messages[0].id == ("task_coordinator.W001" if kind is Warning else "task_coordinator.E002"), "Operators must have a stable check ID"
    if kind is Error:
        assert "POWERCRUD_SETTINGS['ASYNC_ENABLED'] = False" in messages[0].hint, "Explain the synchronous PowerCRUD option"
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
