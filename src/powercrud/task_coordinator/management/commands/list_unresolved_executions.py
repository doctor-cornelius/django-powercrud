"""Inspect unresolved database executions and their resource ownership."""

import json

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connections
from django.db.models import Q

from powercrud.task_coordinator.models import Attempt, Execution, Resource


class Command(BaseCommand):
    """List unresolved executions on the configured coordinator database."""

    help = "List unresolved executions and their held resources as JSON."

    def add_arguments(self, parser):
        """Allow an optional coordinator namespace filter."""
        parser.add_argument("--namespace")

    def handle(self, *, namespace=None, **options):
        """Read recovery evidence without changing admission or ownership."""
        alias = getattr(settings, "TASK_COORDINATOR_DATABASE_ALIAS", None)
        if not isinstance(alias, str) or alias not in connections:
            raise CommandError("Configure TASK_COORDINATOR_DATABASE_ALIAS before listing executions.")
        attempts = Attempt.objects.using(alias).filter(unresolved_at__isnull=False).values("pk")
        executions = Execution.objects.using(alias).filter(
            Q(current_attempt__in=attempts) | Q(state="closed", evidence__closure_reason="unresolved"),
        )
        if namespace is not None:
            executions = executions.filter(namespace=namespace)

        rows = []
        for execution in executions.order_by("namespace", "task_key"):
            if execution.evidence.get("released") or execution.evidence.get("outcome"):
                continue
            attempt = Attempt.objects.using(alias).filter(
                pk=execution.current_attempt, execution_id=execution.pk,
            ).first()
            expected = execution.evidence.get("resource_generation")
            initial = set(execution.evidence.get("initial_resources", ()))
            resources = Resource.objects.using(alias).filter(
                Q(execution_id=execution.pk) | Q(pk__in=initial),
            ).order_by("pk")
            ownership = [
                {
                    "key": row.pk, "execution": row.execution_id,
                    "generation": str(row.generation) if row.generation else None,
                    "matches": bool(expected and row.execution_id == execution.pk and str(row.generation) == expected),
                }
                for row in resources
            ]
            rows.append({
                "alias": alias, "namespace": execution.namespace, "task_key": execution.task_key,
                "execution": execution.pk, "attempt": execution.current_attempt,
                "state": execution.state, "closed_at": execution.closed_at,
                "unresolved_at": attempt.unresolved_at if attempt else None,
                "unresolved_deadline": attempt.unresolved_deadline if attempt else None,
                "attempt_missing": attempt is None,
                "expected_generation": expected, "resources": ownership,
                "missing_resource_evidence": "initial_resources" not in execution.evidence or expected is None,
                "missing_resource_keys": sorted(initial - {row["key"] for row in ownership}),
            })
        return json.dumps(rows, default=str, indent=2)
