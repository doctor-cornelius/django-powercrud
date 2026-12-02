"""Optional coordinator dependency at the PowerCRUD boundary."""

from django.core.exceptions import ImproperlyConfigured

try:
    import task_coordinator
except ModuleNotFoundError as error:
    if error.name != "task_coordinator":
        raise
    task_coordinator = None

coordinator_available = task_coordinator is not None

if coordinator_available:
    from task_coordinator.exceptions import AsyncConfigurationError, AsyncDisabledError
else:
    class AsyncConfigurationError(ImproperlyConfigured):
        """Report async configuration errors in a synchronous installation."""

    class AsyncDisabledError(AsyncConfigurationError):
        """Report a disabled asynchronous launch."""


def require_coordinator():
    """Report how to enable async support before any task state is accessed."""
    if not coordinator_available:
        raise AsyncConfigurationError(
            "django-task-coordinator is not installed; install django-powercrud[async]."
        )
