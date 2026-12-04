"""Lifecycle evidence rules independent of the executor and cache."""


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


def safely_ended(reservation):
    """Read matching, positive evidence that the current attempt has ended."""
    attempt = reservation.get("attempt")
    return attempt is not None and reservation.get("attempt_ended") == attempt
