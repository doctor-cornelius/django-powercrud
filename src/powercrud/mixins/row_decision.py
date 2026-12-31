"""Shared authorization for built-in row mutations."""

from dataclasses import dataclass

from django.http import HttpResponse
from django.utils.html import format_html

from powercrud.logging import get_logger

log = get_logger(__name__)


@dataclass(frozen=True)
class RowDecision:
    """Describe an authorization decision and its user-visible reason."""

    allowed: bool
    permission_denied: bool = False
    reason: str | None = None


def decide_row(view, request, obj, operation):
    """Check permission and workflow policy for an already scoped object."""
    permission = getattr(view, f"has_power_{operation}_permission", None)
    try:
        if permission is not None and not permission(request, obj):
            return RowDecision(False, permission_denied=True)
    except Exception:
        log.exception("Could not check %s permission", operation)
        return RowDecision(False, permission_denied=True)

    rule = getattr(view, f"can_{operation}_object", None)
    try:
        if rule is None or rule(obj, request):
            return RowDecision(True)
    except Exception:
        log.exception("Could not check %s row rule", operation)
        return RowDecision(False)

    get_reason = getattr(view, f"get_{operation}_disabled_reason", None)
    try:
        return RowDecision(False, reason=get_reason(obj, request) if get_reason else None)
    except Exception:
        log.exception("Could not get %s refusal reason", operation)
        return RowDecision(False)


def row_refusal_response(view, request, obj, operation):
    """Render a refusal when the shared row decision blocks a single action."""
    decision = decide_row(view, request, obj, operation)
    if decision.allowed:
        return None
    if decision.permission_denied:
        return view.handle_power_permission_denied(request, operation, obj=obj)
    reason = decision.reason or f"This record does not allow {operation}."
    return HttpResponse(
        format_html('<div role="alert">{}</div>', reason),
        status=200 if getattr(request, "htmx", False) else 403,
    )
