from __future__ import annotations

import json
from types import SimpleNamespace


from powercrud.task_coordinator.q2 import Q2Adapter


class DummyTask(SimpleNamespace):
    pass


def test_parse_task_kwargs_handles_json():
    task = DummyTask(kwargs=json.dumps({"foo": "bar"}))
    assert Q2Adapter().parse_task_kwargs(task) == {"foo": "bar"}, "JSON task kwargs should be parsed"

    task.kwargs = "{'foo': 'bar'}"
    assert Q2Adapter().parse_task_kwargs(task)["foo"] == "bar", "Python-dict task kwargs should remain supported"

    task.kwargs = object()
    assert Q2Adapter().parse_task_kwargs(task) == {}, "Unusable task kwargs should produce an empty mapping"
