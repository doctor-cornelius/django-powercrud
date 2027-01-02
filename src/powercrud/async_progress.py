"""PowerCRUD progress polling responses."""

import json
import logging
import re

from django.http import JsonResponse
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods

log = logging.getLogger(__name__)


def requester(user):
    """Identify an authenticated Django user without retaining the user object."""
    if getattr(user, "is_authenticated", False) and getattr(user, "pk", None) is not None:
        return [user._meta.label_lower, str(user.pk)]
    return None


def can_access_task(manager, request, identity, action):
    """Check ownership or an explicit application grant for one action."""
    actor = requester(getattr(request, "user", None))
    return actor is not None and identity is not None and (
        actor == identity.execution.locator.get("requester")
        or manager.grant_async_task_access(request, identity, action) is True
    )


def read_pending_task(manager, task_name):
    """Read the owner and exact row identity of an unpromoted submission."""
    config = manager.get_coordination_config()
    if config.database_alias is None:
        return None, None
    from powercrud.task_coordinator.models import PendingAccess

    return PendingAccess.objects.using(config.database_alias).filter(
        namespace=config.key_namespace, task_key=task_name,
    ).values_list("pk", "principal").first() or (None, None)


def progress_view(*, manager_factory, template_name=None):
    """Build the existing progress response flow around an application factory."""
    @require_http_methods(["GET", "POST"])
    @csrf_protect
    def view(request):
        """Return an authorised and filtered observation."""
        def respond(data, *, status=200):
            """Prevent shared caches from retaining task responses."""
            return JsonResponse(data, status=status, headers={"Cache-Control": "no-store"})

        stopping = request.method == "POST" and request.POST.get("action") == "request_stop"
        task_name = request.POST.get("task_name") if stopping else request.GET.get("task_name") or request.POST.get("task_name")
        if not task_name:
            return respond({"error": "task_name required"}, status=400)
        try:
            denied = {"error": "Task not found"}
            actor = requester(getattr(request, "user", None))
            if actor is None:
                return respond(denied, status=404)
            manager = manager_factory()
            identity = manager.get_task_identity(task_name)
            pending = None
            if identity is None and not stopping:
                pending = read_pending_task(manager, task_name)
                if pending[0] is None and manager.get_coordination_config().database_alias is not None:
                    identity = manager.get_task_identity(task_name)
            disposition = None
            if stopping:
                if not can_access_task(manager, request, identity, "request_stop"):
                    return respond(denied, status=404)
                execution = request.POST.get("execution")
                attempt = request.POST.get("attempt")
                if not execution or attempt is None:
                    return respond({"error": "Stop target required"}, status=400)
                disposition = manager.request_task_stop(identity, execution, attempt or None)
            if identity is None:
                if pending is None or pending[1] != actor:
                    return respond(denied, status=404)
            elif not can_access_task(manager, request, identity, "view_progress"):
                if stopping:
                    observation = manager.get_task_observation(task_name, expected_identity=identity)
                    if manager.get_task_identity(task_name) != identity:
                        return respond(denied, status=404)
                    return respond({"stop_disposition": disposition, "lifecycle_status": observation.get("lifecycle_status")})
                return respond(denied, status=404)
            observation = manager.get_task_observation(task_name, cache_only=True, expected_identity=identity)
            current = manager.get_task_identity(task_name)
            if identity is None and current is not None and pending[0] is not None and request.method == "GET":
                identity = current
                if not can_access_task(manager, request, identity, "view_progress"):
                    return respond(denied, status=404)
                observation = manager.get_task_observation(task_name, cache_only=True, expected_identity=identity)
                current = manager.get_task_identity(task_name)
            if current != identity:
                return respond(denied, status=404)
            if identity is None and read_pending_task(manager, task_name) != pending:
                return respond(denied, status=404)
            try:
                unknown_elapsed = int(request.GET.get("unknown_elapsed_ms", "0"))
            except (TypeError, ValueError):
                unknown_elapsed = 0
            unknown_elapsed = max(0, min(unknown_elapsed, 30_000))
            lifecycle = observation.get("lifecycle_status")
            unknown_exhausted = lifecycle not in {"stop_requested", "recovery_pending"} and observation["status"] == manager.STATUSES.UNKNOWN and unknown_elapsed >= 30_000
            submission_rejected = observation["reason"] == "submission_rejected"
            details = observation["details"] or {}
            safe_details = {
                key: details[key] for key in ("processed_count", "total_count")
                if type(details.get(key)) is int and details[key] >= 0
            }
            if details.get("business_status") in ("success", "failed", "partial"):
                safe_details["business_status"] = details["business_status"]
            if identity is not None:
                extra = manager.get_async_progress_details(request, identity, observation)
                if isinstance(extra, dict) and extra:
                    try:
                        if len(json.dumps(extra, allow_nan=False).encode()) <= 4096:
                            safe_details["extra"] = extra
                    except (ValueError, TypeError):
                        log.warning("Progress details policy returned invalid JSON for task %s", task_name)
            progress = observation["progress"]
            starting_message = {
                "starting update": "Preparing records for update…",
                "starting delete": "Preparing records for deletion…",
            }.get(progress) if isinstance(progress, str) else None
            if not isinstance(progress, str) or not re.fullmatch(r"(?:updating|deleting): [0-9]+/[0-9]+", progress):
                progress = None
            reason = observation["reason"] if observation["reason"] in {
                "submission_rejected", "submission_uncertain", "confirmed_commit", "confirmed_rollback",
                "attempt_effects_unconfirmed", "covered_rollback", "progress_missing",
            } else None
            message = {
                "pending": "Preparing background task.",
                "in_progress": "Background task in progress.",
                "success": "Task completed.",
                "failed": "Task failed.",
            }.get(observation["status"])
            if observation["status"] == "in_progress" and starting_message:
                message = starting_message
            if lifecycle == "recovery_pending":
                message = "The background job stopped responding. Checking whether any changes were saved."
            elif lifecycle == "stop_requested" and not observation.get("outcome_unknown"):
                message = "Stop requested. Waiting for the worker to stop."
            elif lifecycle == "stopped":
                message = "Task stopped."
            elif submission_rejected:
                message = "The background task was not submitted."
            elif reason == "submission_uncertain":
                message = "Submission could not be confirmed."
            elif reason == "covered_rollback":
                message = "The guarded database writes rolled back. Wider effects are unknown."
            elif identity is None:
                message = "Waiting to submit after the database commits."
            response = {
                "task_name": task_name,
                "status": observation["status"],
                "terminal": observation["terminal"],
                "reason": reason,
                "progress": progress,
                "message": message,
                "execution_outcome": observation["execution_outcome"],
                "business_outcome": observation["business_outcome"],
                "outcome": safe_details,
                "finished_at": observation["finished_at"],
                "expires_at": observation["expires_at"],
                "poll_interval": 1000,
                "polling_stopped": unknown_exhausted or submission_rejected,
            }
            target = observation.get("stop_target")
            if target and can_access_task(manager, request, identity, "request_stop"):
                response["stop_target"] = target
            if lifecycle:
                response["lifecycle_status"] = lifecycle
                response["outcome_unknown"] = observation.get("outcome_unknown", False)
            if stopping:
                response["stop_disposition"] = disposition
                return respond(response)
            if submission_rejected:
                return respond(response, status=286)
            if unknown_exhausted:
                response["display_message"] = "Status currently unavailable"
                return respond(response, status=286)
            if observation["terminal"]:
                return respond(response, status=286)
            return respond(response)
        except Exception:
            log.exception("Error in progress view for task %s", task_name)
            return respond({"error": "Task status unavailable"}, status=500)

    return view
