"""Guard the transactions used by built-in async bulk writes."""

from contextlib import contextmanager
from django.db import transaction

from .context import get_current_task
from .exceptions import AsyncConfigurationError

def check_write_checkpoint():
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


@contextmanager
def bulk_write_transaction(model, ids, *, using):
    """Wrap covered bulk writes in the selected database transaction."""
    context = get_current_task()
    if context is None or context.lease is None:
        with transaction.atomic(using=using):
            yield
        return

    database_alias = context.coordination_config.database_alias if context.coordination_config else None
    if database_alias is None or using != database_alias or context.database_write is None:
        raise AsyncConfigurationError("Managed writes must use the coordinator write boundary.")
    with context.database_write():
        check_write_checkpoint()
        selected = tuple(ids() if callable(ids) else ids)
        context.protect_resources(model._meta.label_lower, selected)
        yield
        check_write_checkpoint()
