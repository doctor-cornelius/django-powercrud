# G5.2 — Cache fault isolation

Implementation base `e4ef9c94`. Product candidate `8363b1aa`. G5.1 is complete. The reviewer accepted G5.2 without blockers for `e4ef9c94..cbcdec1a`. G5.3 owns deletion of the legacy store and WriteGuard.

## Regression and fix

The reviewer reproduced the failing regression at `0564dd32` and its pass at `644018ed`. Their PostgreSQL sandbox had no Redis and reported the same eight Redis-dependent failures at both ends of the range, with coordinator passes increasing from 248 to 253. Their focused PowerCRUD selection reported 118 passes and two skips at the tip, up from 115 passes. They did not run benchmarks or the Bootstrap and minimal-settings selections. The proposal to move optional cache deletion after commit remains a separate decision for Michael.

- `0564dd32` reproduced the completion defect on PostgreSQL. The test failed because the cache exception prevented required cleanup and recovery returned no cleaned execution. `644018ed` scoped a logged exception handler and savepoint to optional cache deletion. The same test passed after the fix.
- The follow-up test in `03e79a44` reproduced a separate transaction failure. A missing Django DatabaseCache table caused subsequent SQL in the enclosing transaction to fail with PostgreSQL's aborted-transaction error. `8363b1aa` isolated progress reads, writes and invalidation on a transactional DatabaseCache route. The focused test passed. Ordinary Redis and file-backed progress do not take this progress-operation savepoint.
- Required hook errors remain visible and leave the durable obligation pending. No public API, schema, timing policy, callback claim semantics or write fence changed.

## Database authority and fault evidence

| Path | Authority and exercised evidence |
| --- | --- |
| Launch and deferred access | The writer database owns pending principal, promotion, identity and resource reservation. The routed bulk POST tests inject a cached foreign principal, exercise owner and outsider polling before promotion, and check authorization again after promotion and through the GET race. |
| Polling and Stop | Durable identity, action-specific grants and exact execution/attempt targets decide access and Stop. The Authors tests use an actual ORM-queued worker and monitor, with eviction and stale done progress as separate cases. Polling preserves the execution's state and evidence. The final response follows the database commit or rollback. |
| Admission and execution | Signed delivery identity, exact attempt admission, durable lease and resource ownership, and the covered-write transaction determine admission and effects. The DatabaseCache failure test uses real SQL on the caller's connection and checks that the transaction stays usable. |
| Outcome and recovery | Committed evidence and admitted canonical outcome determine finality and release. A missing optional cached result cannot prevent recovery of a marked commit. Tests verify the original outcome, single callback claim and cleanup flag across cache exceptions. Bundled dashboard tracking obtains authority from the database observation, and the optional progress read has no bearing on the terminal decision. |
| Retirement | Durable finality, submission settlement, release and broker receipt evidence determine compaction. The ORM delivery test uses a real worker and monitor process to dispose of a matching late copy. A genuine cleanup-hook failure retains full identity; the cache-only failure permits compaction to the permanent marker. |

The bounded timeout test held the injected cache call while a separate PostgreSQL connection attempted NOWAIT. The probe received SQLSTATE `55P03` during the wait and acquired the execution lock after recovery returned. This is a controlled, two-second-bounded probe, not a measurement of a network outage. Cleanup retains its transaction boundary, so a slow cache call can delay lock release until the backend returns or times out. The recovery SQL capture records the savepoint and the retirement capture checks one rollback to a savepoint for the injected cache deletion failure.

Legacy correctness cache families remain in source until G5.3. They do not supply authority to the normal database-backed paths audited here. The G5.1 progress-helper finding remains in the removal inventory; a direct call to that legacy-oriented helper can still consult the cached retirement marker for display setup.

## Approved follow-up — delete optional progress after commit

Michael approved moving only the optional progress delete out of the locked cleanup transaction. Completion schedules it after writing the settled cleanup flag. Retirement schedules it after writing the compact marker. Both use `transaction.on_commit` on the coordinator database alias. The callback logs its own cache errors. Required cleanup stays in the transaction, and a failed hook or rollback cannot trigger the delete.

- The separate completion regression commit `0e529a1c` and retirement regression commit `7292d633` both failed before the fix with PostgreSQL NOWAIT lock refusal. After the product fix in `bc81556f`, a separate connection acquired the execution row while the injected cache delete waited. It saw the committed cleanup flag in completion and the committed retired marker in retirement. These are actual commits in transaction tests.
- The tests verify that a failed required hook leaves cleanup unsettled, a failed completion flag write suppresses deletion, and callbacks registered in a rolled-back retirement transaction do not run. Deliberately retained progress entries with no expiry remain in cache after the injected failure. Database observation still reports the durable final state without returning that stale progress.
- A hung cache still stalls the calling worker, monitor or recovery thread. The database row lock is already free. The Phase H documentation register now calls for a finite cache socket timeout. The earlier lock measurement above is historical evidence from before this follow-up.

