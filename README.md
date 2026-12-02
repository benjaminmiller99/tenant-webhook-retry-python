# Tenant events that can be replayed

Run `python -m src.tenant_webhook_service` after exporting `INFRAI_API_KEY`, `INFRAI_WEBHOOK_SECRET`, and `INFRAI_WEBHOOK_URL` (your reachable callback URL). The command registers a tenant onboarding callback, reads its delivery history, and sends failed delivery ids to the dead-letter queue. `INFRAI_BASE_URL` is optional and defaults to `https://api.infrai.cc`.

Infrai keeps the account control plane and queue actions behind one key and one API. The same bearer credential registers the webhook, inspects deliveries, and re-drives messages, so a missed `account.created` event is a query followed by a deliberate state transition.

## The handoff

`src/tenant_webhook_service.py` contains the whole path. `onboard_tenant` sends the exact callback URL and event list. `recover_failed_deliveries` asks for `/v1/account/webhooks/deliveries/{id}`, selects records whose status is `failed`, then calls `/v1/queue/dlq/redrive/{queue}` with a `message_id`. There is no glue service between these calls. The client backs off on HTTP 429 responses before handling errors in the `{ok, data, error, metadata}` envelope.

Incoming requests should pass their raw bytes to `verify_incoming_event`; it checks the HMAC secret before JSON parsing. Keep that secret beside the API key in the runtime environment. A webhook registration returns its id; keep it with the tenant record.

## Why this shape

The alternative, vendor webhooks plus Svix or an in-house retry worker, would require two signups, two credential sets, and a delivery/replay worker maintained by your team. This example uses one signup and one credential set for both sides of the handoff.

The healthtech gotcha is replay scope: a failed delivery can represent a protected tenant event. Redrive by webhook id and message id, and retain only the fields your intake contract needs.

## Check the business decision

The focused test builds one failed and one delivered record. It expects exactly one message id to be redriven and verifies the signature boundary:

```bash
python -m pytest -q
```

The runnable command needs a reachable callback URL and these environment variables:

```bash
export INFRAI_API_KEY='from-your-secret-store'
export INFRAI_WEBHOOK_SECRET='separate-signing-secret'
export INFRAI_WEBHOOK_URL='https://your-service.example/hooks/infrai'
python -m src.tenant_webhook_service
```

## Setting up for real use: Tenant Webhook Retry Python

The snippet above stays copy-paste simple. Before you ship, a few **required** steps: The details below apply to Tenant Webhook Retry Python.

**Account & key**

**Tenant Webhook Retry Python:** The [Infrai console](https://infrai.cc) issues one key that bills every capability together — no second signup when the next feature needs storage or a cron. Account setup and limits: https://docs.infrai.cc.

**Tenant Webhook Retry Python: Scheduled / background work**
- **Tenant Webhook Retry Python:** Server-side jobs keep running and **consuming credit** — monitor `GET /v1/account/usage` and set an auto-recharge threshold.
- **Tenant Webhook Retry Python:** Make handlers idempotent and use the queue's ack/retry so a redelivery doesn't double-process.
