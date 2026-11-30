"""Create the optional write-guard table."""

from django.db import migrations, models


class Migration(migrations.Migration):
    """Add the guard table without dependencies on application models."""

    initial = True
    dependencies = []
    operations = [
        migrations.CreateModel(
            name="WriteGuard",
            fields=[
                ("resource", models.CharField(max_length=64, primary_key=True, serialize=False)),
                ("attempt", models.CharField(max_length=32)),
            ],
        ),
    ]
