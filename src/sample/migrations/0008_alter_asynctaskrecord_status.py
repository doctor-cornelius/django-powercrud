"""Allow the sample dashboard to record confirmed stops."""

from django.db import migrations, models


class Migration(migrations.Migration):
    """Add the stopped status choice to the sample record."""

    dependencies = [("sample", "0007_asynctaskrecord_display_title")]
    operations = [
        migrations.AlterField(
            model_name="asynctaskrecord",
            name="status",
            field=models.CharField(
                max_length=32,
                choices=[
                    ("pending", "Pending"),
                    ("in_progress", "In progress"),
                    ("success", "Success"),
                    ("failed", "Failed"),
                    ("stopped", "Stopped"),
                    ("unknown", "Unknown"),
                ],
                default="pending",
            ),
        ),
    ]
