# Background task coordination roadmap

Roadmap approved in Review 3.3 on 2 December 2026. See the [overall checklist](0_async_hardening-plan.md), [shared notes](0_async_hardening-notes.md), and [review decisions](review_post_D/review_decisions.md).

- ✅ Phase A — Define ownership, behaviour and verification.
- ✅ Phase B — Establish the internal coordinator boundary.
- ✅ Phase C — Harden configuration and lifecycle.
- ✅ Phase D — Verify separation and document the PowerCRUD contract.
- ✅ Phase E — Extract and verify an independently installable coordinator in the monorepo.
- 🔳 [Phase F](phase_F/phase_F_plan.md) — Enforce lifecycle evidence and delivery rules, and verify authorised stop requests.
- 🔳 Phase G — Implement a portable authoritative store and prove guarded-write outcomes and safe handover.
- 🔳 Phase H — Validate the installed products, rehearse upgrade and rollback, and release with one coordinated cutover.

django-q2 remains the execution backend for this programme. Additional execution adapters are future work.
