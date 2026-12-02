"""PowerCRUD entry points for optional managed write protection."""

from django.db import transaction

from powercrud._async_dependency import coordinator_available, require_coordinator

if coordinator_available:
    from task_coordinator.write_protection import (
        APP_NAME,
        bulk_write_transaction,
        validate_write_protection,
    )
else:
    def bulk_write_transaction(model, ids, *, using):
        """Wrap ordinary synchronous CRUD in its application transaction."""
        return transaction.atomic(using=using)

    def validate_write_protection(model, *, required=False):
        """Report the missing dependency if managed protection is requested."""
        require_coordinator()
