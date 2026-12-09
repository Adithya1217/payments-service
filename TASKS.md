# Task Queue

## Phase 0 — Repository Audit

- [x] Read the existing `../catalog-agent` repository and record reusable components, architecture, weaknesses, and an explicit verdict in `AUDIT.md`.
- [x] Commit the audit at this repository's root.

## Phase 1 — Architecture Design

- [x] Draft `ARCHITECTURE.md` covering stack decisions, schema, state machine, dual-write failures, idempotency, endpoint contracts, and reconciliation.
- [x] Cross-check the draft against all seven required sections in the supplied execution plan.
- [x] Resolve the four review findings in the design: failed-then-captured payment events, exact cached-202 replay, cancel/pay serialization, and complete receipt recovery.
- [ ] Get the independent Payments Reviewer pass after its free-model provider setup is available, then resolve findings before starting Phase 2.

## Phase 2 — Skeleton and Infrastructure

- [ ] Implement the FastAPI/PostgreSQL/Alembic/Docker Compose skeleton only after Phase 1 is complete.
- [ ] Meet the plan's migration, health endpoint, tests, CI, environment example, and JSON logging acceptance criteria.
