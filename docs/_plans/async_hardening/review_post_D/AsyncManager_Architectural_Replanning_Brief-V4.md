# AsyncManager Hardening and django-task-coordinator — Architectural Review and Replanning Brief

## 1. Background and purpose

I commissioned an independent AI agent to review the AsyncManager hardening work on branch `async_hardening/final` at commit `30236fa8`, including the proposed extraction of a standalone Django package.

The detailed review is attached: **Review AsyncManager hardening and django-task-coordinator.md**.

The reviewer examined the implementation, ran the coordinator test suite (219 passed, 1 skipped), and independently reproduced several issues. The overall assessment was positive regarding the fundamental coordination architecture, reservation protocol, attempt tokens, lease management, WriteGuard and reconciliation mechanisms. However, the review identified significant shortcomings and opportunities for architectural simplification.

I subsequently discussed the findings and proposed direction with two AI agents, one of them the original reviewer. Their assessments have largely converged. However, each saw the other's reasoning during that discussion, so treat the convergence as agreement, not as independent confirmation.

**The purpose of this brief is to commission critical evaluation and revision of the Async hardening master plan, not to commence implementation.**

## 2. Independent evaluation of the review

Please assess the attached review against your knowledge of the codebase, existing architecture, development history and master plan. Do not adopt its findings or recommendations uncritically.

- Verify the demonstrated cache culling issue and reproduce it independently where practical. The reviewer's reproduction script is in Appendix A.
- Verify the analysis of `CONFLICT_TTL` and its multiple responsibilities.
- Assess the performance concerns around resource acquisition, renewal and WriteGuard.
- Verify the findings concerning unused settings, retirement markers, progress endpoint authorisation and lifecycle management.
- Assess the architectural boundaries and dependencies identified by the reviewer.
- Distinguish demonstrated defects, code-evident concerns, speculative risks and optional improvements.
- Identify any inaccuracies, omissions or recommendations with which you disagree.

The reviewer did not run the PostgreSQL or Redis acceptance tests or conduct testing under real q2 workers in separate processes. Bear these limitations in mind.

### Potential exposure in the currently released version

As a priority, investigate whether the currently released PowerCRUD implementation is also exposed to the cache eviction problem or related coordination weaknesses. If so, assess the severity and practical implications for existing users, whether an interim patch release is warranted, and whether configuration guidance or validation would provide an adequate interim mitigation.

Treat this as a potentially time-sensitive issue separate from the longer-term architectural work. Any interim patch would be made against the released code on `main`, not this branch.

This matters more because of the single-cutover preference in section 5. DDMS production will keep running the released implementation until the completed architecture ships, which may be months away. Assess the released version's exposure on that basis.

## 3. Proposed architectural direction

### 3.1 Authoritative database-backed coordination

The principal architectural change proposed is to move authoritative coordination state out of Django's cache abstraction and into dedicated, coordinator-owned database tables. This includes resource reservations, ownership, leases and associated authoritative lifecycle state.

The demonstrated cache culling issue illustrates the fundamental problem with storing correctness-critical information in infrastructure designed to hold disposable information. Redis is capable of supporting atomic coordination operations, but its reliability as an authoritative store depends on eviction policies, persistence configuration and operational practices.

| Responsibility | Proposed storage or mechanism |
|---|---|
| Resource reservations | Dedicated database tables |
| Ownership and leases | Dedicated database tables |
| Authoritative lifecycle state | Dedicated database tables |
| WriteGuard | Database-backed, potentially integrated with reservation tables |
| Progress reporting | Django cache |
| Other non-authoritative tracking information | Django cache where appropriate |
| Task execution and delivery | Existing execution backend |

Downstream applications must remain able to use Redis for progress reporting, general caching and task delivery.

I currently use Redis for coordination in DDMS production. I am comfortable migrating to database-backed coordination and do not wish to retain multiple authoritative storage implementations merely for backward compatibility.

The preference is therefore to implement a single database-backed authoritative store initially. Consider whether a clean storage interface would facilitate future alternative implementations, but do not introduce unnecessary abstraction or implement a new Redis store without a compelling justification.

### 3.2 Database agnosticism

**Both PowerCRUD and django-task-coordinator must remain database-agnostic.**

My PowerCRUD development environment uses PostgreSQL. DDMS uses Microsoft SQL Server in both development and production.

The objective is compatibility with any conforming Django database backend, including third-party backends such as `mssql-django`.

