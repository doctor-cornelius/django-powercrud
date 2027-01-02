"""Install the recurring q2 recovery task for PowerCRUD."""

from django.apps import apps
from django.core.exceptions import ImproperlyConfigured
from django.core.management.base import BaseCommand, CommandError
from django.db import router, transaction
from django.utils import timezone

from powercrud.schedules import RECOVERY_FUNCTION, recovery_schedule_defaults


class Command(BaseCommand):
    """Install or repair one recovery schedule."""

    help = "Install or repair PowerCRUD's recurring q2 recovery schedule."

    def handle(self, *args, **options):
        """Keep an existing schedule's next run and reject ambiguous duplicates."""
        if not apps.is_installed("django_q") or not apps.is_installed("powercrud.task_coordinator"):
            raise CommandError("Add django_q and powercrud.task_coordinator to INSTALLED_APPS first.")
        from django_q.models import Schedule

        try:
            defaults = recovery_schedule_defaults()
        except ImproperlyConfigured as exc:
            raise CommandError(str(exc)) from exc
        alias = router.db_for_write(Schedule)
        schedules = Schedule.objects.using(alias)
        with transaction.atomic(using=alias):
            rows = list(schedules.select_for_update().filter(func=RECOVERY_FUNCTION)[:2])
            if len(rows) > 1:
                raise CommandError("Resolve duplicate q2 recovery schedules before installing.")
            if rows:
                row = rows[0]
                changes = {key: value for key, value in defaults.items() if getattr(row, key) != value}
                if row.next_run is None:
                    changes["next_run"] = timezone.now()
                if changes:
                    schedules.filter(pk=row.pk).update(**changes)
            else:
                row = schedules.create(
                    func=RECOVERY_FUNCTION, name="PowerCRUD recovery", next_run=timezone.now(), **defaults,
                )
        self.stdout.write(f"Recovery schedule {row.pk} on {alias} runs every {defaults['minutes']} minutes.")
