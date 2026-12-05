"""Shared reservations, resource ownership, and attempt transitions."""

from hashlib import sha256
from time import time
from uuid import uuid4

from .cache_operations import ConditionalCache
from .lifecycle import request_stop, retry_admission_open, safely_ended, unclaimed


class ReservationError(RuntimeError):
    """The current reservation can no longer protect the requested work."""


class Reservations:
    """Use conditional cache records to coordinate independent processes."""

    def __init__(self, manager, *, cache=None):
        """Bind to the manager's effective cache, namespace, and lifetime."""
        self.manager = manager
        self.cache = manager.cache if cache is None else cache
        self.store = ConditionalCache(self.cache)
        self.registry = f"{manager.active_prefix}:v2"
        self.task_prefix = manager.conflict_prefix
        self.resource_prefix = manager.conflict_model_prefix
        self.ttl = manager.conflict_ttl

    @staticmethod
    def _key(prefix, kind, value):
        """Bound backend keys while retaining the effective namespace."""
        digest = sha256(f"{prefix}{value}".encode()).hexdigest()
        return f"coord:v2:{kind}:{digest}"

    def _task_key(self, task):
        """Locate the reservation record for the logical task."""
        return self._key(self.task_prefix, "task", task)

    def resource_key(self, model, pk):
        """Locate one normalized model resource without coercing its ID to an integer."""
        return self._key(self.resource_prefix, "resource", f"{model.lower()}:{pk}")

    def members(self):
        """Return a snapshot of active registry membership."""
        return set(self.store.get(self.registry) or {})

    def resources(self, task):
        """Return the resource keys retained for one reservation."""
        job = self.read(task)
        return job["resources"].keys() if job and job["state"] != "closed" else ()

    def read(self, task):
        """Read a reservation without running reconciliation or changing admission."""
        return self.store.get(self._task_key(task))

    def _membership(self, task, owner, add):
        """Change only the membership associated with this reservation."""
        def update(old):
            members = dict(old or {})
            if add:
                members[task] = owner
            elif members.get(task) == owner:
                members.pop(task)
            return members, None

        self.store.change(self.registry, update)

    @staticmethod
    def _live(job):
        """Treat the reservation deadline as independent of marker retention."""
        return job and job["state"] not in {"closed", "expired", "rejected"} and job["deadline"] > time()

    def running_lease_expired(self, job):
        """Observe a running attempt whose ownership deadline has passed."""
        return job["state"] == "running" and not self._live(job)

    def _create(self, task, execution=None, *, envelope_deadline=None, guarded_alias=None):
        """Create a reservation or reuse the current explicit direct reservation."""
        from .state import retired_key
        from .write_protection import guarded_handover_alias

        if execution is None and guarded_handover_alias(self.manager.get_coordination_config()) is not None:
            raise ReservationError("This namespace requires a managed writer with enforced database guards.")
        if self.cache.get(retired_key(self.manager.get_coordination_config(), task)) is not None:
            raise ReservationError("The task key has already been retired and cannot be reserved again.")
        if not self.ttl or self.ttl < 0:
            raise ReservationError("CONFLICT_TTL must be positive for managed reservations.")
        now = time()
        fresh = {
            "owner": uuid4().hex, "execution": execution, "state": "queued",
            "deadline": now + self.ttl, "resources": {}, "pending": None,
            "attempt": None, "attempt_count": 0,
        }
        if guarded_alias is not None:
            fresh["guarded_alias"] = guarded_alias
        if envelope_deadline is not None:
            fresh["envelope_deadline"] = envelope_deadline
            fresh["deadline"] = min(fresh["deadline"], envelope_deadline)

        def create(old):
            if self._live(old):
                if old["execution"] != execution:
                    raise ReservationError("The task key already has a reservation.")
                return old, old
            if old and old["execution"] is not None and old.get("cleanup_pending") is not False:
                raise ReservationError("The previous managed reservation has not finished cleanup.")
            if old and execution is not None and old["execution"] == execution:
                raise ReservationError("The reservation expired before registration.")
            return fresh, fresh

        return self.store.change(self._task_key(task), create)

    def prepare(self, task, execution, *, envelope_deadline=None, guarded_alias=None):
        """Reserve a task identity before queue delivery."""
        return self._create(task, execution, envelope_deadline=envelope_deadline, guarded_alias=guarded_alias)

    @staticmethod
    def _handover_key(key):
        """Keep handover markers separate from replaceable reservation owners."""
        return f"{key}:handover"

    @staticmethod
    def _handover_resolved(job):
        """Only matching transaction evidence or an override resolves a marker."""
        effects = job.get("effects", {}).get(job.get("attempt"))
        return effects in ("committed", "rolled_back") or bool(job.get("release_override"))

    def _handover_blocks(self, key, *, guarded_alias=None):
        """Check unresolved predecessors without changing either record."""
        for (task, token), alias in (self.store.get(self._handover_key(key)) or {}).items():
            if guarded_alias is not None and guarded_alias == alias:
                continue
            job = self.store.get(self._task_key(task))
            if not job or job["owner"] != token or not self._handover_resolved(job):
                return True
        return False

    def _write_handover(self, key, task, token, alias=None):
        """Add or remove only the marker for this original reservation."""
        def update(old):
            markers = dict(old or {})
            if alias is None:
                markers.pop((task, token), None)
            else:
                markers[task, token] = alias
            return markers or None, None

        self.store.change(self._handover_key(key), update)

    def clear_resolved_handover(self, task, job):
        """Retire markers after matching effects or an audited override."""
        if not job.get("handover_resources") or not self._handover_resolved(job):
            return
        for key in job["handover_resources"]:
            self._write_handover(key, task, job["owner"])

        def clear(current):
            if current and current["owner"] == job["owner"]:
                return {**current, "handover_resources": ()}, None
            return current, None

        self.store.change(self._task_key(task), clear)

    def _owner_live(self, owner):
        """Read whether a resource record still blocks another acquisition."""
        task, token, operation = owner
        task_key = self._task_key(task)
        job = self.store.get(task_key)
        if job is None:
            return True
        if job["owner"] != token or (job["execution"] is None and not self._live(job)):
            return False
        pending = job["pending"]
        return operation in job["resources"].values() or bool(pending and pending[0] == operation)

    def _release(self, key, owner):
        """Release only the exact acquisition recorded by this operation."""
        return self.store.change(key, lambda old: (None if old == owner else old, old == owner))

    def add(self, task, conflict_ids, *, attempt=None):
        """Journal a batch and acquire its resources with owner-safe rollback."""
        task_key = self._task_key(task)
        previous = self.store.get(task_key)
        if attempt is None and (previous is None or (not previous["execution"] and not self._live(previous))):
            self._create(task)
        legacy_keys = {
            self.resource_key(model, pk): f"{self.resource_prefix}{model}:{pk}"
            for model, ids in conflict_ids.items() for pk in ids
        }
        requested = tuple(legacy_keys)
        operation = uuid4().hex

        def begin(job):
            if not self._live(job) or job.get("state") == "terminal" or (attempt is not None and job["attempt"] != attempt):
                raise ReservationError("The task no longer owns a live reservation.")
            if job["pending"]:
                raise ReservationError("The task already has a resource acquisition in progress.")
            return {**job, "pending": (operation, requested)}, job

        job = self.store.change(task_key, begin)
        owner = (task, job["owner"], operation)
        acquired = {}
        committed = False
        try:
            for key in requested:
                def acquire(old):
                    if old is not None and self._owner_live(old):
                        return old, old if old[:2] == owner[:2] else None
                    if self.cache.get(legacy_keys[key]) is not None:
                        return old, None
                    if self._handover_blocks(key, guarded_alias=job.get("guarded_alias")):
                        return old, None
                    return owner, owner

                lock = self.store.change(key, acquire)
                if lock is None:
                    return False
                acquired[key] = lock[2]

            def finish(current):
                if not self._live(current) or current["pending"] != (operation, requested):
                    raise ReservationError("The reservation closed during resource acquisition.")
                return {
                    **current, "resources": {**current["resources"], **acquired}, "pending": None,
                }, True

            committed = self.store.change(task_key, finish)
            return committed
        finally:
            if not committed:
                for key in requested:
                    self._release(key, owner)

                def cancel(current):
                    if current and current["owner"] == owner[1] and current["pending"] == (operation, requested):
                        return {**current, "pending": None}, None
                    return current, None

                self.store.change(task_key, cancel)

    def register(self, task):
        """Publish membership for an already prepared or direct reservation."""
        job = self.store.get(self._task_key(task))
        if job is None or (not self._live(job) and not job["execution"]):
            job = self._create(task)
        if not self._live(job) or job.get("state") == "terminal":
            raise ReservationError("The reservation expired before active registration.")
        self._membership(task, job["owner"], True)
        current = self.store.get(self._task_key(task))
        if not self._live(current) or current["owner"] != job["owner"]:
            self._membership(task, job["owner"], False)
            raise ReservationError("The reservation closed during active registration.")

    def begin_close(self, task, *, execution=None, owner=None, mode="terminal", reason=None, override=None):
        """Return the closed journal and whether this call closed it."""
        def close(job):
            if not job or (owner is not None and job["owner"] != owner) or (
                execution is not None and job["execution"] not in (None, execution)
            ):
                return job, (None, False)
            if mode == "rejected" and (not unclaimed(job) or job.get("terminal_completion")):
                return job, (None, False)
            pending_handover = job.get("handover_resources") and not self._handover_resolved(job)
            if override and (not self.can_release(job) or pending_handover):
                job = {**job, "release_override": {
                    **override, "owner": job["owner"], "execution": job["execution"],
                    "attempt": job.get("attempt"), "uncertainty": "application effects unconfirmed",
                }}
            if job.get("state") == "closed" and "cleanup_pending" in job:
                return job, (job, False)
            closed = {
                **job,
                "state": "closed",
                "cleanup_pending": True,
                "cleanup_mode": mode,
                "closed_reason": job.get("closed_reason") or reason,
            }
            return closed, (closed, job.get("state") != "closed")

        return self.store.change(self._task_key(task), close)

    def can_release(self, job):
        """Require evidence that the matching reservation can safely be released."""
        return (
            job.get("execution") is None
            or unclaimed(job)
            or safely_ended(job)
            or bool(job.get("release_override"))
            or self._guarded_handover(job)
        )

    def _guarded_handover(self, job):
        """Require the current deployment policy and all recorded resource guards."""
        from .write_protection import guarded_handover_alias

        proof = job.get("write_guards")
        return bool(
            proof and job["state"] == "closed" and not job["pending"]
            and job.get("attempt") == proof["attempt"]
            and proof["alias"] == guarded_handover_alias(self.manager.get_coordination_config())
            and job["resources"].keys() <= proof["resources"]
        )

    def record_write_guards(self, task, attempt, alias, keys):
        """Retain positive evidence after database guards have been acquired."""
        def remember(job):
            if not job or job["state"] != "running" or job["attempt"] != attempt:
                raise ReservationError("The attempt lost admission while taking database guards.")
            proof = job.get("write_guards")
            resources = proof["resources"] if proof and proof["attempt"] == attempt and proof["alias"] == alias else set()
            return {**job, "write_guards": {
                "attempt": attempt, "alias": alias, "resources": resources.union(keys),
            }}, None

        self.store.change(self._task_key(task), remember)

    def accept_terminal(self, task, execution, completion):
        """Order one final outcome against force close in the reservation record."""
        def accept(job):
            if not job or job.get("execution") != execution:
                return job, None
            if job.get("attempt") != completion.attempt:
                return job, None
            existing = job.get("terminal_completion")
            if existing is not None:
                return job, existing
            if job.get("state") in {"closed", "expired"}:
                return job, None
            return {
                **job,
                "state": "terminal",
                "terminal_completion": completion,
            }, completion

        return self.store.change(self._task_key(task), accept)

    def request_stop(self, task, execution, attempt):
        """Order a user request against admission and return its disposition."""
        return self.store.change(self._task_key(task), lambda job: request_stop(job, execution, attempt))

    def stop_requested(self, task, attempt):
        """Check for a stop scoped to the current worker attempt."""
        job = self.store.get(self._task_key(task))
        return bool(job and job.get("attempt") == attempt and job.get("stop_request") == {"attempt": attempt})

    def record_effects(self, task, attempt, effects, *, stopped=False):
        """Store matching evidence without replacing previously confirmed effects."""
        def record(job):
            if not job or (job.get("attempt") != attempt and attempt not in job.get("admitted_attempts", ())):
                return job, False
            previous = job.get("effects", {}).get(attempt)
            if previous and previous != effects:
                return {**job, "conflicting_effects": (attempt, previous, effects)}, False
            updated = {**job, "effects": {**job.get("effects", {}), attempt: effects}}
            if stopped and job.get("stop_request") == {"attempt": attempt}:
                updated["stop_rollback"] = attempt
            return updated, True

        return self.store.change(self._task_key(task), record)

    def release_closed(self, task, *, execution=None, owner=None, remove_member=False):
        """Release journaled resource ownership without dropping retry evidence."""
        job = self.store.get(self._task_key(task))
        if (
            not job
            or job.get("state") != "closed"
            or not self.can_release(job)
            or (owner is not None and job["owner"] != owner)
            or (execution is not None and job.get("execution") not in (None, execution))
        ):
            return {"released": 0, "pending": 0}
        released = 0
        if self._guarded_handover(job) and not self._handover_resolved(job):
            def journal(current):
                if not current or current["owner"] != job["owner"] or not self._guarded_handover(current):
                    return current, None
                updated = {**current, "handover_resources": current.get("handover_resources") or tuple(current["resources"])}
                return updated, updated

            handover = self.store.change(self._task_key(task), journal)
            if handover is None:
                return {"released": 0, "pending": 0}
            for key in handover["handover_resources"]:
                self._write_handover(key, task, job["owner"], job["write_guards"]["alias"])
            current = self.store.get(self._task_key(task))
            if current and current["owner"] == job["owner"] and self._handover_resolved(current):
                for key in handover["handover_resources"]:
                    self._write_handover(key, task, job["owner"])
        for key, operation in tuple((job.get("resources") or {}).items()):
            released += bool(self._release(key, (task, job["owner"], operation)))
        pending = job.get("pending")
        pending_count = 0
        if pending:
            operation, keys = pending
            for key in keys:
                pending_count += bool(self._release(key, (task, job["owner"], operation)))
        if remove_member:
            self._membership(task, job["owner"], False)
        if job.get("stop_rollback") is not None and safely_ended(job) and not pending:
            def remember_release(current):
                """Record release only for the same closed reservation."""
                if current and current["owner"] == job["owner"] and current["state"] == "closed":
                    return {**current, "released": True}, None
                return current, None

            self.store.change(self._task_key(task), remember_release)
        return {"released": released, "pending": pending_count}

    def close(self, task, *, execution=None, remove_member=True, reason=None, mode="terminal"):
        """Close and release a reservation while retaining legacy direct behavior."""
        job, _ = self.begin_close(task, execution=execution, reason=reason, mode=mode)
        if job is None or not self.can_release(job):
            return False
        self.release_closed(task, execution=execution, owner=job["owner"], remove_member=remove_member)
        return True

    def finish_cleanup(self, task, execution=None, *, owner=None):
        """Mark artifact removal complete after all cleanup writes succeeded."""
        def finish(job):
            if not job or job.get("state") != "closed" or not self.can_release(job):
                return job, False
            if owner is not None and job["owner"] != owner:
                return job, False
            if execution is not None and job.get("execution") not in (None, execution):
                return job, False
            return {**job, "cleanup_pending": False, "resources": {}, "pending": None}, True

        return bool(self.store.change(self._task_key(task), finish))

    def invalidate_expired_queued(self, task, execution, *, owner=None):
        """Close only an expired reservation that never reached a worker."""
        def invalidate(job):
            if (
                not job
                or job.get("execution") != execution
                or (owner is not None and job["owner"] != owner)
                or job.get("state") not in {"queued", "expired"}
                or not unclaimed(job)
                or job.get("deadline", 0) > time()
            ):
                return job, None
            closed = {
                **job, "state": "closed", "cleanup_pending": True,
                "cleanup_mode": "expiry", "closed_reason": "reservation expired before worker start",
            }
            return closed, closed

        return self.store.change(self._task_key(task), invalidate)

    def close_unresolved(self, task, execution, owner):
        """Expire reconciliation without converting uncertainty into a result."""
        def close(job):
            if (
                not job or job["execution"] != execution or job["owner"] != owner
                or job["state"] not in {"running", "stopped", "expired", "rejected"}
                or unclaimed(job)
            ):
                return job, None
            ended_at = job.get("ended_at")
            close_at = job["deadline"] + self.ttl if ended_at is None else ended_at + 2 * self.ttl
            if time() < close_at:
                return job, None
            updated = {
                **job, "state": "closed", "cleanup_pending": True,
                "cleanup_mode": "reconciliation", "closed_reason": "Reconciliation deadline passed with effects unconfirmed.",
            }
            return updated, updated

        return self.store.change(self._task_key(task), close)

    def conflicts(self, model, pk):
        """Read the current owner of an object, including retained legacy markers."""
        return self.owner(model, pk) is not None or self._handover_blocks(self.resource_key(model, pk)) or (
            self.cache.get(f"{self.resource_prefix}{model}:{pk}") is not None
        )

    def owner(self, model, pk):
        """Read the logical owner of one live reservation."""
        owner = self.store.get(self.resource_key(model, pk))
        return owner[0] if owner is not None and self._owner_live(owner) else None

    def claim(self, task, execution, retry, max_attempts, *, envelope_deadline=None, classify_delivery=False):
        """Classify and claim using the same revision of the reservation."""
        attempt = uuid4().hex

        def claim(job):
            """Decide against the current revision before changing admission."""
            if not job or job["execution"] != execution:
                return job, ("recovery" if classify_delivery else "suppressed", None)
            if job["state"] == "running" and self._live(job):
                return job, ("suppressed", None)
            if (
                job.get("envelope_deadline") != envelope_deadline
                or classify_delivery and (
                    type(envelope_deadline) not in (float, int)
                    or not 0 < envelope_deadline < float("inf")
                )
            ):
                return job, ("recovery" if classify_delivery else "suppressed", None)
            if job["state"] == "running":
                return job, ("expired_running", None)
            if job["state"] in {"closed", "rejected", "terminal"}:
                if classify_delivery and (safely_ended(job) or unclaimed(job)):
                    return job, ("receipt_safe", None)
                return job, ("suppressed", None)
            if job.get("stop_request"):
                return job, ("suppressed", None)
            now = time()
            if not self._live(job) or (envelope_deadline is not None and now >= envelope_deadline):
                disposition = "expired" if unclaimed(job) else "expired_running"
                if disposition == "expired_running":
                    return job, (disposition, None)
                return {**job, "state": "rejected"}, (disposition, None)
            if job["state"] == "stopped" and (
                not retry or not job["retryable"] or (max_attempts and job["attempt_count"] >= max_attempts)
                or not retry_admission_open(job)
            ):
                return job, ("suppressed", None)
            history = job.get("admitted_attempts", ())
            if not history and job.get("attempt") is not None:
                history = (job["attempt"],)
            return {
                **job, "state": "running", "attempt": attempt, "attempt_count": job["attempt_count"] + 1,
                "deadline": now + self.ttl, "attempt_ended": None, "ended_at": None,
                "retry_failure": None,
                "admitted_attempts": (*history, attempt),
            }, ("claimed", attempt)

        return self.store.change(self._task_key(task), claim)

    def renew(self, task, attempt):
        """Confirm both the attempt and every recorded resource before extending it."""
        def renew(job):
            if not self._live(job) or job["state"] != "running" or job["attempt"] != attempt:
                return job, False
            for key, operation in job["resources"].items():
                if self.store.get(key) != (task, job["owner"], operation):
                    return job, False
            return {**job, "deadline": time() + self.ttl}, True

        return self.store.change(self._task_key(task), renew)

    def owns(self, task, attempt, *, all_resources=True):
        """Verify a live attempt and the exact resource versions it owns."""
        job = self.store.get(self._task_key(task))
        if not self._live(job) or job["state"] != "running" or job["attempt"] != attempt:
            return False
        if all_resources and any(
            self.store.get(key) != (task, job["owner"], operation)
            for key, operation in job["resources"].items()
        ):
            return False
        return self._live(job)

    def accepts_result(self, task, attempt):
        """Check whether the result still belongs to this reservation's attempt."""
        job = self.store.get(self._task_key(task))
        return bool(job and job["attempt"] == attempt)

    def is_closed(self, task, execution=None):
        """Check whether the retained execution has already been force-closed."""
        job = self.store.get(self._task_key(task))
        return bool(
            job
            and job.get("state") == "closed"
            and (execution is None or job.get("execution") == execution)
        )

    def stop(self, task, attempt, *, retryable, max_attempts=0, failure=None):
        """Record a confirmed stop without changing a different running attempt."""
        def stop(job):
            if job and attempt is not None and job["state"] in {"closed", "terminal"} and job["attempt"] == attempt:
                return {**job, "attempt_ended": attempt}, (False, False)
            if job and job["state"] == "running" and job["attempt"] == attempt:
                can_retry = (
                    retryable and retry_admission_open(job)
                    and (not max_attempts or job["attempt_count"] < max_attempts)
                )
                deadline = job["deadline"]
                ended_at = time()
                if job.get("envelope_deadline") is not None:
                    deadline = min(ended_at + self.ttl, job["envelope_deadline"])
                return {
                    **job, "state": "stopped", "retry_eligible": can_retry, "retryable": False,
                    "deadline": deadline, "attempt_ended": attempt, "ended_at": ended_at,
                    "retry_failure": failure if can_retry else None,
                }, (True, can_retry)
            return job, (False, False)

        return self.store.change(self._task_key(task), stop)

    def allow_retry(self, task, attempt):
        """Permit a retry after q2 observes the stopped attempt's failure."""
        def observed(job):
            if (
                self._live(job) and job["state"] == "stopped"
                and job["attempt"] == attempt and job["retry_eligible"]
                and retry_admission_open(job)
            ):
                return {**job, "retryable": True}, None
            return job, None

        self.store.change(self._task_key(task), observed)
