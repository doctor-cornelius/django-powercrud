"""Verify sample installation and schedule drift checks."""

import pytest
from django.test import override_settings

from powercrud import schedules


@pytest.mark.django_db
@override_settings(TASK_COORDINATOR_DATABASE_ALIAS="default")
def test_recovery_schedule_check_and_installation():
    """Warn on schedule drift and preserve the next run on reinstall."""
    from django.core.management import call_command
    from django_q.models import Schedule

    rows = Schedule.objects.filter(func=schedules.RECOVERY_FUNCTION)
    check = schedules.check_recovery_schedule
    assert check(databases=[]) == [], "Checks on unrequested databases must skip the schedule query"
    warning, = check(databases=["default"])
    assert warning.id == "powercrud.W002", "Recovery must have its own check ID"
    assert "pcrud_install_recovery_schedule" in warning.hint, "The hint must name the packaged command"
    call_command("pcrud_install_recovery_schedule")
    row = rows.get()
    assert row.minutes == 5, "The default interval must be five minutes"
    assert check(databases=["default"]) == [], "An installed schedule must pass"
    rows.update(repeats=0)
    assert check(databases=["default"]), "An exhausted schedule must warn"
    call_command("install_recovery_schedule")
    repaired = rows.get()
    assert repaired.pk == row.pk and repaired.next_run == row.next_run, "Repair must preserve schedule identity and cadence"
    assert check(databases=["default"]) == [], "A repaired schedule must pass"
    Schedule.objects.create(func=schedules.RECOVERY_FUNCTION)
    assert check(databases=["default"]), "Duplicate schedules must warn"
