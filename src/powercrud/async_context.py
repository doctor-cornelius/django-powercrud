"""PowerCRUD compatibility exports for coordinator task context."""

from powercrud._async_dependency import coordinator_available, require_coordinator

if coordinator_available:
    from task_coordinator.context import (
        TaskContext,
        _task_context,
        check_task_ownership,
        get_current_task,
        skip_nested_async,
        task_context,
    )
    from task_coordinator.exceptions import DescendantConflictError
else:
    def get_current_task():
        """A synchronous installation has no managed task context."""
        return None

    def check_task_ownership(*, all_resources=False):
        """Leave ordinary synchronous writes independent of async ownership."""

    def skip_nested_async():
        """Report that this call stack is outside managed async work."""
        return False

    def task_context(*args, **kwargs):
        """Require the coordinator before a caller can bind task context."""
        require_coordinator()


def register_descendant_conflicts(model_path, ids):
    """Register descendant locks with the legacy public base manager."""
    if not coordinator_available:
        return
    from task_coordinator.context import register_descendant_conflicts as register

    def manager_factory():
        """Resolve the public base manager at call time for legacy overrides."""
        from powercrud.async_manager import AsyncManager

        return AsyncManager()

    return register(model_path, ids, manager_factory=manager_factory)


__all__ = [
    "task_context",
    "check_task_ownership",
    "get_current_task",
    "skip_nested_async",
    "register_descendant_conflicts",
]
if coordinator_available:
    __all__ += ["TaskContext", "DescendantConflictError"]
