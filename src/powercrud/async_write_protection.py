"""PowerCRUD entry points for optional managed write protection."""

from django.db import transaction

from powercrud._async_dependency import coordinator_available

if coordinator_available:
    from task_coordinator.write_protection import (
        bulk_write_transaction,
        check_write_checkpoint,
    )
else:
    def check_write_checkpoint():
        """Allow synchronous writes without an installed coordinator."""

    def bulk_write_transaction(model, ids, *, using):
        """Wrap ordinary synchronous CRUD in its application transaction."""
        return transaction.atomic(using=using)
