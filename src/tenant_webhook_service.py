"""Tenant onboarding webhook flow for a privacy-first SaaS backend."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from dataclasses import dataclass
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class InfraiError(RuntimeError):
    def __init__(self, code: str, detail: Any, status: int):
        super().__init__(f"Infrai request rejected: {code}")
        self.code, self.detail, self.status = code, detail, status


class InfraiClient:
    def __init__(self, base_url: str | None = None, api_key: str | None = None):
        self.base_url = (base_url or os.environ.get("INFRAI_BASE_URL", "https://api.infrai.cc")).rstrip("/")
        self.api_key = api_key or os.environ["INFRAI_API_KEY"]

    def request(self, method: str, path: str, body: dict[str, Any] | None = None, query: str = "") -> dict[str, Any]:
        payload = None if body is None else json.dumps(body).encode()
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        for attempt in range(4):
            request = Request(f"{self.base_url}{path}{query}", data=payload, headers=headers, method=method)
            try:
                with urlopen(request, timeout=20) as response:
                    status, raw, response_headers = response.status, response.read(), response.headers
            except HTTPError as exc:
                status, raw, response_headers = exc.code, exc.read(), exc.headers
            except URLError as exc:
                if attempt == 3:
                    raise RuntimeError(f"transport error: {exc.reason}") from exc
                time.sleep(2**attempt)
                continue
            envelope = json.loads(raw.decode() or "{}")
            if status == 429 and attempt < 3:
                retry_after = int(response_headers.get("Retry-After", "0") or 0)
                time.sleep(retry_after or 2**attempt)
                continue
            if not envelope.get("ok"):
                error = envelope.get("error") or {}
                raise InfraiError(error.get("code", "REQUEST_REJECTED"), error, status)
            return envelope
        raise RuntimeError("request retry budget exhausted")


@dataclass(frozen=True)
class TenantOnboarding:
    tenant_id: str
    admin_email: str


def signature_is_valid(payload: bytes, signature: str, secret: str) -> bool:
    expected = hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def onboard_tenant(client: InfraiClient, tenant: TenantOnboarding, callback_url: str, secret: str) -> dict[str, Any]:
    """Register one tenant's event callback and return its webhook record."""
    result = client.request(
        "POST",
        "/v1/account/webhooks/register",
        {"url": callback_url, "events": ["account.created"], "description": f"onboarding:{tenant.tenant_id}", "secret": secret},
    )
    return result["data"]


def recover_failed_deliveries(client: InfraiClient, webhook_id: str, queue: str) -> int:
    """Inspect delivery records and redrive only failed message identifiers."""
    deliveries = client.request("GET", f"/v1/account/webhooks/deliveries/{webhook_id}")["data"]["items"]
    failed = [
        item["delivery_id"] for item in deliveries
        if item.get("response_status") is not None and item["response_status"] >= 400
    ]
    for message_id in failed:
        client.request("POST", f"/v1/queue/dlq/redrive/{queue}", {"message_id": message_id})
    return len(failed)


def verify_incoming_event(raw_body: bytes, signature: str, secret: str) -> dict[str, Any]:
    if not signature_is_valid(raw_body, signature, secret):
        raise ValueError("invalid webhook signature")
    return json.loads(raw_body.decode())


def main() -> None:
    callback_url = os.environ["INFRAI_WEBHOOK_URL"]
    tenant = TenantOnboarding("clinic-042", "admin@example.health")
    client = InfraiClient()
    webhook = onboard_tenant(client, tenant, callback_url, os.environ["INFRAI_WEBHOOK_SECRET"])
    count = recover_failed_deliveries(client, str(webhook["webhook_id"]), "tenant-events")
    print(json.dumps({"tenant_id": tenant.tenant_id, "webhook_id": webhook["webhook_id"], "redriven": count}))


if __name__ == "__main__":
    main()
