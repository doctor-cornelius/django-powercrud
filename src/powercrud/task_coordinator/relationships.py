"""Shared database guards for cooperating relationship writers and deletes."""

from collections import defaultdict

from django.apps import apps
from django.conf import settings
from django.db import DatabaseError, connections, models, router, transaction
from django.db.models.deletion import Collector, get_candidate_relations_to_delete

from .database_resources import (
    ResourceContention,
    RESOURCE_STATEMENT_BINDS,
    initialize_for_write,
    lock_resources,
    resource_key,
)


class _GuardedCollector(Collector):
    """Leave room for verified IDs in deferred relationship predicates."""

    def get_del_batches(self, objs, fields):
        """Limit source binds before the backend compiles the relationship INs."""
        batches = super().get_del_batches(objs, fields)
        size = max(1000 // len(fields), 1)
        return [batch[offset:offset + size] for batch in batches for offset in range(0, len(batch), size)]

    def related_objects(self, related_model, related_fields, objs):
        """Identify source batches that represent the same relationship predicate."""
        queryset = super().related_objects(related_model, related_fields, objs)
        queryset._guarded_relationship_fields = tuple(field.name for field in related_fields)
        return queryset


class _DeferredFieldUpdate(models.QuerySet):
    """Execute separately budgeted updates at the Collector's normal update step."""

    def __init__(self, model, alias, batches):
        """Supply one deferred queryset to prevent the Collector OR-ing its batches."""
        super().__init__(model=model, using=alias)
        self.batches = batches

    def update(self, **kwargs):
        """Apply the field change with both restrictions still in SQL."""
        return sum(batch.update(**kwargs) for batch in self.batches)


class RelationshipGuard:
    """Protect relationship changes on the caller's coordinator transaction."""

    def __init__(self, manager, *, protect=None):
        """Load the relationship declarations for this resource namespace."""
        config = manager.get_coordination_config()
        self.alias = config.database_alias
        self.prefix = manager.conflict_model_prefix
        self.protect = protect
        declarations = getattr(settings, "TASK_COORDINATOR_PROTECTED_RELATIONSHIPS", {})
        self.fields = []
        for label, name in declarations.get(config.key_namespace, ()):
            field = apps.get_model(label)._meta.get_field(name)
            if not isinstance(field, models.ForeignKey) or not field.target_field.primary_key:
                raise ResourceContention("Protected relationships must reference a primary key through a concrete foreign key.")
            self.fields.append(field)

    def check_route(self, model, *, instance=None):
        """Reject a write routed away from the guarded transaction."""
        hints = {} if instance is None else {"instance": instance}
        if router.db_for_write(model, **hints) != self.alias:
            raise ResourceContention("Protected relationship writes must use the coordinator database.")

    def lock(self, model, ids):
        """Use the normal resource guard for an ordinary writer or an admitted attempt."""
        ids = {model._meta.pk.to_python(pk) for pk in ids if pk is not None}
        if not ids:
            return
        self.check_route(model)
        label = model._meta.label_lower
        if self.protect is not None:
            self.protect(label, ids)
            return
        keys = {resource_key(self.prefix, label, pk) for pk in ids}
        initialize_for_write(self.alias, keys)
        if any(row.execution_id is not None for row in lock_resources(self.alias, keys)):
            raise ResourceContention("A related record is reserved by a bulk operation.")

    def rows(self, queryset):
        """Lock business rows without waiting and preserve the caller's transaction."""
        try:
            with transaction.atomic(using=self.alias):
                return list(queryset.using(self.alias).order_by("pk").select_for_update(nowait=True))
        except DatabaseError as exc:
            raise ResourceContention("A related record is being changed.") from exc

    def protect_changes(self, instance, *, foreign_keys=None, many_to_many=None):
        """Lock both sides of each proposed change before the caller persists it."""
        model = type(instance)
        self.check_route(model, instance=instance)
        self.lock(model, {instance.pk})
        foreign_keys = foreign_keys or {}
        prior = {}
        for field in self.fields:
            if field.model is model and field.name in foreign_keys:
                old = None
                if not instance._state.adding:
                    old = model._base_manager.using(self.alias).values_list(field.attname, flat=True).get(pk=instance.pk)
                new = foreign_keys[field.name]
                self.lock(field.remote_field.model, {old, getattr(new, "pk", new)})
                prior[field.attname] = old
        if prior and not instance._state.adding:
            current = self.rows(model._base_manager.filter(pk=instance.pk))
            if not current or any(getattr(current[0], name) != old for name, old in prior.items()):
                raise ResourceContention("A relationship changed before it could be protected.")
        for name, values in (many_to_many or {}).items():
            field = model._meta.get_field(name)
            through = field.remote_field.through
            source = through._meta.get_field(field.m2m_field_name())
            target = through._meta.get_field(field.m2m_reverse_field_name())
            self.check_route(through, instance=instance)
            if source not in self.fields and target not in self.fields:
                continue
            self.lock(model, {instance.pk})
            old = set()
            if not instance._state.adding:
                old = set(through._base_manager.using(self.alias).filter(
                    **{source.attname: instance.pk},
                ).values_list(target.attname, flat=True))
            if isinstance(values, models.QuerySet):
                values = values.using(self.alias)
            self.lock(target.remote_field.model, old | {getattr(value, "pk", value) for value in values})

    def protect_foreign_keys_batch(self, model, instances, changes, *, checkpoint, many_to_many=None):
        """Protect declared FK changes after the caller has locked all source resources."""
        fields = [model._meta.get_field(name) for name in changes]
        if any(field not in self.fields or field.model is not model for field in fields):
            return False
        relations = self._many_to_many_batch_relations(model, many_to_many or {})
        if relations is None:
            return False
        self._check_through_batch_routes(relations, instances)
        for instance in instances:
            self.check_route(model, instance=instance)

        source_ids = sorted({instance.pk for instance in instances})
        batches = [source_ids[offset:offset + 500] for offset in range(0, len(source_ids), 500)]
        source_rows = model._base_manager.using(self.alias)
        columns = [field.attname for field in fields]
        snapshots = {}
        targets = defaultdict(set)
        for field in fields:
            value = changes[field.name]
            targets[field.remote_field.model].add(getattr(value, "pk", value))
        for ids in batches:
            checkpoint()
            rows = list(source_rows.filter(pk__in=ids).values_list("pk", *columns))
            if len(rows) != len(ids):
                raise ResourceContention("A record disappeared before its relationships could be protected.")
            for pk, *values in rows:
                snapshots[pk] = tuple(values)
                for field, value in zip(fields, values):
                    targets[field.remote_field.model].add(value)

        if relations:
            self._collect_many_to_many_targets(relations, many_to_many, source_ids, targets, checkpoint)
        self._protect_target_batches(targets, checkpoint)

        for ids in batches:
            checkpoint()
            rows = self.rows(source_rows.filter(pk__in=ids).only("pk", *columns))
            if len(rows) != len(ids) or any(
                tuple(getattr(row, column) for column in columns) != snapshots[row.pk] for row in rows
            ):
                raise ResourceContention("A relationship changed before it could be protected.")
        return True

    def protect_many_to_many_batch(self, model, instances, changes, *, checkpoint):
        """Protect shared forward M2M changes after the caller has locked all source rows."""
        relations = self._many_to_many_batch_relations(model, changes)
        if relations is None:
            return False
        for instance in instances:
            self.check_route(model, instance=instance)
        self._check_through_batch_routes(relations, instances)
        source_ids = sorted({instance.pk for instance in instances})
        targets = defaultdict(set)
        self._collect_many_to_many_targets(relations, changes, source_ids, targets, checkpoint)
        self._protect_target_batches(targets, checkpoint)
        return True

    def _many_to_many_batch_relations(self, model, changes):
        """Resolve supported forward through relations before protection."""
        fields = [model._meta.get_field(name) for name in changes]
        if any(not isinstance(field, models.ManyToManyField) or field.model is not model for field in fields):
            return None
        relations = []
        for field in fields:
            through = field.remote_field.through
            source = through._meta.get_field(field.m2m_field_name())
            target = through._meta.get_field(field.m2m_reverse_field_name())
            if not source.target_field.primary_key or not target.target_field.primary_key:
                return None
            relations.append((field, through, source, target))

        return relations

    def _check_through_batch_routes(self, relations, instances):
        """Check every instance route before locking relationship targets."""
        for _, through, _, _ in relations:
            for instance in instances:
                self.check_route(through, instance=instance)

    def _collect_many_to_many_targets(self, relations, changes, source_ids, targets, checkpoint):
        """Collect existing through links and proposed targets into the shared set."""
        batch_size = 500
        for field, through, source, target in relations:
            if source not in self.fields and target not in self.fields:
                continue

            target_model = target.remote_field.model
            values = changes[field.name]
            if isinstance(values, models.QuerySet):
                values = values.using(self.alias)
            targets[target_model].update(getattr(value, "pk", value) for value in values)
            for offset in range(0, len(source_ids), batch_size):
                checkpoint()
                targets[target_model].update(through._base_manager.using(self.alias).filter(
                    **{f"{source.attname}__in": source_ids[offset:offset + batch_size]},
                ).values_list(target.attname, flat=True))

    def _protect_target_batches(self, targets, checkpoint):
        """Lock each distinct target in a bounded, deterministic order."""
        batch_size = 500
        for target, ids in sorted(targets.items(), key=lambda item: item[0]._meta.label_lower):
            label = target._meta.label_lower
            ids = sorted(
                {target._meta.pk.to_python(pk) for pk in ids if pk is not None},
                key=lambda pk: resource_key(self.prefix, label, pk),
            )
            for offset in range(0, len(ids), batch_size):
                checkpoint()
                self.lock(target, ids[offset:offset + batch_size])

    def delete(self, model, ids):
        """Discover and lock the declared graph, then execute one verified collector."""
        self.lock(model, ids)
        roots = self.rows(model._base_manager.filter(pk__in=ids))
        known = defaultdict(set)
        visited = defaultdict(set)
        frontier = [(model, roots)]
        while frontier:
            current, instances = frontier.pop()
            fresh = [obj for obj in instances if obj.pk not in visited[current]]
            if not fresh:
                continue
            current_ids = {obj.pk for obj in fresh}
            visited[current].update(current_ids)
            known[current].update(current_ids)
            self.lock(current, current_ids)
            for relation in get_candidate_relations_to_delete(current._meta):
                action = relation.field.remote_field.on_delete
                if action not in {
                    models.CASCADE, models.SET_NULL, models.PROTECT, models.RESTRICT, models.DO_NOTHING,
                }:
                    raise ResourceContention("Protected deletion cannot run a custom cascade action.")
                if action in {models.CASCADE, models.SET_NULL} and relation.field not in self.fields:
                    raise ResourceContention(f"Deletion reaches undeclared relationship {relation.field}.")
            for obj in fresh:
                self.check_route(current, instance=obj)
            for field in self.fields:
                if field.model is current:
                    self.lock(field.remote_field.model, {getattr(obj, field.attname) for obj in fresh})
                if field.remote_field.model is current:
                    children = self.rows(field.model._base_manager.filter(**{f"{field.attname}__in": current_ids}))
                    self.lock(field.model, {child.pk for child in children})
                    for child in children:
                        self.check_route(field.model, instance=child)
                    if field.remote_field.on_delete is models.CASCADE:
                        frontier.append((field.model, children))
                    else:
                        known[field.model].update(child.pk for child in children)

        for root in roots:
            validate = getattr(root, "before_protected_delete", None)
            if validate is not None:
                validate()
            elif type(root).delete is not models.Model.delete:
                raise ResourceContention("Custom deletes must declare their guarded validation hook.")
        collector = _GuardedCollector(using=self.alias)
        if roots:
            collector.collect(roots)
        for target, objects in collector.data.items():
            self._verify(target, {obj.pk for obj in objects}, known)
        fast_delete_groups = defaultdict(list)
        for queryset in collector.fast_deletes:
            fields = getattr(queryset, "_guarded_relationship_fields", None)
            key = (queryset.model, fields if fields is not None else id(queryset))
            fast_delete_groups[key].append(queryset)
        collector.fast_deletes = [
            batch for querysets in fast_delete_groups.values()
            for batch in self._verified_batches(querysets, known)
        ]
        for (field, value), groups in list(collector.field_updates.items()):
            deferred = []
            materialized = []
            for group in groups:
                if isinstance(group, models.QuerySet):
                    deferred.append(group)
                else:
                    self._verify(field.model, {obj.pk for obj in group}, known)
                    materialized.append(group)
            if deferred:
                batches = list(self._verified_batches(deferred, known, fixed_binds=1))
                if batches:
                    materialized.insert(0, _DeferredFieldUpdate(field.model, self.alias, batches))
            collector.field_updates[field, value] = materialized
        collector.delete()
        return len(roots)

    def _verify(self, model, ids, known):
        """Reject a mutation outside the exact protected graph."""
        if not ids <= known[model]:
            raise ResourceContention(f"Deletion would mutate undeclared {model._meta.label_lower} rows.")
        self.check_route(model)

    def _verified_batches(self, querysets, known, *, fixed_binds=0):
        """Preserve each live predicate against the verified union of its source batches."""
        querysets = [queryset.using(self.alias) for queryset in querysets]
        ids = {pk for queryset in querysets for pk in queryset.values_list("pk", flat=True)}
        self._verify(querysets[0].model, ids, known)
        if not ids:
            return
        connection = connections[self.alias]
        limit = min(connection.features.max_query_params or 2000, 2000)
        ordered_ids = sorted(ids)
        for queryset in querysets:
            _, params = queryset.query.get_compiler(using=self.alias).as_sql()
            size = min(RESOURCE_STATEMENT_BINDS, limit - len(params) - fixed_binds)
            if size < 1:
                raise ResourceContention("The protected deletion predicate leaves no room for verified row IDs.")
            for offset in range(0, len(ordered_ids), size):
                yield queryset.filter(pk__in=ordered_ids[offset:offset + size])
