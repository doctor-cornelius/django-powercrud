# Background task coordination roadmap

Roadmap approved in Review 3.3 on 2 December 2026. See the [overall checklist](0_async_hardening-plan.md), [shared notes](0_async_hardening-notes.md), and [review decisions](review_post_D/review_decisions.md).

- ✅ Phase A — Define ownership, behaviour and verification.
- ✅ Phase B — Establish the internal coordinator boundary.
- ✅ Phase C — Harden configuration and lifecycle.
- ✅ Phase D — Verify separation and document the PowerCRUD contract.
- ✅ Phase E — Extract and verify an independently installable coordinator in the monorepo.
- ✅ [Phase F](0_async_hardening-plan.md#phase-f--formalise-and-enforce-the-lifecycle) — Enforce lifecycle and delivery rules, verify authorised stop, and hand off to Phase G.
- ✅ Phase G — Replace authoritative cache coordination with a portable database store, prove guarded-write outcomes and safe handover, and verify removal against the [F6 inventory and baseline](phase_F/phase_F_notes.md#phase-g-acceptance).
- 🔳 [Phase H](phase_H/phase_H_plan.md) — Bundle Task Coordinator in PowerCRUD 0.10.0 and verify trial artifacts. Michael reviews the coordinator Overview, merges to main and releases.

django-q2 remains the execution backend for this programme. Additional execution adapters are future work.