- Prefer the Django ORM and portable database abstractions.
- Avoid raw SQL and vendor-specific locking mechanisms.
- Avoid relying on database features that are not consistently available across backends.
- Maintain a single portable implementation rather than separate vendor-specific implementations.
- Prioritise database portability over database-specific performance optimisations.
- Identify and explicitly discuss any limitations in Django's abstractions that prevent portable correctness guarantees.

The reviewer's PostgreSQL-specific suggestions, including `ON CONFLICT` and advisory locks, should not be interpreted as implementation requirements.

Portable mechanisms worth investigating include database uniqueness constraints, atomic transactions, conditional updates, bulk ORM operations and database-side time expressions. These are candidate mechanisms, not an approved reservation algorithm.

Particular care is required around concurrent acquisition, expired claim reclamation, transaction isolation, deadlocks, database parameter limits and stale-worker write protection.

State explicitly the minimum transaction isolation the design assumes, and how it behaves under the backends' defaults. For example, SQL Server uses locking READ COMMITTED unless READ_COMMITTED_SNAPSHOT is enabled. Correctness must not depend on a backend-specific isolation setting.

### 3.3 Formal state machine

The existing coordinator effectively implements a state machine, but its transition rules are distributed across the implementation, with some lifecycle meaning also represented through flags.

The proposed improvement is to formalise and consolidate the state machine. The required outcomes are:

- Explicitly defined states, events, permitted transitions and transition guards.
- Explicit correctness invariants.
- Centralised transition rules enforced at runtime.
- Rejection of invalid transitions.
- Clear handling of expiry, retries, completion, force-close and reconciliation.
- Comprehensive, systematic transition testing.
- A state diagram and documentation that remain consistent with the implementation.
- Improved readability and independent auditability.

Consider typed records rather than loosely structured dictionaries, and table-driven or property-based testing, including Hypothesis stateful testing where appropriate.

The precise implementation is open. A transition table is one possible approach, not a mandated design.

The state machine should be formalised before implementing the new authoritative database store so that the required lifecycle behaviour is clearly specified independently of its storage implementation.

**Distinguish lifecycle states from storage-compensation states.** Some of the current states and flags exist because the cache has no multi-key transactions, not because the task lifecycle requires them. Examples include the pending-acquisition journal, `cleanup_pending`, and expiry being written lazily by read paths. A database store with real transactions may make these unnecessary. The formalisation should specify the lifecycle the coordinator guarantees. It should not formalise and polish mechanisms that the database store is expected to remove. For each existing state and flag, determine what it is for and whether it remains necessary under the proposed architecture. Some serve both lifecycle and storage purposes.

### 3.4 WriteGuard

WriteGuard is a coordinator responsibility rather than a PowerCRUD responsibility and should move into the standalone package.

The longer-term objective is to expose a general guarded-transaction capability that is not tied to PowerCRUD's bulk operations.

Investigate whether dedicated reservation tables allow WriteGuard to be absorbed into the same underlying mechanism, thereby reducing complexity and database overhead.

However, do not assume that integration is necessarily safe or straightforward. The design must demonstrate that existing stale-worker protection and transaction serialisation guarantees are preserved or strengthened.

The existing WriteGuard implementation is understood to be unreleased. Verify this and avoid unnecessarily committing to PowerCRUD-specific migration labels or table names before separation.

### 3.5 Lease and timeout management

The review identifies `CONFLICT_TTL` as serving three distinct purposes: maximum queue waiting time, running-worker lease duration and crash recovery delay. These responsibilities should be separated.

Investigate appropriate independent settings for:

- Maximum queue waiting time.
- Running-worker lease duration and renewal frequency.
- Maximum task or reservation duration.
- Ownership verification timeouts, particularly within database transactions.
- Cleanup and retention periods.

Review unused settings such as `MAX_TASK_DURATION` and `CLEANUP_GRACE_PERIOD`, and either give them meaningful semantics or remove them. Exact timings and configuration semantics remain open design decisions.

### 3.6 Performance and resource management

The review identified potentially significant scaling issues with large resource sets, including per-resource database operations, repeated serialisation of large reservation records and WriteGuard overhead.

The database redesign should explicitly investigate:

- Set-based and batched resource acquisition using portable ORM operations.
- Efficient ownership verification and lease renewal.
- Appropriate indexing and query design.
- Database parameter limits and batch sizes.
- Retirement marker and historical record retention.
- Database connection management, including connections used by lease-renewal threads.
- Lock contention, deadlocks and large bulk operations.

