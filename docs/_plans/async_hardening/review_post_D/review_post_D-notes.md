# Post-D review notes

## Scope and starting point

- Review the hardened implementation in `async_hardening/final`. The released-version audit and interim patch decision are outside this review. DDMS has PowerCRUD async disabled. Its existing django-q2 schedules are independent of task coordination.
- Keep planning and evidence on `async_hardening/review`. The independent review used `30236fa8`, which is also the commit at the local tracking ref `origin/async_hardening/final` at setup. The local `async_hardening/final` is at `8463ee20`. The two trees differ only in `CHANGELOG.md`, `pyproject.toml` and `uv.lock`. Use `8463ee20`, the parent of the review branch's initial documentation commit, as the pre-extraction baseline. Pin the revision and dependency versions in the test record.
- Preserve the Phase A–D evidence. The proposed sequence is package separation, lifecycle formalisation, database-backed coordination, then validation and one production cutover.

## Plan Phases

### Review 1 — Verify the findings that affect the roadmap

- The [Review 1 audit results](review_1_audit_results.md) record the verified baseline, four passing Compose cases and the source findings. The culling issue is independently reproduced, and the final ownership check rolled back a managed write with and without WriteGuard.
- Inputs are the [independent review](<Review AsyncManager hardening and django-task-coordinator.md>) and the [V4 brief](AsyncManager_Architectural_Replanning_Brief-V4.md). The review reports lost reservations after a progress write and successful acquisition by a second task. The audit will distinguish that result from what happens when a built-in guarded worker attempts to commit.
- The audit supports keeping extraction first. It identifies the timeout, lifecycle, progress authorisation and package boundary decisions to carry forward. Schema, performance tuning and the final guarded-transaction API belong to later design work.

### Review 2 — Establish the pre-extraction baseline

- The [Review 2 baseline results](review_2_baseline_results.md) record six passing Compose cases with zero skips. The PowerCRUD selection covers PostgreSQL DatabaseCache and Redis lease loss and lifecycle ordering, plus the PostgreSQL WriteGuard handover. The coordinator selection covers the Redis process race.
- Repeat those selections after extraction and use the [Phase D walkthrough](../phase_D/phase_D_notes.md#d21-live-browser-walkthrough) as the existing normal-worker evidence.

### Review 3 — Draft the revised roadmap

- The [review evaluation](../review_evaluation.md) maps the previous overall checklist into the revised sequence. The deleted Phase E draft was outside the source material.
- Review 3.3 approved the [roadmap](../master.md), [checklist](../0_async_hardening-plan.md) and [shared notes](../0_async_hardening-notes.md). The [review decisions](../review_decisions.md) record the agreed package names, PowerCRUD compatibility, progress access, acceptance criteria and design goals. The detailed Phase E plan is the next work.
