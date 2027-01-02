"""Verify that factories and worker metadata select the real coordination location."""

from unittest.mock import patch

from django.test import SimpleTestCase

from powercrud.task_coordinator.config import CoordinatorConfig
from powercrud.task_coordinator.manager import TaskCoordinator as AsyncManager


class TestCoordinationFactories(SimpleTestCase):
    """Exercise launch metadata validation before coordinator side effects."""

    def setUp(self):
        """Use the isolated manager cache and namespace."""
        self.second = AsyncManager(coordination_config=CoordinatorConfig(enabled=True, cache_name="coordinator_async", key_namespace="factory-second"))
        self.second.cache.clear()

    def test_internal_launch_rejects_reserved_worker_metadata_conflicts(self):
        """Reserved metadata must fail before enqueue or any cache reservation."""
        for field in ("task_key", "manager_class", "manager_config", "_coordinator_config"):
            with self.subTest(field=field), patch("powercrud.task_coordinator.q2.async_task") as enqueue:
                with self.assertRaisesRegex(Exception, field):
                    self.second.launch("worker", task_key="reserved-key", worker_kwargs={field: "conflicting"})
                enqueue.assert_not_called()
                self.assertIsNone(self.second.get_progress("reserved-key"), "Conflicting worker metadata must not create task state")
