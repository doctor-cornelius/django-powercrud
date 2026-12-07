"""Shared ORM resource locks for preparation and guarded writers."""

from contextlib import contextmanager
from hashlib import sha256
from queue import Empty, Queue
from threading import Thread
from uuid import uuid4

from django.db import DatabaseError, connections, transaction

from .models import CoordinationLock, Resource


RESOURCE_STATEMENT_BINDS = 500


class ResourceContention(Exception):
    """The requested resources could not be safely acquired."""


def resource_key(namespace, model_label, pk):
    """Encode the scoped model and primary key without delimiter ambiguity."""
    components = (namespace, model_label.lower(), str(pk))
    encoded = "".join(f"{len(component)}:{component}" for component in components)
    return sha256(encoded.encode()).hexdigest()


def resource_key_batches(keys, *, fixed_binds=0):
    """Yield resource keys in lock order within the statement bind budget."""
    ordered = sorted(set(keys))
    size = RESOURCE_STATEMENT_BINDS - fixed_binds
    for offset in range(0, len(ordered), size):
        yield ordered[offset:offset + size]


def _existing_resource_keys(resources, keys):
    """Read existing stable keys without using an unbounded IN list."""
    return {
        key
        for batch in resource_key_batches(keys)
        for key in resources.filter(pk__in=batch).values_list("pk", flat=True)
    }


def initialize_resources(alias, keys):
    """Create stable unowned rows in an independent outer transaction."""
    resources = Resource.objects.using(alias)
    keys = set(keys)
    existing = _existing_resource_keys(resources, keys)
    if keys == existing:
        return
    try:
        with transaction.atomic(using=alias, durable=True):
            CoordinationLock.objects.using(alias).select_for_update(nowait=True).get(pk=1)
            existing = _existing_resource_keys(resources, keys)
            resources.bulk_create(
                [Resource(key=key) for key in sorted(keys - existing)],
                batch_size=RESOURCE_STATEMENT_BINDS // len(Resource._meta.concrete_fields),
            )
    except DatabaseError as exc:
        raise ResourceContention("Could not initialize the requested resources.") from exc


def initialize_for_write(alias, keys, *, timeout=2):
    """Initialize missing rows independently of an already open application transaction."""
    keys = set(keys)
    if not transaction.get_connection(alias).in_atomic_block:
        initialize_resources(alias, keys)
        return
    existing = _existing_resource_keys(Resource.objects.using(alias), keys)
    missing = keys - existing
    if not missing:
        return
    result = Queue(maxsize=1)

    def initialize():
        """Publish the result after closing the helper connection."""
        error = None
        try:
            initialize_resources(alias, missing)
        except Exception as exc:
            error = exc
        finally:
            connections[alias].close()
            result.put(error)

    Thread(target=initialize, name="coordinator-resource-init", daemon=True).start()
    try:
        error = result.get(timeout=timeout)
    except Empty as exc:
        raise ResourceContention("Resource initialization did not finish in time.") from exc
    if error is not None:
        raise ResourceContention("Could not initialize resources on the helper connection.") from error


def lock_resources(alias, keys):
    """Lock existing resource rows for the remainder of the caller's transaction."""
    keys = set(keys)
    if not transaction.get_connection(alias).in_atomic_block:
        raise RuntimeError("Resource locks require an application transaction.")
    try:
        with transaction.atomic(using=alias):
            rows = []
            for batch in resource_key_batches(keys):
                rows.extend(
                    Resource.objects.using(alias)
                    .filter(pk__in=batch)
                    .order_by("pk")
                    .select_for_update(nowait=True)
                )
    except DatabaseError as exc:
        raise ResourceContention("Could not lock the requested resources.") from exc
    if len(rows) != len(keys):
        raise ResourceContention("One or more resource rows are missing.")
    return rows


def reserve_resources(alias, keys, execution_id):
    """Assign a common ownership generation after checking the full set."""
    rows = lock_resources(alias, keys)
    if any(row.execution_id is not None for row in rows):
        raise ResourceContention("One or more resources are already reserved.")
    generation = uuid4()
    for batch in resource_key_batches((row.pk for row in rows), fixed_binds=2):
        Resource.objects.using(alias).filter(pk__in=batch).update(execution_id=execution_id, generation=generation)
    return generation


def release_resources(alias, keys, execution_id, generation):
    """Clear ownership only when every row matches the expected generation."""
    rows = lock_resources(alias, keys)
    if any(row.execution_id != execution_id or row.generation != generation for row in rows):
        raise ResourceContention("Resource ownership has changed.")
    for batch in resource_key_batches((row.pk for row in rows), fixed_binds=2):
        Resource.objects.using(alias).filter(pk__in=batch).update(execution_id=None, generation=None)


@contextmanager
def ordinary_write(alias, keys, *, timeout=2):
    """Hold the shared resource locks from before loading through mutation."""
    keys = set(keys)
    initialize_for_write(alias, keys, timeout=timeout)
    with transaction.atomic(using=alias):
        rows = lock_resources(alias, keys)
        if any(row.execution_id is not None for row in rows):
            raise ResourceContention("One or more resources are already reserved.")
        yield
