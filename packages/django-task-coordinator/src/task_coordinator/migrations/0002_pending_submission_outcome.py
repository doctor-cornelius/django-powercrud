"""Retain deferred submission outcomes on the coordinator database."""

from django.db import migrations, models


class Migration(migrations.Migration):
    """Extend pending submissions with durable outcome and anonymous support."""

    dependencies = [("task_coordinator", "0001_initial")]
    operations = [
        migrations.AlterField("pendingaccess", "principal", models.JSONField(null=True)),
        migrations.AddField("pendingaccess", "submission_issue", models.CharField(max_length=16, null=True)),
    ]
