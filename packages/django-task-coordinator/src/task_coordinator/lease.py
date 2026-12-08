"""Worker-side lease renewal and write checkpoints."""

from threading import Event, Thread
from time import monotonic

from django.db import connections

from .exceptions import ReservationError


class WorkerLease:
    """Renew a reservation while the callable holds the current attempt token."""

    def __init__(self, manager, task, attempt, confirmed_at, *, reservation_factory, ttl):
        """Start with a lease already confirmed by the caller."""
        self._reservation_factory = reservation_factory
        self.reservations = reservation_factory()
        self.task = task
        self.attempt = attempt
        self.ttl = ttl
        self.cutoff = confirmed_at + 0.9 * self.ttl
        self.stopping = Event()
        self.wake = Event()
        self.available = Event()
        self.available.set()
        self.lost = Event()
        self.thread = Thread(target=self._run, name="powercrud-lease", daemon=True)
        self.thread.start()

    def _run(self):
        """Renew on a separate connection and retry within the confirmed window."""
        interval = self.ttl / 3
        reservations = self._reservation_factory()
        try:
            while not self.stopping.is_set():
                self.wake.wait(interval)
                self.wake.clear()
                if self.stopping.is_set():
                    break
                started = monotonic()
                if started >= self.cutoff:
                    break
                try:
                    renewed = reservations.renew(self.task, self.attempt)
                except Exception:
                    self.available.clear()
                    interval = min(self.ttl / 12, max(0, self.cutoff - monotonic()))
                    continue
                if not renewed or monotonic() >= self.cutoff:
                    break
                self.cutoff = started + 0.9 * self.ttl
                self.available.set()
                interval = self.ttl / 3
        finally:
            if not self.stopping.is_set():
                self.lost.set()
            self.available.set()
            connections.close_all()

    def check(self, *, all_resources=False):
        """Pause through uncertain renewal and fail when ownership cannot be verified."""
        while not self.lost.is_set() and monotonic() < self.cutoff:
            if not self.available.wait(max(0, self.cutoff - monotonic())):
                break
            try:
                owns = self.reservations.owns(self.task, self.attempt, all_resources=all_resources)
            except Exception:
                self.available.clear()
                self.wake.set()
                continue
            if owns and self.available.is_set() and not self.lost.is_set() and monotonic() < self.cutoff:
                return
            if owns and not self.lost.is_set():
                continue
            break
        self.lost.set()
        raise ReservationError("The background task lost its reservation.")

    def wait_for_checkpoint(self):
        """Wait for local lease confirmation before the writer checks the database."""
        while not self.lost.is_set() and monotonic() < self.cutoff:
            if not self.available.wait(max(0, self.cutoff - monotonic())):
                break
            if self.available.is_set() and not self.lost.is_set() and monotonic() < self.cutoff:
                return
        self.reject_ownership()

    def reject_ownership(self):
        """Mark definitive loss using the normal lease failure classification."""
        self.lost.set()
        raise ReservationError("The background task lost its reservation.")

    def close(self):
        """Ask the renewal thread to stop before the attempt is marked stopped."""
        self.stopping.set()
        self.wake.set()
