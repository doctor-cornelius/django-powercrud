"""Validate database coordination capabilities at startup and at use."""

from django.conf import settings
from django.core.checks import Error, Warning
from django.db import connections

from .exceptions import AsyncConfigurationError


_READ_COMMITTED = {
    "mysql": ("read committed", "OPTIONS['isolation_level'] = 'read committed'"),
    "microsoft": ("read committed", "OPTIONS['isolation_level'] = 'READ COMMITTED'"),
    "mssql": ("read committed", "OPTIONS['isolation_level'] = 'READ COMMITTED'"),
}


def validate_database_capabilities(connection):
    """Require fail-fast row locking and the backend's Read Committed configuration."""
    features = connection.features
    if not features.has_select_for_update or not features.has_select_for_update_nowait:
        raise AsyncConfigurationError("Database coordination requires fail-fast row locking with select_for_update(nowait=True).")

    vendor = connection.vendor
    options = connection.settings_dict.get("OPTIONS", {})
    isolation = options.get("isolation_level")
    if vendor == "postgresql":
        from django.db.backends.postgresql.psycopg_any import IsolationLevel

        valid = isolation == IsolationLevel.READ_COMMITTED
        instruction = "Set OPTIONS['isolation_level'] = IsolationLevel.READ_COMMITTED."
    elif vendor == "oracle":
        valid = "isolation_level" not in options
        instruction = "Remove OPTIONS['isolation_level'] to use Oracle's Read Committed default."
    elif vendor in _READ_COMMITTED:
        expected, setting = _READ_COMMITTED[vendor]
        valid = isinstance(isolation, str) and isolation.strip().lower() == expected
        instruction = f"Set {setting}."
    else:
        raise AsyncConfigurationError(f"Database coordination does not recognise the Read Committed configuration for {vendor!r}.")
    if not valid:
        raise AsyncConfigurationError(f"Database coordination needs Read Committed. {instruction}")


def check_coordinator_database(app_configs=None, **kwargs):
    """Report invalid or unverified opt-in database settings without querying the schema."""
    alias = getattr(settings, "TASK_COORDINATOR_DATABASE_ALIAS", None)
    if alias is None:
        return []
    if not isinstance(alias, str) or alias not in connections:
        return [Error(
            "The task coordinator database alias is not configured in DATABASES.",
            hint="Set TASK_COORDINATOR_DATABASE_ALIAS to a configured writable database alias.",
            id="task_coordinator.E001",
        )]
    connection = connections[alias]
    try:
        validate_database_capabilities(connection)
    except AsyncConfigurationError as exc:
        return [Error(
            f"Coordinator database {alias!r}: {exc}",
            hint=(
                "Use a supported coordinator database. To use only synchronous PowerCRUD, unset "
                "TASK_COORDINATOR_DATABASE_ALIAS and set POWERCRUD_SETTINGS['ASYNC_ENABLED'] = False."
            ),
            id="task_coordinator.E002",
        )]
    if connection.vendor == "postgresql":
        return []
    name = {"mysql": "MySQL/MariaDB", "oracle": "Oracle", "microsoft": "SQL Server", "mssql": "SQL Server"}[connection.vendor]
    return [Warning(
        f"{name} is supported for database coordination but has not been verified by the project's tests.",
        id="task_coordinator.W001",
    )]
