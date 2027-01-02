"""Run an isolated qcluster for broker-level delivery tests."""

import json
import os
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4


def _await_file(path):
    """Hold a worker at a deterministic test checkpoint."""
    deadline = monotonic() + 20
    while not path.exists():
        if monotonic() >= deadline:
            raise TimeoutError(f"Test checkpoint timed out: {path.name}")
        sleep(0.02)


def held_business_call(directory, *, task_key, **kwargs):
    """Leave a per-process invocation marker and wait before returning."""
    directory = Path(directory)
    (directory / f"{task_key}.called.{os.getpid()}.{uuid4().hex}").touch()
    _await_file(directory / f"{task_key}.finish")
    return "finished"


def cluster():
    """Start the real pusher, workers and monitor with test-only fault controls."""
    import django

    from coordinator_tests import settings

    config = json.loads(os.environ["F3_CLUSTER_TEST"])
    directory = Path(config["directory"])
    settings.DATABASES["default"]["NAME"] = config["database"]
    settings.CACHES["f3"] = config["cache"]
    settings.Q_CLUSTER.update(cluster_name=config["queue"], workers=2, sync=False, timeout=30, retry=60, poll=0.05)
    django.setup()

    from django.core.management import call_command
    from django_q.brokers.orm import ORM
    from django_q.signals import post_execute, pre_execute

    from powercrud.task_coordinator import manager

    acknowledge = ORM.acknowledge
    publish_terminal = manager.publish_terminal

    def lose_one_ack(broker, receipt):
        """Leave the real row when the test requests one lost acknowledgement."""
        fault = directory / f"{receipt}.lose-ack"
        if fault.exists():
            fault.unlink()
            return
        return acknowledge(broker, receipt)

    def fail_publication(config, identity, completion, **kwargs):
        """Leave canonical reservation evidence when public storage fails."""
        if (directory / f"{identity.task_key}.fail-publication").exists():
            raise OSError("Injected F3 terminal publication failure")
        return publish_terminal(config, identity, completion, **kwargs)

    def before_worker(sender, task, **kwargs):
        """Let two deliveries reach the worker boundary before either claims."""
        wrong_receipt = directory / f"{task['name']}.wrong-receipt"
        if wrong_receipt.exists():
            task["ack_id"] = int(wrong_receipt.read_text())
        gate = directory / f"{task['name']}.race"
        if gate.exists():
            (directory / f"{task['name']}.at-gate.{os.getpid()}").touch()
            _await_file(directory / f"{task['name']}.claim")

    def after_monitor(sender, task, **kwargs):
        """Record the monitor boundary after q2's acknowledgement decision."""
        with (directory / f"{task['id']}.monitored").open("a") as events:
            events.write(f"{task.get('save', True)}\n")

    ORM.acknowledge = lose_one_ack
    manager.publish_terminal = fail_publication
    pre_execute.connect(before_worker, weak=False)
    post_execute.connect(after_monitor, weak=False)
    call_command("qcluster")


if __name__ == "__main__":
    cluster()
