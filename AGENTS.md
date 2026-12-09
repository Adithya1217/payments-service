# Project Instructions

Read `TASKS.md`, `STATUS.md`, `DECISIONS.md`, and `ROADMAP.md` before taking work. `AUDIT.md` is the source-backed Phase 0 finding.

The sibling `../catalog-agent` repository is the source project; treat it as read-only unless a task explicitly asks to change it. Work only in this service repository.

Payment authorization must be deterministic and server-owned. An LLM may help interpret a request or explain a decision, but it must never choose the final amount, authorize a charge, or bypass order state rules. Derive payable amounts from persisted server data and validate every client-supplied identifier and value.

Keep credentials out of source, logs, commits, and reports. Use environment variables and blank `.env.example` values. Use Razorpay test mode only. Do not send messages, publish, push a remote branch, or make paid calls unless the person explicitly asks.

Each phase stays open until its listed acceptance criteria are met. Report what was inspected or run, with file and line evidence; do not claim a check passed unless it actually ran.
