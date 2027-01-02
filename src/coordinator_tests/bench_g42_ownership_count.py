"""Temporary ownership-count timing probe."""
from datetime import timedelta
from statistics import median
from time import perf_counter_ns
from types import SimpleNamespace

import pytest
from django.db import connection
from django.utils import timezone
from powercrud.task_coordinator.database_execution import (
    _owns_initial_resources, check_attempt, claim_execution, prepare_execution,
)
from powercrud.task_coordinator.models import CoordinationLock

@pytest.mark.django_db(transaction=True)
def test_ownership_latency():
    """Time committed exact ownership checks without delivery or model fixtures."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT version(), current_setting('transaction_isolation')")
        print("G42 environment", cursor.fetchone(), connection.Database.__version__)
        assert connection.vendor == "postgresql", "Probe requires PostgreSQL"
    CoordinationLock.objects.get_or_create(pk=1)
    for n in (200, 990, 2000):
        key = f"probe-{n}"
        execution = prepare_execution(
            "default", namespace="probe",
            identity=SimpleNamespace(task_key=key, execution=SimpleNamespace(id=key, locator={}),
                                     to_mapping=lambda: {"task_key": key}),
            keys={f"{key}:{i}" for i in range(n)},
            queue_deadline=timezone.now() + timedelta(minutes=5),
            envelope_deadline=timezone.now() + timedelta(minutes=5),
        )
        attempt = claim_execution("default", key, ttl=300, max_attempts=1)
        assert attempt is not None, "Probe fixture must own every initial key"
        for name, call in (
            ("full", lambda: check_attempt("default", key, attempt.pk)),
            ("count", lambda: _owns_initial_resources("default", execution)),
        ):
            call()
            samples = []
            for _ in range(7):
                start = perf_counter_ns()
                result = call()
                samples.append((perf_counter_ns() - start) / 1e6)
                assert name != "count" or result is True, "Exact count must find all keys"
            print(f"G42 {n} {name}: median={median(samples):.3f} samples={[round(x, 3) for x in samples]}")
