# Task Queue

## Phase 0 — Repository Audit

- [x] Read the existing `../catalog-agent` repository and record reusable components, architecture, weaknesses, and an explicit verdict in `AUDIT.md`.
- [x] Commit the audit at this repository's root.

## Phase 1 — Architecture Design

- [ ] Write `ARCHITECTURE.md` covering the requested stack decisions, schema, state machine, dual-write failures, idempotency algorithm, endpoint contracts, and reconciliation job.
- [ ] Check every requirement against the supplied execution plan before marking the phase complete.

## Phase 2 — Skeleton and Infrastructure

- [ ] Implement the FastAPI/PostgreSQL/Alembic/Docker Compose skeleton only after Phase 1 is complete.
- [ ] Meet the plan's migration, health endpoint, tests, CI, environment example, and JSON logging acceptance criteria.
