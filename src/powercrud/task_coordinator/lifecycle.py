"""Lifecycle evidence rules independent of the executor and cache."""

from dataclasses import replace


def unclaimed(reservation):
    """Require a matching zero-claim record before reporting never started."""
    count = reservation.get("attempt_count")
    return (
        type(count) is int
        and count == 0
        and reservation.get("attempt") is None
        and not reservation.get("was_running")
    )


def retry_permitted(effects, *, safe_replay):
    """Admit replay only with rollback evidence or explicit replay coverage."""
    return effects != "committed" and (effects == "rolled_back" or safe_replay is True)


def rollback_reason(locator):
    """Describe rollback without claiming anything about effects outside the guard."""
    if locator.get("supports_rollback_evidence") is True:
        return "confirmed_rollback"
    return "covered_rollback"


def retry_admission_open(job):
    """A stop or confirmed commit closes replay regardless of executor policy."""
    return not job.get("stop_request") and job.get("effects", {}).get(job.get("attempt")) != "committed"


def safely_ended(reservation):
    """Read matching, positive evidence that the current attempt has ended."""
    attempt = reservation.get("attempt")
    return attempt is not None and reservation.get("attempt_ended") == attempt


def stop_target(job):
    """Return an actionable target, with an empty attempt for first claim."""
    if job and not job.get("stop_request") and not job.get("terminal_completion"):
        if job["state"] == "queued" and unclaimed(job):
            return {"attempt": None}
        if job["state"] in {"running", "stopped"} and job.get("attempt") is not None:
            if job.get("effects", {}).get(job["attempt"]) != "committed":
                return {"attempt": job["attempt"]}
    return None


def request_stop(job, execution, attempt):
    """Decide stop acceptance on the same revision used for admission."""
    if not job or job.get("execution") != execution:
        return job, "stale"
    if job.get("stop_request") == {"attempt": attempt}:
        return job, "accepted"
    if stop_target(job) != {"attempt": attempt}:
        return job, "stale"
    updated = {**job, "stop_request": {"attempt": attempt}, "retryable": False, "retry_eligible": False}
    if attempt is None or job.get("retry_eligible") or job.get("retryable"):
        updated.update(state="closed", cleanup_pending=True, cleanup_mode="stop",
                       closed_reason="Stop requested")
        if job.get("effects", {}).get(attempt) == "rolled_back" and job.get("retry_failure"):
            updated["terminal_completion"] = replace(
                job["retry_failure"], finality=True, finality_reason="confirmed_rollback",
            )
    return updated, "accepted"


def stop_status(job, terminal, *, ownership_lost=False):
    """Read stop-related display state from lifecycle and transaction evidence."""
    if not job or not job.get("stop_request"):
        return None, False
    attempt = job.get("attempt")
    effects = job.get("effects", {}).get(attempt)
    if effects == "committed":
        return "completed", False
    if unclaimed(job):
        return "cancelled", False
    if effects == "rolled_back":
        if job.get("stop_rollback") == attempt:
            if job.get("released") and safely_ended(job):
                return "stopped", False
        elif terminal:
            return "failed", False
    return "stop_requested", effects is None and (ownership_lost or safely_ended(job) or job["state"] == "closed")
