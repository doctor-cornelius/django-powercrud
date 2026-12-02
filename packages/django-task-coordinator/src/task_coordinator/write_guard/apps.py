"""Application identity for the opt-in guarded-write schema."""

from django.apps import AppConfig


class WriteGuardConfig(AppConfig):
    """Register the optional WriteGuard model and its migrations."""

    name = "task_coordinator.write_guard"
    label = "task_coordinator_write_guard"