Redis is likely faster for individual operations, but a well-designed database implementation may be substantially more efficient for large resource sets. Do not assume either a performance improvement or deterioration without evidence. Establish meaningful benchmarks against the existing implementation.

### 3.7 Architectural simplification

A central objective of this work is to consolidate and simplify the architecture rather than undertake another round of incremental hardening that adds further complexity.

Preserve the existing correctness guarantees and failure-mode requirements, **not necessarily the mechanisms currently used to deliver them**.

Identify opportunities to eliminate redundant mechanisms, unnecessary state, legacy complexity and excessive coupling.

## 4. Package separation, identity and organisation

### 4.1 Rationale for extraction

The coordinator has potential standalone value to the Django community independently of PowerCRUD. Its distinctive capabilities include:

- Reserving sets of resources at task submission.
- Rejecting overlapping task launches.
- Supporting conflict checks before submission.
- Adding descendant resources during execution.
- Managing worker ownership and leases.
- Protecting cooperating database writers against stale-worker conflicts.
- Providing progress and lifecycle management alongside an existing task execution backend.

It is not intended to replace a task queue or become a general workflow orchestration framework.

### 4.2 Naming

| Element | Name |
|---|---|
| Distribution | `django-task-coordinator` |
| Principal public class | `TaskCoordinator` |
| Import package | To be decided: `task_coordinator` or `django_task_coordinator` |

The term *task* is preferred over *job*, particularly given Django ecosystem terminology and the longer-term intention to integrate with Django Tasks.

Consider consistent public API terminology, including `task_key`, execution identity, attempt identity and `resources`. Assess the reviewer's naming recommendations and recommend final persisted identifiers before separation.

### 4.3 Repository and packaging

Initially retain the coordinator within the PowerCRUD repository as an independently packaged subproject.

The proposed organisation is broadly:

- `packages/django-task-coordinator/`
- Independent `pyproject.toml`.
- Independent source directory.
- Independent tests and documentation.
- Coordinator-owned Django models and migrations.
- Independent package versioning and changelog.
- Workspace-based local development where appropriate.

PowerCRUD should consume the coordinator as a dependency while retaining its existing public AsyncManager interface through a thin compatibility or integration layer.

The coordinator should eventually be independently publishable to PyPI from the monorepo. A separate repository is not currently required. Reconsider that when adoption, independent consumers, additional execution backends or contributor activity justify it.

### 4.4 Package boundaries

Assess the reviewer's recommendations concerning what belongs in the coordinator and what remains in PowerCRUD.

In principle, the coordinator should own:

- Reservations and ownership.
- Lease management.
- Execution lifecycle and state transitions.
- Guarded transactions and WriteGuard.
- Reconciliation and cleanup.
- Execution backend abstractions and the existing q2 integration.
- General-purpose progress and tracking capabilities where appropriate.

PowerCRUD should retain:

- Its public AsyncManager compatibility interface.
- PowerCRUD-specific settings translation.
- Bulk operations and application-specific integration.
- HTMX-specific polling and response behaviour.
- Legacy compatibility mechanisms where required.

Whether progress, tracking and related views belong in the core or in optional coordinator modules remains open. The core should not depend on PowerCRUD or HTMX.

Consider how to establish an execution backend boundary that facilitates future Django Tasks integration without implementing additional execution backends in this round.

### 4.5 Persisted identifiers and compatibility

The independent review identifies several persisted identifiers that may outlive a deployment, including:

- Queued q2 callable paths.
- Completion hook paths.
- Manager class paths.
- Scheduled cleanup callable paths.
- Cache namespaces and key versions.
- Signal dispatch identifiers.
- Django app labels, model names and database table names.

Independently audit the codebase to verify that this inventory is complete. Determine which identifiers must remain compatible, which can change following a drained deployment, and which should be finalised during package separation.

Provide appropriate compatibility shims at existing import paths where justified. Avoid carrying unnecessary legacy mechanisms into the standalone package.

## 5. Proposed development sequencing

The agreed direction is to **undertake package separation before the substantive architectural redesign**. These are separate development exercises and should remain independently reviewable.

### Round 0 — Immediate assessment and safeguards

