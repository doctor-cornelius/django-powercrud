from django.core.exceptions import ImproperlyConfigured

from powercrud._coordinator.exceptions import AsyncConfigurationError
from powercrud.logging import get_logger

log = get_logger(__name__)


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
