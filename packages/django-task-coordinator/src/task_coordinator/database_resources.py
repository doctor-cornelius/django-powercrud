"""Shared ORM resource locks for preparation and guarded writers."""

from hashlib import sha256
from uuid import uuid4

from django.db import DatabaseError, transaction

from .models import CoordinationLock, Resource


class ResourceContention(Exception):
    """The requested resources could not be safely acquired."""


def resource_key(namespace, model_label, pk):
    """Encode the scoped model and primary key without delimiter ambiguity."""
    components = (namespace, model_label.lower(), str(pk))
    encoded = "".join(f"{len(component)}:{component}" for component in components)
    return sha256(encoded.encode()).hexdigest()


def initialize_resources(alias, keys):
    """Create stable unowned rows in an independent outer transaction."""
    resources = Resource.objects.using(alias)
    keys = set(keys)
    existing = set(resources.filter(pk__in=keys).values_list("pk", flat=True))
    if keys == existing:
        return
    try:
        with transaction.atomic(using=alias, durable=True):
            CoordinationLock.objects.using(alias).select_for_update(nowait=True).get(pk=1)
            existing = set(resources.filter(pk__in=keys).values_list("pk", flat=True))
            resources.bulk_create([Resource(key=key) for key in sorted(keys - existing)])
    except DatabaseError as exc:
        raise ResourceContention("Could not initialize the requested resources.") from exc


def lock_resources(alias, keys):
    """Lock existing resource rows for the remainder of the caller's transaction."""
    keys = set(keys)
    if not transaction.get_connection(alias).in_atomic_block:
        raise RuntimeError("Resource locks require an application transaction.")
    try:
        with transaction.atomic(using=alias):
            rows = list(
                Resource.objects.using(alias)
                .filter(pk__in=keys)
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
    Resource.objects.using(alias).filter(pk__in=[row.pk for row in rows]).update(
        execution_id=execution_id, generation=generation,
    )
    return generation


def release_resources(alias, keys, execution_id, generation):
    """Clear ownership only when every row matches the expected generation."""
    rows = lock_resources(alias, keys)
    if any(row.execution_id != execution_id or row.generation != generation for row in rows):
        raise ResourceContention("Resource ownership has changed.")
    Resource.objects.using(alias).filter(pk__in=[row.pk for row in rows]).update(
        execution_id=None, generation=None,
    )
