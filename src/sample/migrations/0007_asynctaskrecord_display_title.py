from django.db import migrations, models


class Migration(migrations.Migration):
    """Add a readable title to sample task history."""

    dependencies = [("sample", "0006_profile_status_priority_band")]
    operations = [
        migrations.AddField(
            model_name="asynctaskrecord",
            name="display_title",
            field=models.TextField(blank=True),
        ),
    ]
