"""Create the durable coordinator tables and first-use lock."""

from django.db import migrations, models
from django.db.models import deletion


def seed_coordination_lock(apps, schema_editor):
    """Provision the lock on the database receiving this migration."""
    lock = apps.get_model("task_coordinator", "CoordinationLock")
    lock.objects.using(schema_editor.connection.alias).create(pk=1)


class Migration(migrations.Migration):
    """Install the initial durable coordination schema."""

    initial = True
    dependencies = []
    operations = [
        migrations.CreateModel(
            name="CoordinationLock",
            fields=[("id", models.PositiveSmallIntegerField(primary_key=True, serialize=False))],
        ),
        migrations.CreateModel(
            name="Execution",
            fields=[
                ("id", models.CharField(max_length=64, primary_key=True, serialize=False)),
                ("namespace", models.CharField(max_length=191)),
                ("task_key", models.CharField(max_length=255)),
                ("identity", models.JSONField()),
                ("state", models.CharField(max_length=32)),
                ("claim_count", models.PositiveIntegerField(default=0)),
                ("current_attempt", models.CharField(max_length=64, null=True)),
                ("queue_deadline", models.DateTimeField(null=True)),
                ("envelope_deadline", models.DateTimeField(null=True)),
                ("retry_deadline", models.DateTimeField(null=True)),
                ("evidence", models.JSONField(default=dict)),
            ],
            options={"constraints": [
                models.UniqueConstraint(fields=("namespace", "task_key"), name="tc_execution_task_key"),
            ]},
        ),
        migrations.CreateModel(
            name="Attempt",
            fields=[
                ("id", models.CharField(max_length=64, primary_key=True, serialize=False)),
                ("execution", models.ForeignKey(on_delete=deletion.PROTECT, to="task_coordinator.execution")),
                ("lease_expires_at", models.DateTimeField(null=True)),
                ("stopped_at", models.DateTimeField(null=True)),
                ("ended_at", models.DateTimeField(null=True)),
                ("evidence", models.JSONField(default=dict)),
            ],
        ),
        migrations.CreateModel(
            name="AttemptGate",
            fields=[
                ("attempt", models.OneToOneField(on_delete=deletion.PROTECT, primary_key=True,
                                                 serialize=False, to="task_coordinator.attempt")),
                ("committed_at", models.DateTimeField(null=True)),
                ("barred_at", models.DateTimeField(null=True)),
            ],
        ),
        migrations.CreateModel(
            name="Resource",
            fields=[
                ("key", models.CharField(max_length=64, primary_key=True, serialize=False)),
                ("execution_id", models.CharField(db_index=True, max_length=64, null=True)),
                ("generation", models.UUIDField(null=True)),
            ],
        ),
        migrations.CreateModel(
            name="PendingAccess",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("namespace", models.CharField(max_length=191)),
                ("task_key", models.CharField(max_length=255)),
                ("principal", models.JSONField()),
            ],
            options={"constraints": [
                models.UniqueConstraint(fields=("namespace", "task_key"), name="tc_pending_task_key"),
            ]},
        ),
        migrations.RunPython(seed_coordination_lock, migrations.RunPython.noop,
                             hints={"model_name": "coordinationlock"}),
    ]
