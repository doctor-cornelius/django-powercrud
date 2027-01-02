# Post-D review evaluation

This evaluation uses the [Review 1 audit](review_1_audit_results.md), [Review 2 baseline](review_2_baseline_results.md), [independent review](<Review AsyncManager hardening and django-task-coordinator.md>) and [V4 brief](AsyncManager_Architectural_Replanning_Brief-V4.md). The released version was excluded by the updated scope.

The Phase G decision superseded the SQL Server verification proposed in this evaluation. [Current database verification scope](../0_async_hardening-notes.md#database-verification-scope)

## Findings and judgment

| Finding | Evidence and effect on the roadmap |
| --- | --- |
| DatabaseCache culling | Independently reproduced. One progress write removed 133 of 400 reservations and the second task acquired a resource whose reservation had disappeared. The high-capacity control passed for that fixture. The managed write rolled back when the final ownership check detected the loss, with or without WriteGuard. Treat cache capacity as an operating limit and adopt an authoritative database store before production cutover. |
| Ownership and transactional protection | The original reservation and attempt model provides useful guarantees. The optional WriteGuard provides a separate database handover guarantee for cooperating writers. Review 2 re-verified that handover on PostgreSQL. Preserve both guarantees and prove the new transaction boundary before consolidating them. |
| Lease and lifecycle | Source inspection confirmed three roles for `CONFLICT_TTL`, potentially long ownership waits inside transactions, unused timeout settings, cache recovery journals and retirement markers without a timeout. The audit also identified a possible started-then-stopped expiry misclassification. Give it a focused lifecycle test before settling the new states. |
| Progress authorisation and coupling | Source inspection confirmed that the default PowerCRUD route delegates without checking task access, and that response handling includes retained details and exception text. The audit also verified residual settings, hook and HTMX coupling. Agree an access contract before exposing an optional standalone route and retain PowerCRUD's presentation contract at the consumer boundary. |
| Performance and portability | Source inspection confirms per-resource work and full reservation serialisation. Reviewer timings were not rerun. Cross-host skew, descendant deadlock and alternative isolation concerns remain hypotheses to validate. Benchmark representative workloads and test actual contention before claiming performance or backend guarantees. |
| Existing verification | Review 2 passed six PostgreSQL and Redis cases with zero skips. The renewal test injects exceptions. Separate Phase D evidence covers normal q2 delivery. Neither record certifies the future database store or SQL Server. |

## Where the recommendations differ and what changed in scope

V4 already favours extraction first and one production cutover. The first three points below address recommendations in the original independent review. The remaining points explain a design qualification and scope changes agreed after V4.

- **Disagree with the original review's storage-first sequence and early publication.** First isolate the package and verify behaviour against the same tests and installed artifacts. Then formalise the lifecycle and change storage against an agreed contract. Publish after the database-backed version passes cutover acceptance.
- **Disagree with retaining Redis as a second authoritative store and mandating PostgreSQL locking or upsert techniques.** Each authoritative backend multiplies concurrency and maintenance work. Preserve Redis for progress and delivery. Use portable database operations and verify them on PostgreSQL and SQL Server.
- **Disagree with adding database-specific suites or mandatory Redis and PostgreSQL CI services for this roadmap.** Use the existing portable suite and repeat its backend checks in Compose at extraction and release gates. Keep backend coverage explicit and do not imply untested support.
- **Qualify V4's suggestion that retirement and cleanup flags may disappear.** A transaction can replace some cache coordination journals. External cleanup, publication and delayed delivery still require their own retry and retention semantics.
- **Correct V4's DDMS and release assumptions.** DDMS does not run PowerCRUD async. Its unrelated q2 schedules are outside the cutover scope. SQL Server verification remains a deliberate test exercise, and release exposure and an interim patch are outside Review 3.

## Effect on existing work

| Area | Disposition |
| --- | --- |
| Phases A–D | Keep the contracts, issue dispositions, backend evidence and sample coverage. Keep issue 13 open until the boundary is proven with installed artifacts. |
| Existing overall extraction and integration checklist | Carry package isolation, migration inventory, suite separation, standalone example, optional consumer wiring and installed-artifact verification into Phase E. Repeat end-to-end acceptance against the completed design in Phase H. |
| Cache-based release and incremental cache remedies | Preserve the cache implementation for comparison during development. Replace its role as authoritative store before release. Treat larger cache capacity as mitigation for a bounded workload. |
| New work | Add the lifecycle gate in Phase F, the portable store and guarded-write design gate in Phase G, and final SQL Server, benchmark, rollback and single-cutover evidence in Phase H. |

The key dependency is the link between reservation ownership and the transaction that writes application rows. If those live on different database aliases, the design must say what guarantee can actually be provided there. A schema decision should follow that answer. The [review decisions](review_decisions.md) record the approved direction and the decisions reserved for later gates.
