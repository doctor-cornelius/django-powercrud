"""Minimal Django startup hook for standalone coordinator applications."""

from django.apps import AppConfig


class CoordinatorConfig(AppConfig):
    """Register coordinator q2 signals without loading PowerCRUD integration."""

    name = "powercrud.task_coordinator"
    label = "task_coordinator"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self):
        """Register configuration checks and connect signals when q2 is installed."""
        from django.apps import apps
        from django.core.checks import Tags, register

        from .checks import check_coordinator_database

        register(check_coordinator_database, Tags.database)

        if apps.is_installed("django_q"):
            from .q2 import register_signals

            register_signals()
