"""Record when database execution admission closes."""

from django.db import migrations, models


class Migration(migrations.Migration):
    """Add a nullable closure timestamp without backfilling historical rows."""

    dependencies = [("task_coordinator", "0002_pending_submission_outcome")]
    operations = [
        migrations.AddField(
            model_name="execution", name="closed_at", field=models.DateTimeField(null=True),
        ),
    ]
