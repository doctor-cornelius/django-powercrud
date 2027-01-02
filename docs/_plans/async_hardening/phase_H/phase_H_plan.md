# Phase H — Validate and release

## Status

- ✅ Planning baseline established on the Phase H branch rebased onto released PowerCRUD 0.9.19. Phase G run and review evidence predates the rebase.
- ✅ Both background Books views use built-in persistence. The synchronous custom-validation view and its sample reference are already in place.
- 🔳 Release acceptance remains open. [Parent checklist](../0_async_hardening-plan.md#phase-h--validate-and-release) · [Phase H notes](phase_H_notes.md)

## Next

- 🔳 Michael reads the coordinator Overview and tries the rebuilt dev stack before merging and releasing.

## ✅ H1 — Verify concurrency, recovery and performance

1. ✅ **H1.1** Fix and verify protected Collector deletion and the exact verified-row boundary. PostgreSQL server and q2 supervisor evidence is recorded. External review cleared the signal-reassignment blocker before SQL Server work.
2. ✅ **H1.2** Keep an opt-in Compose profile, pinned SQL Server and test runner, test settings and one documented manual command. The live run verified contention, fencing, attempt gate lifetime, native completion deferral and hard-timeout recovery.
3. ✅ **H1.3** Verify retirement and receipt settlement on SQL Server. The two 1,000-Book workloads, 1,000-parent two-FK delete and exploratory 2,500-Book workload checked the exact surviving rows.
4. ✅ **H1.4** Compare the candidate and the cache-era baseline back to back. All four update workloads met their thresholds. [Paired benchmark](phase_H_h1_4_results.md)

## ✅ H2 — Verify installed products and real delivery

1. ✅ **H2.1** Build and inspect both wheels and sdists. Verify package contents, migrations, templates, static asset manifests, dependency metadata and clean installs outside the checkout.
2. ✅ **H2.2** Run the standalone example against supported PostgreSQL settings with an actual q2 worker. Verify launch, progress, final outcome and resource reuse. Verify synchronous PowerCRUD with both optional distributions absent.
3. ✅ **H2.3** Exercise installed PowerCRUD from browser submission through worker delivery, polling, history and release in DaisyUI and Bootstrap. Verify task-level access, Stop and delayed delivery. Run the candidate's Playwright suite and record its coverage.
4. ✅ **H2.4** Verify the Books demos against the installed products, including the synchronous validation refusal and the manual mixed 1,000-Book edit. Audit dependent tests, benchmarks and docs, and record the verified 0.9.18 behaviour change for the H3 upgrade note.
5. ✅ **H2.5** Install released 0.9.19 with representative application data. Upgrade to the candidate artifacts, apply migrations, verify that existing data is intact and complete one background job. Follow the documented downgrade steps back to 0.9.19 and verify that the app runs and application data is intact. Record the exact schema steps for H3.

## H3 — Verify stable documentation and release notes

1. ✅ **H3.1** Publish-ready coordinator guide and package quick start cover the verified settings, example, lifecycle, protection and operator procedures. Reproduce the quick start from a clean installation.
2. ✅ **H3.2** Audit and update the PowerCRUD docs, examples and deferred documentation register. Verify settings, API paths, site build and links against the candidate and its evidence.
3. 🔳 **H3.3** The reviewer accepted the documentation and release notes. The PowerCRUD release notes carry the upgrade instructions. Michael’s reading of the [coordinator Overview](../../../mkdocs/task-coordinator/index.md) remains open.

## H4 — Bundle Task Coordinator in PowerCRUD 0.10.0

1. ✅ **H4.A** Move the coordinator to `powercrud.task_coordinator`, preserve its Django app identity, and verify isolation from the rest of PowerCRUD. The coordinator ships inside PowerCRUD 0.10.0.
2. ✅ **H4.B** Update the coordinator guides, consolidate the release text, and pass the strict site build and link check. External review accepted A–B at `674418a9` and cleared the release-note follow-up.
3. ✅ **H4.C** Rebuilt dev, verified server and browser regressions, and verified trial wheel and sdist contents, installed runtime and the 0.9.19 upgrade using the release notes. The H2.5 downgrade evidence carries forward. The dev stack is ready for Michael, who merges to main and handles the version bump, tag and release. [H4.C evidence](phase_H_notes.md#h4c-verification)
4. 🔳 **H4.D** After Michael releases and requests verification, check the index install, real background job, synchronous-only install and published documentation.
