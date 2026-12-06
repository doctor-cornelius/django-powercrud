from django.apps import AppConfig

from powercrud.logging import get_logger

log = get_logger(__name__)


class powercrudConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "powercrud"
    verbose_name = "powercrud"

    def ready(self):
        """Register coordinator worker signals when django-q2 is installed."""
        from django.apps import apps
        from powercrud._async_dependency import coordinator_available

        if coordinator_available and apps.is_installed("django_q"):
            from django.core.checks import Tags, register
            from task_coordinator.q2 import register_signals
            from .schedules import check_recovery_schedule

            register_signals()
            register(check_recovery_schedule, Tags.database)

    # def ready(self):
    #         # Example: ensure cleanup interval is reasonable
    #         interval = get_powercrud_setting('CLEANUP_SCHEDULE_INTERVAL')
    #         if interval < 60:
    #             raise ImproperlyConfigured("CLEANUP_SCHEDULE_INTERVAL must be >= 60 seconds")