- Verify the independent review's findings.
- Investigate exposure in the currently released PowerCRUD version.
- Assess whether an interim patch release is warranted.
- Assess a temporary cache configuration safeguard, including validation of `MAX_ENTRIES` for culling-prone cache backends and Redis eviction requirements.
- Establish a reliable pre-separation test baseline. This must include running the existing concurrency and race tests against PostgreSQL rather than skipping them (see section 6).

Under the single-cutover preference, the separated but still cache-based code never reaches production. A Redis-specific baseline therefore matters less than it would if Round 1 were released. Running the Redis tests locally before and after separation is sufficient unless you identify a reason otherwise.

Increasing `MAX_ENTRIES` is an interim mitigation, not a fundamental correctness guarantee.

### Round 1 — Package separation

Establish django-task-coordinator as an independent subproject within the PowerCRUD repository. The objective is predominantly mechanical separation, preserving existing behaviour.

- Finalise package naming and persisted identifiers.
- Establish package structure, dependencies, settings and boundaries.
- Move coordinator functionality and WriteGuard into the package.
- Remove PowerCRUD and HTMX dependencies from the core.
- Establish the PowerCRUD compatibility layer.
- Preserve existing functionality and correctness guarantees.
- Keep existing tests passing, unmodified apart from import paths. Any test whose assertions must change indicates a behavioural change and should be raised, not absorbed.
- Verify that the package can build and operate independently.
- Keep mechanical moves and substantive logic changes in separate commits wherever practical.

Do not combine the database storage redesign with package separation.

### Round 2 — State machine formalisation

- Document existing lifecycle states, transitions, guards and invariants.
- Identify unnecessary or overlapping states and flags, and determine which remain necessary under the proposed architecture (section 3.3).
- Consolidate and enforce lifecycle transition rules.
- Establish systematic transition and failure-mode tests.
- Improve the readability and auditability of the implementation.

The resulting lifecycle specification should provide the behavioural foundation for the new storage architecture.

### Round 3 — Architectural redesign

- Design the database-backed authoritative store.
- Assess the appropriate storage interface.
- Redesign resource acquisition, renewal and reclamation.
- Resolve the relationship between reservations and WriteGuard.
- Separate lease, queue-wait and task-duration semantics.
- Address retention, cleanup, performance and resource management.
- Resolve remaining architectural and security issues identified in the review.
- Remove superseded mechanisms and unnecessary complexity.

The detailed ordering within this round should be determined through architectural planning.

### Round 4 — Validation and release preparation

- Validate concurrency and failure-recovery guarantees.
- Benchmark performance against the existing implementation.
- Validate large overlapping bulk operations.
- Verify PowerCRUD integration and DDMS compatibility.
- Complete migration and deployment procedures.
- Complete documentation.
- Undertake further independent architectural review where warranted.

### Round 5 — Publication and release

The preference is to publish django-task-coordinator as a 0.x package and subsequently release PowerCRUD 1.0 using it. The coordinator's public API need not be considered stable merely because PowerCRUD reaches 1.0.

Separate development rounds do not imply separate production releases. Prefer a single production cutover from the existing released implementation to the completed database-backed architecture, rather than requiring downstream users to undertake multiple drained deployments.

An interim patch release may be justified if the investigation of the currently released implementation identifies a significant existing defect.

## 6. Testing and database portability

I do not want database-specific implementations, database-specific test suites or a database compatibility matrix in CI.

The testing approach should be:

- A single portable test suite.
- Tests runnable against the configured Django database backend.
- Retain the existing CI arrangements. Run the portable concurrency and race tests against PostgreSQL before and after package separation, and during architectural validation. These runs may be local rather than in CI, but they must be a single documented command and a required item on the release checklist. SQLite serialises writes, so results from SQLite alone do not count as concurrency evidence. No additional database-specific CI infrastructure is required.
- A reliable baseline before package separation.
- Systematic testing of state transitions, concurrent acquisition, expiry, retries, stale-worker protection, transaction rollback and reconciliation.
- Meaningful performance and concurrency testing.

PowerCRUD development uses PostgreSQL, and DDMS development and production use Microsoft SQL Server. DDMS development therefore provides a real-world MSSQL integration validation environment.

Before release, include deliberate testing of large, overlapping bulk operations in the DDMS development environment to expose contention, deadlocks, lock escalation and other issues that ordinary development usage may not reveal.

The detailed testing strategy remains open, subject to these constraints. Distinguish intended database compatibility from verified compatibility in the documentation. Do not make unsupported claims about untested backends.

