# Phase G — Replace authoritative cache storage

## Status

✅ G1 design approved on 5 December 2026. ✅ G2 implementation, internal verification and independent review are complete. 🔳 G3–G5 are open. [Phase G parent tasks](../0_async_hardening-plan.md#phase-g--replace-authoritative-cache-storage) · [G2 review closure](phase_G_notes.md#independent-g2-review-closure)

## Next

G3.5 acceptance and WriteGuard review are next. [G3.4 evidence](phase_G_notes.md#g34--retirement-and-late-delivery-evidence)

## G1 — Review the guarded-write design before implementation

1. ✅ **G1.1** Define the transaction scope, isolation and routed dependent writes for the agreed single coordinator database. The implementer records the alias and transaction map, supported combinations and rejection or uncertainty rules. The reviewer checks the map against the normal write paths.
2. ✅ **G1.2** Show how the covered writes and commit marker commit or roll back together on the actual write alias. Specify how recovery fences out the old attempt before interpreting an absent marker. The implementer supplies the lock, visibility and failure-order traces. The external reviewer checks both sides of handover and the mismatched-alias case.
3. ✅ **G1.3** Review ORM-only database access, row locking, state storage, Stop and renewal, and PostgreSQL behavioural proof. The implementer records the proposed schema, field comparison against F6 and evidence requirements. The external reviewer records findings and the user approves the design and support scope before product code starts.

## ✅ G2 — Replace authoritative cache records with coordinator-owned database tables

1. ✅ **G2.1** Implement durable execution, attempt, resource and access records and their conditional transitions. The implementer records database-fixture results for atomic multi-resource acquisition, duplicate and first-claim races, uncertain submission, competing stop and retry, exact-attempt renewal and matching release.
2. ✅ **G2.2** Implement and verify commit evidence, reconciliation, replacement and stale-worker rollback. The implementer records separate-connection results on each backend in scope, with the actual write alias, isolation, lock order, committed rows and fence outcome.
3. ✅ **G2.3** Verify exclusion for overlapping and disjoint batches, dynamically added descendants and competing form, inline and delete writes. The implementer records separate-connection tests and real POST outcomes for both handover orders, matching guard coverage, replacement cleanup, and exact-owner release or audited override for unresolved cases.

✅ **Independent G2 review.** The reviewer cleared all four follow-ups at `849eb0ff`. [G2 review closure](phase_G_notes.md#independent-g2-review-closure)

## G3 — Set deadlines and retention and verify recovery and replacement

1. ✅ **G3.1 — Timing and configuration.** Implement the approved queue, signed delivery, lease, retry, unresolved recovery, schedule, result visibility and resource-initialization settings. Use the configured database's clock through the Django ORM for cross-host deadline decisions. Validate settings at startup and effective q2 options at submission, including the agreed deprecation and removal warnings. Run the G3 behavioural tests on PostgreSQL. The implementer records decisions just before and after deadlines with deliberately fast and slow application clocks, and verifies that a healthy worker admitted before its signed delivery deadline can keep renewing its lease and finish after that deadline. [Verification evidence](phase_G_notes.md#g31--implementation-and-verification)
    1. ✅ Test the startup checks for delivery window at least as long as queue wait plus retry window, q2 ORM retry strictly greater than q2 timeout, and a lease long enough for its derived renewal interval.
    2. ✅ Honour Django's `databases` argument in the coordinator startup check. Test settings-only checks with the alias omitted and capability checks with it included. Check version-dependent features such as MySQL/MariaDB `nowait` only when the alias is included. Warn that capabilities could not be verified if the connection fails, and test that warning.
    3. ✅ Test that MySQL/MariaDB E002 tells operators to set `OPTIONS['isolation_level'] = 'read committed'` explicitly. Django's implicit default still fails the coordinator check.
2. ✅ **G3.2 — Worker failure and operator recovery.** Close admission at the unresolved deadline while preserving protection, evidence and outstanding obligations. Log unresolved closures and provide the management command listing unresolved executions and held resources. The implementer records committed or rolled-back writes, observed outcome and held resources, and documents the audited exact-owner recovery procedure for stranded protection. [Verification evidence](phase_G_notes.md#g32--exact-owner-operator-recovery)
    1. ✅ Handle database and contention errors after the guarded worker block. Close the affected connection, suppress the delivery result and let the reconciler settle the attempt. Verify recovery after a lost COMMIT reply through the worker path.
    2. ✅ Report a stopped standalone attempt with a covered rollback as `stopped` with `outcome_unknown = True` when its wider effects remain unproved.
3. ✅ **G3.3 — Dev sample, interrupted completion and scheduled recovery.**
    1. ✅ **Switch the dev sample to database-backed coordination first.** Add `task_coordinator` to the sample's `INSTALLED_APPS`, set `TASK_COORDINATOR_DATABASE_ALIAS = "default"`, configure PostgreSQL Read Committed explicitly on `default`, and apply the coordinator migrations to the dev database. Make this the sample's default configuration.
    2. ✅ **Recover unfinished completion work.** Discover pending obligations even after resource release. Recover publication with its original visibility deadline, preserve at most one completion callback attempt, and resume external cleanup without touching replacement ownership. Record interruptions after outcome admission, callback claim and resource release, and real q2 delivery evidence for each obligation, including duplicate receipts and expired public results. Verify recovery after interruption leads to unresolved closure and matching evidence settles the attempt later.
    3. ✅ **Configure and verify scheduled recovery in the dev sample.** Warn when the recovery schedule is missing or misconfigured. Once the recovery pass is available, install its five-minute schedule in the sample and record evidence that q2 executes it.
4. ✅ **G3.4 — Retirement and late delivery.** Enforce single-use task keys and compact eligible ORM and Redis executions to permanent markers once submission, protection and obligations have settled and broker-specific checks pass. Retain full execution identity indefinitely for SQS, IronMQ, MongoDB and custom brokers, with retirement disabled for those brokers. Check the marker before classifying a signed delivery as unclassifiable. The implementer records marker lookup and receipt disposition for real q2 ORM and Redis late or already-dequeued copies, including in-flight ORM enqueue and Redis messages still queued past expiry. Verify active, uncertain, final and missing-record cases with missing and stale progress, block retirement on inconsistent durable ownership or admission evidence, and document the Phase H legacy drain prerequisites. [Verification evidence](phase_G_notes.md#g34--retirement-and-late-delivery-evidence)
5. 🔳 **G3.5 — Acceptance and WriteGuard review.** Run the G3 acceptance checks and review replacement protections before consolidating WriteGuard or retiring cache mechanisms. The external reviewer checks G2 and G3 evidence for managed and ordinary writes on the same alias and records covered configurations and gaps. The user approves the resulting guard disposition.

## G4 — Measure resource and query costs

1. 🔳 **G4.1** Measure baseline and database-backed runs on representative small, large, mixed-resource and overlapping batches. The implementer records commits, workload, actual queries, timings, lock waits and connections on the tested backends.
2. 🔳 **G4.2** Address material contention, batching, backend parameter limits and connection-lifetime risks. The implementer records before-and-after measurements and runs the lifecycle and rollback cases again where a cost change affects the write path. The reviewer checks the remaining costs and their effect on stop, renewal and handover.

## G5 — Verify removal of the cache-backed coordination store

1. 🔳 **G5.1** Resolve every F6 inventory item through deletion or retention with a written justification approved by the user. The implementer records the disposition, replacement guarantee, code reference and verification evidence against each F6 row.
2. 🔳 **G5.2** Publish the measured comparison against the F6 baseline and demonstrate zero cache-dependent correctness paths, including authorisation. The implementer records the source and runtime comparisons and cache-unavailable, cache-evicted and stale-cache results. The external reviewer checks the correctness-path audit and the user reviews the comparison.
3. 🔳 **G5.3** Verify capability-based backend validation and the startup system check before deleting the cache-backed fallback. Any exception to fallback removal requires explicit user approval and a stated reason. The implementer records removed entry points, compatibility readers and settings, and the final no-fallback verification. The reviewer confirms the code and configuration match the recorded disposition.
