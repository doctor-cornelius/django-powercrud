"""Guard the transactions used by built-in async bulk writes."""

from contextlib import contextmanager
from hashlib import sha256

from django.apps import apps
from django.db import connections, router, transaction

from ._coordinator.context import check_task_ownership, get_current_task
from ._coordinator.exceptions import AsyncConfigurationError

APP_NAME = "powercrud.contrib.async_write_protection"


def validate_write_protection(model, *, required=False):
    """Check the optional migration on the database where this model writes."""
    if not apps.is_installed(APP_NAME):
        if required:
            raise AsyncConfigurationError("The async write protection app is required by this queued job.")
        return False
    from .contrib.async_write_protection.models import WriteGuard

    alias = router.db_for_write(model)
    if WriteGuard._meta.db_table not in connections[alias].introspection.table_names():
        raise AsyncConfigurationError(
            f"Run the async_write_protection migration on database {alias!r} before queuing bulk writes."
        )
    return True


def _guard_resources(alias, lease, model, ids):
    """Take the database write permit before allowing protected changes."""
    from .contrib.async_write_protection.models import WriteGuard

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

    guard_enabled = apps.is_installed(APP_NAME)
    previous = context.protect_resources
    try:
        with transaction.atomic(using=using):
            check_task_ownership()
            if guard_enabled:
                def protect(label, resource_ids):
                    """Extend the same transaction to declared descendant resources."""
                    related_model = apps.get_model(label)
                    if router.db_for_write(related_model) != using:
                        raise AsyncConfigurationError("Protected bulk writes must use a single database.")
                    _guard_resources(using, context.lease, label, resource_ids)

                context.protect_resources = protect
                protect(model._meta.label_lower, ids() if callable(ids) else ids)
            yield
            check_task_ownership(all_resources=True)
    finally:
        context.protect_resources = previous