## 7. Deployment, migration and backward compatibility

PowerCRUD remains pre-1.0. I am comfortable introducing justified breaking changes with clear documentation and a safe upgrade procedure.

I currently use Redis-based coordination in DDMS production. It is not known whether other downstream applications use AsyncManager or Redis-based coordination. Investigate available adoption indicators if useful, but do not assume that download counts represent active AsyncManager users.

The preferred migration approach is to drain outstanding coordinated tasks before switching authoritative storage, rather than attempting to migrate live reservation state between Redis and the database.

The upgrade procedure must address:

- Preventing new coordinated task submissions.
- Pausing relevant scheduled submissions.
- Allowing existing queued and running tasks to finish.
- Accounting for unacknowledged messages, suppressed deliveries and pending retries.
- Completing reconciliation and cleanup.
- Verifying that no outstanding coordinated work remains.
- Preventing old and new coordination mechanisms from operating concurrently.
- Applying database migrations.
- Handling obsolete cache namespaces and retained records.
- Restarting application and worker processes safely.
- Re-enabling coordinated task submissions.

Assess whether existing operational controls are sufficient or whether a shared runtime maintenance flag or draining mechanism is justified.

A runtime flag would need to be understood by the old implementation before it could facilitate the migration. Do not introduce such a feature unnecessarily if a controlled maintenance window is sufficient.

I do not require a zero-downtime upgrade. A documented maintenance window is acceptable. Redis must remain usable for progress reporting, general caching and task delivery after migration.

Rolling deployments run old and new processes side by side, which conflicts with the requirement that old and new coordination never operate concurrently. The procedure must state this explicitly: stop all old web and worker processes before starting new ones. Coordinated tasks are launched from web processes as well as workers.

The procedure must also include a **rollback path**: what happens if the new release fails after migrations have been applied. State whether the migrations are additive so the old code can run alongside the new tables, and what draining and cleanup a rollback itself requires. A rollback must not lose or duplicate task executions, or leave resources incorrectly reserved, beyond what a normal drained deployment would allow. Duplicate execution is still bounded by q2's at-least-once delivery semantics.

## 8. Scope and non-goals

The objective is to deliver a reliable, maintainable, database-agnostic standalone coordinator while preserving PowerCRUD integration.

The following are not currently in scope unless a compelling architectural dependency is identified:

- Implementing Django Tasks or Celery execution backends.
- Implementing multiple authoritative storage backends.
- Introducing workflow orchestration.
- Introducing wait-instead-of-reject conflict handling.
- Introducing database-specific advisory locking.
- Moving the coordinator to a separate repository.
- Guaranteeing a zero-downtime migration.
- Committing to a stable 1.0 coordinator API.
- General feature expansion unrelated to the identified issues.

Design appropriate extension boundaries where justified, but avoid speculative generalisation and unnecessary abstraction.

## 9. Decisions and open questions

### Agreed direction

- Extract `django-task-coordinator` as an independently packaged subproject within the PowerCRUD repository.
- Use `TaskCoordinator` as the principal public class.
- Separate the package before substantive architectural redesign.
- Move WriteGuard into the coordinator.
- Use dedicated database tables for authoritative coordination.
- Retain Django cache, including Redis, for progress and other appropriate non-authoritative information.
- Initially favour one authoritative storage implementation.
- Formalise and enforce the state machine before implementing the database store.
- Maintain database-agnostic architecture and testing.
- Preserve correctness guarantees rather than existing implementation mechanisms.
- Prioritise simplification, correctness and maintainability.
- Retain PowerCRUD's public AsyncManager integration.
- Prefer one production cutover after architectural work is complete.

### Open design decisions

- Final import package name and persisted identifiers.
- Exact package boundaries and optional modules.
- Appropriate execution backend and storage interfaces.
- State machine representation and implementation.
- Database schema and reservation acquisition protocol.
- Whether and how WriteGuard can be integrated into reservation tables.
- Lease durations, timeout semantics and configuration.
- Retirement, cleanup and retention policies.
- Performance optimisation and database connection management.
- Progress endpoint authorisation and security responsibilities.
- Exact compatibility and migration mechanisms.
- Whether an interim patch release is required.
- Detailed testing and acceptance criteria.

Challenge any agreed direction if your evaluation identifies a material problem. Do not silently substitute a different architectural direction.

## 10. Requested deliverables

Please undertake the following planning exercise:

