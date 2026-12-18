# Payments & Order Service architecture

The diagram shows the full Compose API. The payment endpoint lives in the orders router. The hosted portfolio demo uses a separate FastAPI app that runs a simulated capture at startup and exposes the saved scenario and health check over GET.

```mermaid
flowchart LR
  Client --> API["FastAPI"]

  subgraph Routes["Routes"]
    OrdersRoute["Orders · create / read / cancel"]
    PayRoute["Payments · POST /orders/{id}/pay"]
    WebhookRoute["Webhooks · POST /webhooks/razorpay"]
    HealthRoute["Health · GET /health"]
    AdminRoute["Admin · manual reconciliation"]
  end

  API --> OrdersRoute
  API --> PayRoute
  API --> WebhookRoute
  API --> HealthRoute
  API --> AdminRoute

  subgraph Services["Services"]
    Orders["Orders"]
    Payments["Payments"]
    Webhooks["Webhook processing"]
    Reconcile["Reconciliation"]
    Gate["Idempotency claim and replay"]
  end

  OrdersRoute --> Orders
  PayRoute --> Payments
  WebhookRoute -->|"Verify signature and event ID"| Webhooks
  AdminRoute -->|"Check admin token"| Reconcile
  Scheduler["Scheduled reconciliation · every 5 min if enabled"] --> Reconcile
  Orders -->|"Create and cancel"| Gate
  Payments -->|"Reserve attempt before provider call"| Gate
  Reconcile -->|"Replay verified inbox events"| Webhooks

  subgraph DB["PostgreSQL"]
    OrderRows["orders"]
    KeyRows["idempotency_keys"]
    AttemptRows["payment_attempts"]
    PaymentRows["provider_payments"]
    InboxRows["webhook_events"]
    TransitionRows["state_transitions"]
  end

  HealthRoute -->|"SELECT 1"| DB
  Gate --> KeyRows
  Orders --> OrderRows
  Orders --> TransitionRows
  Payments --> OrderRows
  Payments --> AttemptRows
  Payments --> TransitionRows
  Webhooks -->|"Deduplicate by event ID"| InboxRows
  Webhooks --> OrderRows
  Webhooks --> PaymentRows
  Webhooks --> TransitionRows
  Reconcile -->|"Read stale orders and claim lease"| OrderRows
  Reconcile --> AttemptRows
  Reconcile --> KeyRows
  Reconcile -->|"Apply provider payment state"| PaymentRows
  Reconcile --> TransitionRows

  Payments -->|"After reservation commits"| Adapter["RazorpayOrderProvider"]
  Reconcile -->|"After lease commits"| Adapter
  Adapter -.->|"HTTPS outside DB transaction"| Razorpay["Razorpay"]
  Razorpay -.->|"Signed event"| WebhookRoute
```

Dashed = external network call. Provider call is outside DB transaction. See [SOLUTION.md](../SOLUTION.md#transaction-boundaries-and-tests).

The client order mutations claim or replay their keys in `idempotency_keys`. Webhook processing deduplicates through its own event inbox. Payment creation commits the reservation, calls Razorpay, then writes the result in a fresh transaction. Reconciliation commits the lease, calls Razorpay, then checks the lease and applies the results in a fresh transaction.

Sources [FastAPI setup](../app/main.py#L30), [order and payment routes](../app/routers/orders.py#L34), [payment transactions](../app/services/payments.py#L186), [reconciliation](../app/services/reconciliation.py#L426), [schema migration](../alembic/versions/0001_initial_payment_schema.py#L23), and [demo entry point](../app/demo/server.py#L115).

```text
Client -> FastAPI -> orders, pay, webhooks, health, admin
Order mutations -> idempotency_keys -> order/payment writes
Signed webhooks -> webhook_events -> payment/order state
Scheduled reconciliation -> stale orders and leases -> repairs
Pay/reconcile -> adapter - - HTTPS outside transaction - -> Razorpay
```
