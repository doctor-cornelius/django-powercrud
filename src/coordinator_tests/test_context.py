"""Tests for reusable task context and transaction-bound descendant locks."""

import pytest

from powercrud.task_coordinator.context import (
    get_current_task,
    register_descendant_conflicts,
    skip_nested_async,
    task_context,
)
from powercrud.task_coordinator.exceptions import DescendantConflictError


def test_task_context_sets_and_resets():
    assert get_current_task() is None, "No task context should exist before entry"
    with task_context("task-123", "module.Manager"):
        current = get_current_task()
        assert current.task_name == "task-123", "Context should expose the current task name"
        assert current.manager_class_path == "module.Manager", "Context should preserve manager identity"
        assert skip_nested_async() is True, "Nested async work should be suppressed in context"
    assert get_current_task() is None, "Context should reset after leaving its block"
    assert skip_nested_async() is False, "Nested async work should resume outside its block"


def test_nested_task_context_restores_parent_context():
    """A nested scope restores the original manager and task metadata."""
    parent_manager = object()
    child_manager = object()
    with task_context("parent", manager=parent_manager):
        with task_context("child", manager=child_manager):
            assert get_current_task().manager is child_manager
        assert get_current_task().task_name == "parent"
        assert get_current_task().manager is parent_manager
    assert get_current_task() is None


def test_register_descendant_conflicts_without_context():
    """An ordinary synchronous caller has no descendant reservation to extend."""
    register_descendant_conflicts("coordinator_testapp.Book", [1, 2])
    assert get_current_task() is None, "Descendant registration must leave synchronous calls unbound"


def test_register_descendant_conflicts_uses_transaction_guard():
    """Resolve the model label and preserve typed identifiers for the active guard."""
    added = []
    with task_context("task-abc"):
        get_current_task().protect_resources = lambda label, ids: added.append((label, ids))
        register_descendant_conflicts("coordinator_testapp.Book", [1, "2", None])
    assert added == [("coordinator_testapp.book", {1, "2"})], "Pass typed IDs to the open transaction guard"


def test_descendant_registration_refuses_work_outside_the_guard():
    """Require the active database write boundary for descendant registration."""
    with task_context("parent"), pytest.raises(DescendantConflictError, match="open coordinator transaction"):
        register_descendant_conflicts("coordinator_testapp.Book", ["uuid-pk"])
