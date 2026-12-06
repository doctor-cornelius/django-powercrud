# Post-D review decisions

The Phase G decision superseded the SQL Server test requirement recorded below. PostgreSQL is the Phase G and Phase H verification scope. [Current database verification scope](../0_async_hardening-notes.md#database-verification-scope)

## Decisions agreed in Review 3.3

1. **Phase order.** Phase E preserves existing behaviour while extracting and verifying the independently installed package. Phase F formalises lifecycle rules, Phase G replaces authoritative cache storage, and Phase H validates and releases the completed design.
2. **Package and consumer boundary.** Build the coordinator independently at `packages/django-task-coordinator/` in the monorepo. Use the distribution name `django-task-coordinator` and retain q2 as the execution backend for this work. PowerCRUD uses the package as an optional dependency. Check for import-name conflicts in the supported environments and settle the Django app label before writing migrations or moving persisted paths.
3. **Progress access.** The coordinator provides progress data. If it ships a standalone HTTP endpoint, the host application must explicitly determine who can see each task. The endpoint must return safe denial and error responses. PowerCRUD keeps its HTMX polling contract. Any change in who can access PowerCRUD's existing progress endpoint requires an explicit decision.
4. **Release strategy and verification.** Plan one production cutover for coordinated workloads after the database-backed design is verified. Retain a portable test suite, repeat the PostgreSQL race tests and verify the design in a dedicated SQL Server test environment before release. DDMS does not use PowerCRUD async. Its separate q2 schedules are outside the cutover.
5. **Public and legacy names.** The preferred standalone entry point is `from task_coordinator import TaskCoordinator`. PowerCRUD keeps `AsyncManager` as its public API. Preserve the old public imports, settings, hook paths and URL names and routes through a compatibility layer. Inventory names embedded in queued work and retained state to determine which need shims and which can transition after a drain.

## Phase E acceptance

- **E1 — Identity and compatibility.** Record package and app identity, artifact and versioning policy, supported dependencies and persisted identifiers. Keep PowerCRUD's old public imports, hooks, settings and URLs working through the first PowerCRUD release that uses the extracted package and at least one subsequent PowerCRUD minor release. Announce any removal as a breaking change. [Phase A compatibility decision](../phase_A/phase_A_notes.md#questions-to-settle-together)
- **E2 — Behaviour-preserving move.** Install the coordinator without PowerCRUD. Keep the existing guarded-write guarantee and cache-era behaviour through extraction. The unreleased WriteGuard model, migration identity and API do not carry a public compatibility commitment. Record intentional boundary changes separately and repeat the existing behavioural assertions after the move.
- **E3 — Installed packages.** Pass the existing tests and install the built packages in clean environments. Run a standalone job with the coordinator installed and PowerCRUD absent. Use the installed coordinator for a PowerCRUD async operation and verify synchronous PowerCRUD with neither the coordinator nor django-q2 installed. This checks what users get from installation as well as what passes from source.
- **E4 — Baseline and handoff.** Repeat the six Review 2 behaviours after extraction, verify legacy compatibility and record issue 13 evidence. Production publication belongs to Phase H.

## Acceptance across the redesign

The finished design must substantially reduce coordination complexity. At Phase G closeout, show what mechanisms were removed, where ownership and lifecycle decisions are made, and how cleanup works. Phase H reviews that evidence alongside correctness and compatibility. The extraction can temporarily add integration code to preserve compatibility.

## Decisions reserved for later gates

| Gate | Decision and default |
| --- | --- |
| Phase F | Agree lifecycle invariants and event meanings. Treat missing outcome evidence as uncertainty and distinguish a never-started task from a stopped attempt. |
| Phase G | Agree supported database aliases, isolation and the stale-worker transaction proof. Treat separate coordinator and application database aliases as unsupported for atomic guarded writes unless a mechanism is demonstrated. Remove the separate WriteGuard mechanism if the authoritative reservations can provide the same guarantees. Set lease values, retention and task-key reuse once the protocol is clear. |
| Phase H | Confirm the SQL Server test environment and evidence, upgrade and rollback steps and final PowerCRUD release version. Aim for coordinator 0.x followed by PowerCRUD 1.0, subject to readiness. Use a maintenance window with a proven drain and migration ordering. |

The next step is a fresh detailed Phase E plan drawn from the [approved overall checklist](../0_async_hardening-plan.md#phase-e--extract-and-verify-the-coordinator-package).
