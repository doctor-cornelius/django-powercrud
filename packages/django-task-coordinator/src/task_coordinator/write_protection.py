"""Guard the transactions used by built-in async bulk writes."""

from contextlib import contextmanager
from hashlib import sha256

from django.apps import apps
from django.conf import settings
from django.db import connections, router, transaction

from .context import check_task_ownership, get_current_task
from .exceptions import AsyncConfigurationError

APP_NAME = "task_coordinator.write_guard"


class StopRequested(Exception):
    """Abort a covered write transaction at a cooperative checkpoint."""


def check_write_checkpoint(*, all_resources=False):
    """Check ownership and cooperative stop before writing or committing."""
    context = get_current_task()
    if context and context.lease and context.coordination_config and context.coordination_config.database_alias:
        from .database_execution import StopRequested as DatabaseStopRequested, check_attempt
        from .database_resources import ResourceContention

        context.lease.wait_for_checkpoint()
        database = context.lease.reservations
        try:
            check_attempt(database.alias, database.execution_id, context.lease.attempt)
        except DatabaseStopRequested:
            raise
        except ResourceContention:
            context.lease.reject_ownership()
        return
    check_task_ownership(all_resources=all_resources)
    if context and context.coordination_config and context.lease and context.lease.reservations.stop_requested(
        context.task_name, context.lease.attempt
    ):
        raise StopRequested("Stop requested.")


def guarded_handover_alias(config):
    """Resolve the live deployment policy for the shared resource key prefix."""
    policies = getattr(settings, "TASK_COORDINATOR_GUARDED_HANDOVER", {})
    prefix = config.resolved_key_prefixes()["conflict_model_prefix"]
    return policies.get(prefix)


def validate_write_protection(model, *, required=False):
    """Check the optional migration on the database where this model writes."""
    if not apps.is_installed(APP_NAME):
        if required:
            raise AsyncConfigurationError("The async write protection app is required by this queued job.")
        return False
    from .write_guard.models import WriteGuard

    alias = router.db_for_write(model)
    if WriteGuard._meta.db_table not in connections[alias].introspection.table_names():
        raise AsyncConfigurationError(
            f"Run the task_coordinator_write_guard migration on database {alias!r} before queuing bulk writes."
        )
    return True


def _guard_resources(alias, lease, model, ids):
    """Take the database write permit before allowing protected changes."""
    from .write_guard.models import WriteGuard

    table = WriteGuard.objects.using(alias)
    keys = {
        sha256(f"{model.lower()}:{pk}".encode()).hexdigest()
        for pk in ids
    }
    for key in sorted(keys):
        for _ in range(3):
            check_task_ownership()
            row, created = table.get_or_create(resource=key, defaults={"attempt": lease.attempt})
            if created or table.filter(resource=key, attempt=row.attempt).update(attempt=lease.attempt) == 1:
                break
        else:
            raise AsyncConfigurationError("Write ownership changed while acquiring database protection.")
        check_task_ownership()


@contextmanager
def bulk_write_transaction(model, ids, *, using):
    """Wrap covered bulk writes in the selected database transaction."""
    context = get_current_task()
    if context is None or context.lease is None:
        with transaction.atomic(using=using):
            yield
        return

    database_alias = context.coordination_config.database_alias if context.coordination_config else None
    if database_alias is not None:
        if using != database_alias or context.database_write is None:
            raise AsyncConfigurationError("Managed writes must use the coordinator write boundary.")
        with context.database_write():
            check_write_checkpoint()
            selected = tuple(ids() if callable(ids) else ids)
            context.protect_resources(model._meta.label_lower, selected)
            yield
            check_write_checkpoint(all_resources=True)
        return
    guard_enabled = apps.is_installed(APP_NAME)
    handover_alias = guarded_handover_alias(context.coordination_config) if context.coordination_config else None
    if handover_alias is not None and (not guard_enabled or handover_alias != using):
        raise AsyncConfigurationError("The write transaction cannot enforce the configured handover guards.")
    previous = context.protect_resources
    connection = connections[using]
    outermost = connection.get_autocommit()
    body_error = None

    def record_effects(effects, *, stopped=False):
        """Record the transaction outcome before worker-side reporting runs."""
        if not context.coordination_config:
            return
        if context.effects != "committed":
            context.effects = effects
            context.lease.reservations.record_effects(
                context.task_name, context.lease.attempt, effects, stopped=stopped,
            )

    try:
        with transaction.atomic(using=using):
            try:
                check_write_checkpoint()
                if guard_enabled:
                    def protect(label, resource_ids):
                        """Extend the same transaction to declared descendant resources."""
                        related_model = apps.get_model(label)
                        if router.db_for_write(related_model) != using:
                            raise AsyncConfigurationError("Protected bulk writes must use a single database.")
                        resource_ids = tuple(resource_ids)
                        _guard_resources(using, context.lease, label, resource_ids)
                        if handover_alias is not None:
                            reservations = context.lease.reservations
                            keys = [reservations.resource_key(label, pk) for pk in resource_ids]
                            reservations.record_write_guards(context.task_name, context.lease.attempt, using, keys)

                    context.protect_resources = protect
                    protect(model._meta.label_lower, ids() if callable(ids) else ids)
                yield
                check_write_checkpoint(all_resources=True)
            except BaseException as exc:
                body_error = exc
                raise
            transaction.on_commit(lambda: record_effects("committed"), using=using)
    except BaseException as exc:
        if outermost and exc is body_error and connection.connection is not None and not connection.needs_rollback:
            record_effects("rolled_back", stopped=isinstance(exc, StopRequested))
        raise
    finally:
        context.protect_resources = previous