Focused serial verification on the follow-up passed 51 coordinator tests on PostgreSQL and 36 PowerCRUD tests with zero failures or skips. The coordinator selection was `test_database_execution.py` plus the real ORM and Redis retirement test in `test_launch_delivery.py`. The PowerCRUD selection was the Authors Stop fault cases, the deferred Books bulk POST cases, and `test_async_polling.py`. The full suites below are the reviewed G5.2 baseline. No benchmark was rerun.

## F6 comparison

Baseline `bbf98cef`, available at `refs/heads/benchmarks/g4-f6-baseline`. Count physical Python lines in tracked coordinator package source including migrations and initializers, using the F6 rules. [Counting rules](../phase_F/phase_F_notes.md#reproducible-f6-baseline)

| Coordinator source | F6 | G5.2 product candidate |
| --- | ---: | ---: |
| Python files | 21 | 35 |
| Physical lines | 5,491 | 8,193 |
| First-party correctness cache families in source | 17 | 17, retained until G5.3 |
| First-party cache families supplying authority on audited database paths | 17 on the F6 cache path | 0 |

The coordinator source diff against F6 adds 2,758 and removes 56 lines, with 14 added and 11 modified files. The PowerCRUD product diff adds 456 and removes 68 lines in 12 files. F6's 29-field cache reservation remains in legacy source. The durable representation splits responsibility across Execution (12 fields), Attempt (8), AttemptGate (3), Resource (3), and PendingAccess (5 including the implicit primary key). The nested execution evidence contains ownership, settlement, closure and three separate completion obligations. The retired execution is an Execution row with compact evidence containing status and outcome uncertainty. Optional q2 result caching is tracked outside the 17 first-party families. Refresh these counts on the final G5.3 candidate.

| G5.2 slice | Product files and lines added/removed | Test files and lines added/removed |
| --- | --- | --- |
| G5.1 docs closeout `5974cbd0` | 0 | 0 |
| Cleanup regression `0564dd32` | 0 | 1, +36/−1 |
| Cleanup fix `644018ed` | 1, +10/−1 | 0 |
| Fault and access tests `03e79a44` | 0 | 4, +111/−8 |
| Display SQL fix `8363b1aa` | 1, +17/−3 | 0 |
| Result miss and retirement probes `5fe24107` | 0 | 2, +18/−3 |

### Historical runtime comparison and final rerun trigger

At 990 rows with PostgreSQL at Read Committed, the recorded F6 → G4.2 worker medians were scalar **17.533 → 15.825 s**, FK **18.263 → 16.797 s**, M2M **20.578 → 21.650 s**, mixed **20.994 → 22.425 s**, and delete **13.669 → 0.496 s**. The linked G4 results record revisions, SQL by phase and workload parameters. These figures are historical, including the monitor phase; they do not measure G5.2's new cleanup savepoint. The historical scalar, FK and M2M ratios meet the 1.5× target and 2× ceiling; mixed meets the 2× ceiling. [F6 worker figures](phase_G_g4_results.md#final-990-row-measurement-pass) · [G4.2 figures](phase_G_g4_results.md#final-990-row-follow-up)

The diff leaves progress cadence, the exact checkpoint and lease checks, scalar lock reuse and 500-row checks, resource and ownership batching, mixed FK/M2M batching, and launch preflight intact. It changes the implementation of progress I/O on the worker path and adds a savepoint to completion and retirement. Record this as a trigger for the single database-only 990-row rerun on the final G5 tree. The focused probes here measure the cleanup transaction behavior, not the 990-row runtime.

## Server verification

Executed serially in the dev Django container through `runtests` on product candidate `8363b1aa`.

```bash
./runproj exec 'TASK_COORDINATOR_TEST_POSTGRES=1 ./runtests --pytest --suite coordinator'
./runproj exec './runtests --pytest --suite powercrud'
```

| Selection | Passed | Skipped | Failed |
| --- | ---: | ---: | ---: |
| Coordinator on PostgreSQL | 258 | 0 | 0 |
| PowerCRUD default server | 1,285 | 24 | 0 |
| PowerCRUD minimal settings | 5 | 2 | 0 |
| PowerCRUD Bootstrap server | 32 | 0 | 0 |

The default settings skip Bootstrap-only cases and deselect 119 Playwright cases. The minimal-settings skips require an isolated q2-absent environment and blocked optional imports. The follow-up result-miss and retirement savepoint assertions are test-only and passed a separate focused rerun (2 passed, zero skips and failures). The final test-tree diff against F6 adds 4,263 and removes 27 lines across 17 files under the two test directories. These are local results, separate from the reviewer's earlier Redis-unavailable results.
