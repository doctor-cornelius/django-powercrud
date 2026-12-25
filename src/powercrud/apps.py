from django.apps import AppConfig

from powercrud.logging import get_logger

log = get_logger(__name__)


def check_async_database_alias(app_configs=None, **kwargs):
    """Require a coordinator database when PowerCRUD enables async launches."""
    from django.conf import settings
    from django.core.checks import Error

    configured = getattr(settings, "POWERCRUD_SETTINGS", None)
    if (
        isinstance(configured, dict)
        and configured.get("ASYNC_ENABLED") is True
        and getattr(settings, "TASK_COORDINATOR_DATABASE_ALIAS", None) is None
    ):
        return [Error(
            "PowerCRUD background coordination requires a database alias.",
            hint="Set TASK_COORDINATOR_DATABASE_ALIAS or disable POWERCRUD_SETTINGS['ASYNC_ENABLED'].",
            id="powercrud.E001",
        )]
    return []


class powercrudConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "powercrud"
    verbose_name = "powercrud"

    def ready(self):
        """Register coordinator worker signals when django-q2 is installed."""
        from django.apps import apps
        from django.core.checks import Tags, register
        from powercrud._async_dependency import coordinator_available

        register(check_async_database_alias, Tags.database)
        if coordinator_available and apps.is_installed("django_q"):
            from task_coordinator.q2 import register_signals
            from .schedules import check_recovery_schedule

            register_signals()
            register(check_recovery_schedule, Tags.database)
