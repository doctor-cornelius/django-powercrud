# G5.4.2 — Hard-timeout recovery verification

Implementation `9a950dd1` on `async_hardening/phase_G5`. The accepted source trace and pre-fix reproduction are in the [G5.4.1 report](phase_G_g5_4_1_results.md). The reviewer accepted the baseline by source review. The implementation runs below are separate.

Recovery now records settlement in the existing attempt evidence JSON after it obtains and bars the gate on an expired covered attempt and verifies exact ownership. The shared predicate accepts that evidence or existing worker-end evidence. Recovery keeps `ended_at` unset for a killed worker. It admits the canonical outcome before releasing protection and resumes normal publication and cleanup. Closed-execution receipt disposal and retirement use the same evidence check with their existing route, identity and retirement requirements.

## Real q2 supervisor

Ran five isolated test executions on PostgreSQL at Read Committed using a real q2 supervisor, worker, monitor and ORM broker. The test harness used `tests.settings` and set a 15-second worker timeout, 30-second broker retry, six-second lease and 15-second unresolved deadline. It ran under Python 3.15.3 and Django 6.1.2. It held the worker either inside the write transaction after a Book save or after commit at entry to attempt-end reporting. For the live control it suppressed renewal while keeping the transaction open. For the uncovered control it used a guarded callable admitted by a test manager without rollback coverage.

| Case | Result |
| --- | --- |
| Pre-commit kill | Actual q2 timeout and worker replacement. Recovery reported Failed, preserved both original Pages values, and released both locks. No retry deadline or worker-end report. |
| Pre-commit kill with late Stop | The matching Stop was accepted after lease expiry. Recovery reported Failed and released both locks. It did not report a cooperative Stop outcome. |
| Post-commit kill | Both changed values remained. Recovery reported Success and released both locks despite the missing worker-end report. |
| Expired live worker | Recovery reported that the gate could not be acquired and kept both locks while the writer was live. After q2 killed it, ordinary recovery released both locks. |
| Guarded callable without rollback evidence | Recovery reported “Attempt end still requires matching evidence.” The two locks remained and no recovery settlement was written. |

Each covered case replayed its signed package through the real ORM queue after recovery. The receipt was removed and the claim count stayed at one. The isolated probe was removed after use. The logs are distinct from the reviewer sandbox evidence.

For django-q2 1.11.1, the installed ORM broker selects receipts whose lock timestamp has passed and moves the timestamp forward by `Conf.RETRY` on each dequeue. A retained receipt becomes eligible again at each retry boundary while the queue is being consumed. The retained regression test advances the broker clock across two boundaries, verifies the same receipt is selected, then verifies its disposal and retirement after settlement.

## Regression verification

- Full server run with `./runproj exec env TASK_COORDINATOR_TEST_POSTGRES=1 ./runtests --pytest --suite all` passed serially. PowerCRUD and sample passed 1,270 with 24 skips and 119 browser cases deselected. Minimal settings passed five with two skips for the isolated dependency profiles. Bootstrap server passed 32. Coordinator passed all 146, including the real Redis and ORM receipt cases.
- The first coordinator run exposed a minimal execution identity that cannot qualify for settlement. The capability check now treats it as ineligible and preserves the existing commit recovery path. The final coordinator run passed with that correction.
- The focused Books retirement selection passed both cases, including the commit retirement test added after full-suite collection. It checks the verified late receipt, unchanged claim count, and retirement after receipt disposal for both effects. The rollback test also verifies that a mismatched generation keeps locks held and that deferred completion resumes after release.
- The focused Playwright dashboard test passed under both `tests.settings` and `tests.settings_bootstrap`. It checks Stop wording, continued polling into recovery pending, and the final no-records-changed message.

## Phase H

The two-connection gate probe and pre-commit hard kill still require a manual SQL Server run. Oracle and MySQL/MariaDB remain unverified. The [Phase H notes](../0_async_hardening-notes.md#interim-stable-documentation-through-phase-g) track operator guidance for hard-killed jobs without covered rollback evidence.

## Reviewer acceptance and permanent regression coverage

The reviewer accepted `dc413759..92cf1701` without blockers. Separate reviewer evidence at `92cf1701` used PostgreSQL 16 and Django 6.0 without Redis. The coordinator suite had 145 passes and one Redis-dependent failure. The PowerCRUD and sample server selection had 1,276 passes, 27 skips and zero failures. The reviewer did not run the supervisor or Playwright tests.

The permanent coordinator regression passed both its independent-connection gate and uncovered-attempt cases. They verify that a busy gate and absent rollback coverage both prevent recovery settlement and automatic release. The gate control also verifies that a covered attempt can settle once the gate holder exits.

Run all six real-supervisor cases explicitly from the Django container:

```bash
./runproj exec 'export POWERCRUD_Q2_HARD_KILL_TESTS=1 PYTEST_ADDOPTS="-s --no-cov"; ./runtests --pytest src/sample/tests/test_q2_hard_timeout.py'
```

All six committed-harness cases passed on PostgreSQL in 127.25 seconds. The default sample collection included none of them. The test module is excluded at collection unless `POWERCRUD_Q2_HARD_KILL_TESTS=1`. It uses the Django test database, a unique ORM queue and a separate process group for the supervisor, worker and monitor.

For the Phase H pre-commit check, use the SQL Server test settings with explicit Read Committed and ORM broker on the coordinator alias, and add `-k test_pre_commit_kill` to `PYTEST_ADDOPTS`. The probe logs the three database timestamps and requires automatic lock release and a Failed outcome, including when timestamp precision differs.
