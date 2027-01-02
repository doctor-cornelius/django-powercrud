"""Track the first unresolved recovery decision for an attempt."""

from django.db import migrations, models


class Migration(migrations.Migration):
    """Add recovery timestamps without changing existing attempts."""

    dependencies = [("task_coordinator", "0003_execution_closed_at")]
    operations = [
        migrations.AddField(model_name="attempt", name="unresolved_at", field=models.DateTimeField(null=True)),
        migrations.AddField(model_name="attempt", name="unresolved_deadline", field=models.DateTimeField(null=True)),
    ]
