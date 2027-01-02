"""Durable TaskCoordinator records on the configured write database."""

from django.db import models


class CoordinationLock(models.Model):
    """Seeded lock used to serialize first creation of resource rows."""

    id = models.PositiveSmallIntegerField(primary_key=True)


class Execution(models.Model):
    """Retained identity, admission and canonical outcome of a submission."""

    id = models.CharField(max_length=64, primary_key=True)
    namespace = models.CharField(max_length=191)
    task_key = models.CharField(max_length=255)
    identity = models.JSONField()
    state = models.CharField(max_length=32)
    claim_count = models.PositiveIntegerField(default=0)
    current_attempt = models.CharField(max_length=64, null=True)
    queue_deadline = models.DateTimeField(null=True)
    envelope_deadline = models.DateTimeField(null=True)
    retry_deadline = models.DateTimeField(null=True)
    closed_at = models.DateTimeField(null=True)
    evidence = models.JSONField(default=dict)

    class Meta:
        """Keep the task handle unique within the coordinator scope."""

        constraints = [
            models.UniqueConstraint(fields=("namespace", "task_key"), name="tc_execution_task_key"),
        ]


class Attempt(models.Model):
    """Short-transaction controls and evidence for one successful claim."""

    id = models.CharField(max_length=64, primary_key=True)
    execution = models.ForeignKey(Execution, on_delete=models.PROTECT)
    lease_expires_at = models.DateTimeField(null=True)
    stopped_at = models.DateTimeField(null=True)
    ended_at = models.DateTimeField(null=True)
    unresolved_at = models.DateTimeField(null=True)
    unresolved_deadline = models.DateTimeField(null=True)
    evidence = models.JSONField(default=dict)


class AttemptGate(models.Model):
    """Long-transaction lock, commit marker and durable re-entry fence."""

    attempt = models.OneToOneField(Attempt, on_delete=models.PROTECT, primary_key=True)
    committed_at = models.DateTimeField(null=True)
    barred_at = models.DateTimeField(null=True)


class Resource(models.Model):
    """Stable resource lock and its current exact owner."""

    key = models.CharField(max_length=64, primary_key=True)
    execution_id = models.CharField(max_length=64, null=True, db_index=True)
    generation = models.UUIDField(null=True)


class PendingAccess(models.Model):
    """Trusted progress access while submission waits for request commit."""

    namespace = models.CharField(max_length=191)
    task_key = models.CharField(max_length=255)
    principal = models.JSONField(null=True)
    submission_issue = models.CharField(max_length=16, null=True)

    class Meta:
        """Bind exactly one deferred launch to the scoped task key."""

        constraints = [
            models.UniqueConstraint(fields=("namespace", "task_key"), name="tc_pending_task_key"),
        ]
