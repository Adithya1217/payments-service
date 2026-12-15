# Payments & Order Service project instructions

- Read [PROBLEM.md](PROBLEM.md) and [SOLUTION.md](SOLUTION.md) for the audit, architecture, and current milestone. Follow [the deployment guide](docs/deploy.md) for the hosted demo.
- Keep work in this repository. Treat the sibling catalog-agent repository as read-only.
- Keep payment authorization deterministic and server-owned. Derive integer paise amounts from persisted data, validate client input, and preserve idempotency and order-state checks.
- Use Razorpay Test Mode only. Keep credentials out of source, logs, commits, and reports. Publish or push only with explicit direction.
- Record the checks that actually ran and their outcomes. Keep each milestone open until its acceptance criteria pass.
