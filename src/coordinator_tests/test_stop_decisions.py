"""Store-independent scenarios for the authorised stop lifecycle."""

import pytest

from powercrud.task_coordinator.lifecycle import request_stop, stop_status, stop_target


@pytest.fixture
def running():
    """Represent a matching execution with one admitted attempt."""
    return {"state": "running", "execution": "job", "attempt": "first", "attempt_count": 1}


def test_stale_first_claim_and_retry_targets(running):
    """Only the currently issued attempt can accept a stop."""
    for execution, attempt in (("job", None), ("old", "first"), ("job", "old")):
        assert request_stop(running, execution, attempt) == (running, "stale"), "Stale requests must leave admission untouched"
    stopped, disposition = request_stop(running, "job", "first")
    assert disposition == "accepted" and stop_target(stopped) is None, "Acceptance must remove the action"
    assert request_stop(stopped, "job", "first") == (stopped, "accepted"), "A repeated stop must be idempotent"


@pytest.mark.parametrize(("evidence", "terminal", "lost", "expected"), [
    ({}, None, False, ("stop_requested", False)),
    ({}, None, True, ("stop_requested", True)),
    ({"effects": {"first": "committed"}}, None, False, ("completed", False)),
    ({"effects": {"first": "rolled_back"}}, {"status": "failed"}, False, ("failed", False)),
    ({"effects": {"first": "rolled_back"}, "stop_rollback": "first"}, {"status": "failed"}, False, ("stop_requested", False)),
    ({"effects": {"first": "rolled_back"}, "stop_rollback": "first", "released": True, "attempt_ended": "first"}, None, False, ("stopped", False)),
])
def test_stop_status_requires_matching_effects_and_release(running, evidence, terminal, lost, expected):
    """Report only what the transaction and release evidence establish."""
    stopped, _ = request_stop(running, "job", "first")
    assert stop_status({**stopped, **evidence}, terminal, ownership_lost=lost) == expected, "Status must follow the evidence"
