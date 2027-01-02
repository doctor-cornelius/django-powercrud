from django.core.exceptions import ImproperlyConfigured

from powercrud._async_dependency import AsyncConfigurationError
from powercrud.logging import get_logger

log = get_logger(__name__)
RECOVERY_FUNCTION = "powercrud.schedules.cleanup_async_artifacts"


def recovery_schedule_defaults():
    """Return the q2 row settings for database recovery."""
    from django.conf import settings
    from django_q.models import Schedule
    from powercrud.task_coordinator.config import database_timing

    interval = database_timing(getattr(settings, "POWERCRUD_SETTINGS", {}).get("CONFLICT_TTL", 3600))["RECOVERY_INTERVAL"]
    minutes, seconds = divmod(interval, 60)
    if seconds:
        raise ImproperlyConfigured("Set RECOVERY_INTERVAL to a whole number of minutes for q2.")
    return {
        "schedule_type": Schedule.MINUTES, "minutes": minutes, "repeats": -1,
        "cluster": None, "args": None, "kwargs": None, "hook": None, "intended_date_kwarg": None,
    }


def check_recovery_schedule(app_configs=None, **kwargs):
    """Warn about a missing or invalid schedule on the requested q2 database."""
    from django.apps import apps
    from django.conf import settings
    from django.core.checks import Warning
    from django.db import DatabaseError, router

    if getattr(settings, "TASK_COORDINATOR_DATABASE_ALIAS", None) is None or not apps.is_installed("django_q"):
        return []
    from django_q.models import Schedule

    alias = router.db_for_write(Schedule)
    if alias not in (kwargs.get("databases") or ()):
        return []
    try:
        defaults = recovery_schedule_defaults()
        rows = list(Schedule.objects.using(alias).filter(func=RECOVERY_FUNCTION)[:2])
        if len(rows) == 1 and rows[0].next_run is not None and all(
            getattr(rows[0], field) == value for field, value in defaults.items()
        ) and getattr(settings, "Q_CLUSTER", {}).get("scheduler", True):
            return []
        message = "The q2 recovery schedule is missing or misconfigured."
    except ImproperlyConfigured as exc:
        message = str(exc)
    except DatabaseError:
        message = f"The q2 recovery schedule could not be checked on {alias!r}."
    return [Warning(
        message,
        hint="Apply q2 migrations, enable the default q2 scheduler and run pcrud_install_recovery_schedule. Resolve duplicate schedule rows first.",
        id="powercrud.W002",
    )]


def cleanup_async_artifacts():
    """
    Scheduled entry point for django-q2 to clean async artifacts.
    """
    from powercrud.async_manager import AsyncManager

    try:
        manager = AsyncManager()
    except (AsyncConfigurationError, ImproperlyConfigured) as exc:
        log.error("Async cleanup could not initialize: %s", exc)
        return
    summary = manager.cleanup_completed_tasks()
    cleaned = summary.get("cleaned", {})
    uncertain = summary.get("uncertain", {})
    failed = summary.get("failed", {})
    if cleaned:
        log.info("Scheduled cleanup removed %d task(s)", len(cleaned))
    if not cleaned and not uncertain and not failed:
        log.debug("Scheduled cleanup found no stale tasks")
    for task_key, detail in uncertain.items():
        log.warning("Scheduled cleanup left task %s unresolved: %s", task_key, detail)
    for task_key, detail in failed.items():
        log.error("Scheduled cleanup failed for %s: %s", task_key, detail)
