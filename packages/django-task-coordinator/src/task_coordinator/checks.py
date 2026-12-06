"""Validate database coordination capabilities at startup and at use."""

from django.conf import settings
from django.core.checks import Error, Warning
from django.db import DatabaseError, connections

from .exceptions import AsyncConfigurationError
from .config import database_timing, q2_cluster_for_queue, validate_orm_timing


_READ_COMMITTED = {
    "mysql": ("read committed", "OPTIONS['isolation_level'] = 'read committed'"),
    "microsoft": ("read committed", "OPTIONS['isolation_level'] = 'READ COMMITTED'"),
    "mssql": ("read committed", "OPTIONS['isolation_level'] = 'READ COMMITTED'"),
}


def validate_database_capabilities(connection):
    """Require fail-fast row locking and the backend's Read Committed configuration."""
    validate_database_features(connection)
    validate_database_settings(connection)


def validate_database_features(connection):
    """Check row locks on the live backend."""
    features = connection.features
    if not features.has_select_for_update or not features.has_select_for_update_nowait:
        raise AsyncConfigurationError("Database coordination requires fail-fast row locking with select_for_update(nowait=True).")


def validate_database_settings(connection):
    """Validate isolation without accessing the database."""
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
        if vendor == "sqlite":
            raise AsyncConfigurationError("Database coordination requires fail-fast row locking.")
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
    legacy = getattr(settings, "POWERCRUD_SETTINGS", {})
    legacy = legacy if isinstance(legacy, dict) else {}
    notices = [
        Warning(message, id=check_id)
        for name, message, check_id in (
            ("CONFLICT_TTL", "CONFLICT_TTL is deprecated for database coordination. Set TASK_COORDINATOR_TIMING['QUEUE_WAIT'].", "task_coordinator.W003"),
            ("CLEANUP_GRACE_PERIOD", "CLEANUP_GRACE_PERIOD is ignored for database coordination. Set TASK_COORDINATOR_TIMING['UNRESOLVED_LIMIT'].", "task_coordinator.W004"),
            ("MAX_TASK_DURATION", "MAX_TASK_DURATION is ignored for database coordination. Set the execution timeout in Q_CLUSTER.", "task_coordinator.W005"),
        )
        if name in legacy
    ]
    try:
        validate_database_settings(connection)
        database_timing(legacy.get("CONFLICT_TTL", 3600))
        cluster = getattr(settings, "Q_CLUSTER", {})
        validate_orm_timing(cluster)
        if isinstance(cluster.get("ALT_CLUSTERS"), dict):
            for queue in cluster["ALT_CLUSTERS"]:
                validate_orm_timing(q2_cluster_for_queue(cluster, queue))
        if alias in (kwargs.get("databases") or ()):
            validate_database_features(connection)
    except DatabaseError:
        return notices + [Warning(
            f"Coordinator database {alias!r}: capabilities could not be verified.",
            id="task_coordinator.W002",
        )]
    except AsyncConfigurationError as exc:
        return [Error(
            f"Coordinator database {alias!r}: {exc}",
            hint=(
                ("Set OPTIONS['isolation_level'] = 'read committed' explicitly. " if connection.vendor == "mysql" else "")
                + "Use a supported coordinator database. To use only synchronous PowerCRUD, unset "
                "TASK_COORDINATOR_DATABASE_ALIAS and set POWERCRUD_SETTINGS['ASYNC_ENABLED'] = False."
            ),
            id="task_coordinator.E002",
        )]
    if connection.vendor == "postgresql":
        return notices
    name = {"mysql": "MySQL/MariaDB", "oracle": "Oracle", "microsoft": "SQL Server", "mssql": "SQL Server"}[connection.vendor]
    return notices + [Warning(
        f"{name} is supported for database coordination but has not been verified by the project's tests.",
        id="task_coordinator.W001",
    )]
