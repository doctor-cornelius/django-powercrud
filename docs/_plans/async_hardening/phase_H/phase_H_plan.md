# Phase H — Validate, rehearse and release

## Status

- ✅ Planning baseline established. `async_hardening/phase_H` started clean and synced at `50210714`, with the same tree as `cd8600b2`.
- ✅ Both background Books views use built-in persistence. The synchronous custom-validation view and its sample reference are already in place.
- 🔳 Release acceptance remains open. [Parent checklist](../0_async_hardening-plan.md#phase-h--validate-rehearse-and-release) · [Phase H notes](phase_H_notes.md)

## Next

- 🔳 Michael reviews this plan and authorizes H1 verification, including who provisions the dedicated SQL Server environment. Implementation, environment changes, rehearsal, production cutover and publication each require authorization for the work involved.

## H1 — Verify concurrency, recovery and performance

1. 🔳 **H1.1** Run the PostgreSQL server suites serially and run the opt-in q2 supervisor harness explicitly. Record the candidate, environment, commands, executed cases and results for overlapping and disjoint writers, rollback, timeout, fencing, Stop and late delivery.
2. 🔳 **H1.2** Exercise real SQL Server contention, gate lifetime and recovery using two connections and a separate q2 worker. Record native diagnostics, persisted timestamps and resource ownership. Verify the required cases ran in the dedicated test database.
3. 🔳 **H1.3** Verify retirement discovery and receipt settlement on SQL Server. Pass the 1,000-selected-record workload, including the high-link-density delete, and record the exploratory 2,500-row result separately.
4. 🔳 **H1.4** Compare the candidate and the recorded cache-era baseline back to back with the same benchmark and settings. Record timing and SQL medians for the representative workload matrix and assess the existing thresholds.

## H2 — Verify installed products and real delivery

1. 🔳 **H2.1** Build and inspect both wheels and sdists. Verify package contents, migrations, templates, static asset manifests, dependency metadata and clean installs outside the checkout.
2. 🔳 **H2.2** Run the standalone example against supported PostgreSQL settings with an actual q2 worker. Verify launch, progress, final outcome and resource reuse. Verify synchronous PowerCRUD with both optional distributions absent.
3. 🔳 **H2.3** Exercise installed PowerCRUD from browser submission through worker delivery, polling, history and release in DaisyUI and Bootstrap. Verify task-level access, Stop and delayed delivery. Run the candidate's Playwright suite and record its coverage.
4. 🔳 **H2.4** Verify the Books demos against the installed products, including the synchronous validation refusal and the manual mixed 1,000-Book edit. Audit dependent tests, benchmarks and docs, and carry the verified 0.9.18 behaviour change into the H3 guide.

## H3 — Rehearse drained upgrade and rollback

1. 🔳 **H3.1** Write the draft downstream guide for the agreed source versions, candidate and broker routes. Rehearse blocking submissions, pausing coordinated producers, draining and reconciling outstanding work, and proving old process shutdown.
2. 🔳 **H3.2** Rehearse migration and restart with the verified artifacts. Check retained data, obsolete cache handling, history and a new delivery before staged re-enablement.
3. 🔳 **H3.3** Rehearse rollback before and after new admissions, including after retirement compaction. Verify safe reader behaviour and preservation of outcomes, key reservations and delivery integrity. Record the supported recovery procedure and rerun substantive guide corrections.

## H4 — Verify stable documentation and release notes

1. 🔳 **H4.1** Publish-ready coordinator guide and package quick start cover the verified settings, example, lifecycle, protection and operator procedures. Reproduce the quick start from a clean installation.
2. 🔳 **H4.2** Audit and update the PowerCRUD docs, examples and deferred documentation register. Verify settings, API paths, site build and links against the candidate and its evidence.
3. 🔳 **H4.3** Finalize the rehearsed upgrade guide and both packages' release notes. Michael reviews the coordinator introduction and upgrade guide before publication.

## H5 — Publish in dependency order and cut over

1. 🔳 **H5.1** Verify an approved coordinator-specific release path from the monorepo. With publication authorized, release coordinator 0.x and verify the indexed artifact from a clean install.
2. 🔳 **H5.2** With publication authorized, release PowerCRUD through the protected-main release workflow. Verify the indexed PowerCRUD artifact resolves and runs against the published coordinator version that passed acceptance.
3. 🔳 **H5.3** With production cutover authorized, execute the rehearsed single drained cutover for coordinated users. Record the drain, migrations, startup, controlled smoke job and re-enablement checks.
