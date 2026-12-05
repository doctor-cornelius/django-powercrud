"""Explicit-use configuration checks before coordinator side effects."""

from dataclasses import replace
from unittest.mock import patch

from django.conf import settings
from django.test import SimpleTestCase, override_settings

from coordinator_tests.managers import COORDINATOR_CONFIG
from task_coordinator.exceptions import AsyncConfigurationError, AsyncDisabledError
from task_coordinator.manager import TaskCoordinator as AsyncManager


class TestExplicitAsyncConfiguration(SimpleTestCase):
    """Reject invalid launches before they reserve or publish task state."""

    def make_manager(self, **changes):
        """Create an internal manager using the isolated coordinator cache."""
        return AsyncManager(coordination_config=replace(COORDINATOR_CONFIG, **changes))

    def test_disabled_launch_fails_before_reservations_or_progress(self):
        """Disabled explicit launches must not touch task state or q2."""
        manager = self.make_manager(enabled=False)
        with (
            patch.object(manager, "add_conflict_ids") as reserve,
            patch.object(manager, "create_progress_key") as progress,
            patch.object(manager, "add_active_task") as register,
            patch.object(manager._q2_adapter, "submit") as submit,
        ):
            with self.assertRaisesRegex(AsyncDisabledError, "CoordinatorConfig"):
                manager.launch(
                    "coordinator_tests.workers.simple_test_worker",
                    task_key="disabled-task",
                    conflict_ids={"coordinator_testapp.Book": {1}},
                )
        reserve.assert_not_called()
        progress.assert_not_called()
        register.assert_not_called()
        submit.assert_not_called()

    def test_invalid_enablement_is_rejected_without_coercion(self):
        """Truthy strings do not silently enable coordinator launches."""
        manager = self.make_manager(enabled="false")
        with self.assertRaisesRegex(AsyncConfigurationError, "must be a boolean"):
            manager.validate_async_configuration()

    def test_invalid_lifetime_and_empty_prefix_are_targeted(self):
        """Configuration value failures identify the relevant setting."""
        negative_ttl = self.make_manager()
        negative_ttl.conflict_ttl = -1
        with self.assertRaisesRegex(AsyncConfigurationError, "CONFLICT_TTL"):
            negative_ttl.validate_async_configuration()

        empty_prefix = self.make_manager()
        empty_prefix.progress_prefix = "  "
        with self.assertRaisesRegex(AsyncConfigurationError, "progress_prefix"):
            empty_prefix.validate_async_configuration()

    def test_bad_resource_keys_fail_before_reservation(self):
        """Invalid task and resource identifiers do not create partial state."""
        manager = self.make_manager()
        cases = (
            {"task_key": "", "conflict_ids": None},
            {"task_key": "bad-model", "conflict_ids": {" ": {1}}},
            {"task_key": "bad-id", "conflict_ids": {"app.Model": {None}}},
            {"task_key": "unhashable", "conflict_ids": {"app.Model": [[1]]}},
        )
        for case in cases:
            with self.subTest(case=case), patch.object(manager, "add_conflict_ids") as reserve:
                with self.assertRaises(AsyncConfigurationError):
                    manager.launch(
                        "coordinator_tests.workers.simple_test_worker",
                        task_key=case["task_key"],
                        conflict_ids=case["conflict_ids"],
                    )
                reserve.assert_not_called()

    def test_bad_qcluster_shape_fails_before_reservation(self):
        """Malformed queue settings produce a setup error without enqueueing."""
        manager = self.make_manager()
        with (
            override_settings(Q_CLUSTER=["invalid"]),
            patch.object(manager._q2_adapter, "submit") as submit,
            patch.object(manager, "create_progress_key") as progress,
        ):
            with self.assertRaisesRegex(AsyncConfigurationError, "Q_CLUSTER"):
                manager.launch(
                    "coordinator_tests.workers.simple_test_worker",
                    task_key="invalid-cluster",
                )
        submit.assert_not_called()
        progress.assert_not_called()

    def test_qcluster_aliases_and_adapter_override_are_validated(self):
        """Queue aliases and the legacy cluster override share one preflight."""
        manager = self.make_manager()
        with override_settings(Q_CLUSTER={"cache": "coordinator_missing"}):
            with self.assertRaisesRegex(AsyncConfigurationError, r"Q_CLUSTER\['cache'\]"):
                manager.validate_async_configuration()

        manager._q2_adapter.cluster_settings = []
        with self.assertRaisesRegex(AsyncConfigurationError, "Q_CLUSTER must be a mapping"):
            manager.validate_async_configuration()

    def test_malformed_q_options_are_typed_configuration_errors(self):
        """q_options shapes are checked before the adapter can submit."""
        manager = self.make_manager()
        with self.assertRaisesRegex(AsyncConfigurationError, "q_options"):
            manager.launch(
                "coordinator_tests.workers.simple_test_worker",
                task_key="invalid-options",
                execution_options={"q_options": ["not", "a mapping"]},
            )

        with self.assertRaisesRegex(AsyncConfigurationError, "iter_count"):
            manager.launch(
                "coordinator_tests.workers.simple_test_worker",
                task_key="invalid-iter-count",
                execution_options={"iter_count": -1},
            )

    def test_powercrud_settings_do_not_affect_standalone_configuration(self):
        """Even an invalid consumer setting is irrelevant to standalone use."""
        manager = self.make_manager()
        for setting in (None, "invalid"):
            with self.subTest(setting=setting), override_settings(POWERCRUD_SETTINGS=setting):
                manager.validate_async_configuration()

    def test_database_cache_capacity_is_checked_before_launch(self):
        """Django's silent fallbacks and full-table culling fail preflight."""
        for options, invalid in (
            ({}, None),
            ({"MAX_ENTRIES": "1000", "CULL_FREQUENCY": 3}, None),
            ({"MAX_ENTRIES": "many"}, "MAX_ENTRIES"),
            ({"MAX_ENTRIES": True}, "MAX_ENTRIES"),
            ({"CULL_FREQUENCY": 0}, "CULL_FREQUENCY"),
        ):
            cache = {
                "BACKEND": "django.core.cache.backends.db.DatabaseCache",
                "LOCATION": "coordinator_capacity",
                "OPTIONS": options,
            }
            with self.subTest(options=options), override_settings(CACHES={**settings.CACHES, "capacity": cache}):
                manager = self.make_manager(cache_name="capacity")
                if invalid:
                    with self.assertRaisesRegex(AsyncConfigurationError, f"capacity.*{invalid}"):
                        manager.launch("coordinator_tests.workers.simple_test_worker", task_key="invalid-capacity")
                else:
                    manager.validate_async_configuration()

    def test_required_shared_cache_is_still_checked_without_a_probe(self):
        """A missing coordinator cache alias fails with its configured name."""
        with self.assertRaisesRegex(AsyncConfigurationError, "CACHE_NAME"):
            AsyncManager(
                coordination_config=replace(
                    COORDINATOR_CONFIG, cache_name="coordinator_missing"
                )
            )

    def test_memcached_is_rejected_only_for_the_coordination_alias(self):
        """Both Django Memcached backends receive an error before client loading."""
        for backend in ("PyMemcacheCache", "PyLibMCCache"):
            configurations = {
                **settings.CACHES,
                "memcached": {
                    "BACKEND": f"django.core.cache.backends.memcached.{backend}",
                    "LOCATION": "127.0.0.1:11211",
                },
            }
            with self.subTest(backend=backend), override_settings(CACHES=configurations):
                self.assertEqual(
                    self.make_manager().cache_name,
                    COORDINATOR_CONFIG.cache_name,
                    "A separate Memcached alias must not prevent async coordination",
                )
                with self.assertRaisesRegex(
                    AsyncConfigurationError,
                    "CACHE_NAME alias 'memcached' uses Memcached.*Redis.*DatabaseCache",
                ):
                    self.make_manager(cache_name="memcached")
