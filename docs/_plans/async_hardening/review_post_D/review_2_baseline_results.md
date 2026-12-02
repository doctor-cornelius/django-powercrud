# Review 2 — Pre-extraction baseline

## Review 2.1 — Backend verification

On 2 December 2026, all six selected cases passed in the dev Compose environment with zero skips. The checkout was `async_hardening/review` at `10b3216eca76589eee73647e61def2ec5f5ca900`. The application and test trees, Compose files, test runners, and dependency files match the pinned `async_hardening/final` baseline `8463ee20`. The container reported Python 3.15.2, Django 6.1.2, django-q2 1.11.1, and django-redis 7.0.0.

| Case | Application database | Coordination store | Result |
| --- | --- | --- | --- |
| Sustained renewal failure and stale-worker rollback `[database]` | PostgreSQL | DatabaseCache on the same PostgreSQL test database | Passed |
| Sustained renewal failure and stale-worker rollback `[redis]` | PostgreSQL | Redis | Passed |
| Force-close, terminal admission and expiry ordering `[database]` | PostgreSQL | DatabaseCache on the same PostgreSQL test database | Passed |
| Force-close, terminal admission and expiry ordering `[redis]` | PostgreSQL | Redis | Passed |
| WriteGuard rollback and handover between database connections | PostgreSQL | WriteGuard on the application database, with test-controlled lease checks | Passed |
| Competing launches and active registry updates across processes `[redis]` | Coordinator suite's SQLite test settings | Redis | Passed |

The PowerCRUD selection ran under `tests.settings` with the Compose PostgreSQL settings selected. Its two parameterised tests explicitly skip outside PostgreSQL. The coordinator selection ran under `coordinator_tests.settings`. The Redis tests used the Compose `redis` service on port 6379, logical database 15, and an isolated namespace. `C5_REDIS_URL` was unset.

The lease-loss tests inject cache-read exceptions to simulate an outage while using the actual backends for reservation and renewal. Normal q2 delivery is covered by the [Phase D walkthrough](../phase_D/phase_D_notes.md#d21-live-browser-walkthrough). The [Review 1 audit](review_1_audit_results.md#review-12--cache-culling-and-guarded-writes) separately verifies cache culling and the rollback when loss is detected at the final ownership check.

## Review 2.2 — Commands to repeat after extraction

Run the PowerCRUD selection first. It exited 0 with **5 passed in 14.60 seconds**.

```sh
./runproj exec 'PYTEST_ADDOPTS="-v -rs" ./runtests --pytest --suite powercrud \
  src/tests/test_c5_bulk_reservations.py::test_sustained_lease_renewal_failure_prevents_stale_bulk_writes \
  src/tests/test_c5_bulk_reservations.py::test_force_close_and_terminal_admission_are_ordered_on_supported_backends \
  src/tests/test_c5_bulk_reservations.py::test_optional_guard_and_bulk_write_share_transaction'
```

Run the coordinator selection second. It exited 0 with **1 passed in 3.29 seconds**.

```sh
./runproj exec 'PYTEST_ADDOPTS="-v -rs" ./runtests --pytest --suite coordinator \
  "src/coordinator_tests/test_c5_processes.py::test_competing_launches_preserve_unrelated_membership[redis]"'
```

No warnings or teardown issues were reported. The selected baseline has no unresolved gaps. After extraction, match these cases by behaviour and record their new test paths if they move.