1. Independently evaluate the attached review and the proposed direction in this brief.
2. Report your agreements, disagreements, corrections and additional findings.
3. Investigate whether the currently released implementation requires an interim patch.
4. Review the existing Async hardening master plan and identify:
   - Completed work that remains valid.
   - Existing planned work that remains applicable.
   - Work superseded by the proposed architecture.
   - New work required.
5. Identify architectural risks, dependencies, unresolved questions and decisions requiring my approval.
6. Recommend a coherent revised master plan with:
   - Clearly separated development rounds.
   - Ordered tasks and dependencies.
   - Architectural design and review gates.
   - Acceptance criteria for each round.
   - Testing and validation requirements.
   - Migration and deployment requirements.
   - Release criteria.
7. Identify opportunities to reduce implementation complexity and maintenance burden.

**Planning documents and outputs:**

The async hardening plans follow an established structure in `docs/_plans/async_hardening/`. There is a master plan (`master.md`) and the top-level plan and notes (`0_async_hardening-plan.md` and `0_async_hardening-notes.md`). Each phase gets its own `phase_X/` folder with a granular plan, notes, audits and related files, created when that phase begins.

- Phases A to D are complete. Leave their content and their phase folders exactly as they are.
- Revise the plan from the next phase onwards. Consider how the development rounds in this brief map onto the existing phase convention (for example, Phases E, F, G…) and propose your own mapping. Take into account any existing Phase E planning or the `async_hardening/phase_E` branch, and state whether the new plan replaces or builds on it.
- **Do not modify the existing documents.** Write the revisions as drafts alongside them:
  - `master_DRAFT.md`
  - `0_async_hardening-plan_DRAFT.md`
  - `0_async_hardening-notes_DRAFT.md`
- Do not create phase folders or granular phase plans yet. Those follow the usual process once the revised plan is approved.
- Write the evaluation of the review and this brief, the investigation of the released version's exposure, and the decisions requiring my approval as **separate** draft documents in the same folder, not inside the master drafts. Name them consistently with the existing conventions and give them the `_DRAFT` suffix.

**Format:**

- Open the decisions document with a short list of the decisions that require my approval, each with your recommendation.
- Keep the master-level drafts concise and high-level. Granular detail belongs in the phase folders later. Do not restate this brief or the review.
- Mark each disagreement with the review or this brief explicitly, with your reasoning.

Once I have reviewed and approved the drafts, they replace the existing master documents and become the single source of truth. The independent review and this brief are inputs to that planning process, not competing implementation specifications.

**Do not commence implementation, modify application code or undertake architectural changes until the revised plan has been reviewed and approved.** Investigation, code inspection and appropriate verification of findings are authorised as part of the planning exercise.

## Appendix A — Reviewer's culling reproduction

Run from outside the repository, passing the repository's `src` directory as the argument. Requires Django 5.2. The cache alias is configured exactly as in `docs/mkdocs/guides/bulk_edit_async.md`.

```python
import os, sys, tempfile
sys.path.insert(0, sys.argv[1])
import django
from django.conf import settings
d = tempfile.mkdtemp()
settings.configure(
    INSTALLED_APPS=["django.contrib.contenttypes"],
    DATABASES={"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": os.path.join(d, "db.sqlite3")}},
    CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"},
            "powercrud_async": {"BACKEND": "django.core.cache.backends.db.DatabaseCache",
              "LOCATION": "powercrud_async_cache", "KEY_PREFIX": "powercrud", "TIMEOUT": None}},
    USE_TZ=True,
)
django.setup()
from django.core.management import call_command
call_command("createcachetable", verbosity=0)
from powercrud._coordinator.config import CoordinatorConfig
from powercrud._coordinator.manager import AsyncManager
m = AsyncManager(coordination_config=CoordinatorConfig(enabled=True, cache_name="powercrud_async"))
print("A reserves 400 books:", m.add_conflict_ids("task-A", {"shop.book": set(range(1, 401))}))
m.create_progress_key("task-A")   # one ordinary cache.set from the coordinator itself
lost = [pk for pk in range(1, 401) if not m.check_conflict({"shop.book": [pk]})]
print("books no longer protected after one progress write:", len(lost))
print("B acquires book", lost[0] if lost else None, ":",
      m.add_conflict_ids("task-B", {"shop.book": {lost[0]}}) if lost else "n/a")
```

Observed output: 400 reserved, 133 unprotected after one progress write, and task B acquires book 3.
