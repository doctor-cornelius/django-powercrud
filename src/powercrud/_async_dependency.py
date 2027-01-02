"""Check for the optional q2 dependency at explicit PowerCRUD async entry points."""

from importlib.util import find_spec

from .task_coordinator.exceptions import AsyncConfigurationError, AsyncDisabledError

__all__ = ["AsyncConfigurationError", "AsyncDisabledError", "require_q2"]


def require_q2():
    """Tell users how to enable background jobs before touching task state."""
    try:
        available = find_spec("django_q") is not None
    except (ImportError, ValueError):
        available = False
    if not available:
        raise AsyncConfigurationError("django-q2 is not installed; install django-powercrud[async].")
