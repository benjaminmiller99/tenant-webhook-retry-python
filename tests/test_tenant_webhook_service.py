import json

from src.tenant_webhook_service import InfraiClient, TenantOnboarding, onboard_tenant, recover_failed_deliveries, verify_incoming_event


class FakeClient(InfraiClient):
    def __init__(self):
        self.calls = []

    def request(self, method, path, body=None, query=""):
        self.calls.append((method, path, body))
        if path.endswith("register"):
            return {"ok": True, "data": {"webhook_id": "wh_1"}}
        if "deliveries" in path:
            return {"ok": True, "data": {"items": [{"delivery_id": "m1", "event": "account.created", "response_status": 500, "attempts": 1}, {"delivery_id": "m2", "event": "account.created", "response_status": 200, "attempts": 1}], "next_cursor": None}}
        return {"ok": True, "data": {}}


def test_main_uses_configured_callback(monkeypatch, capsys):
    import src.tenant_webhook_service as service

    client = FakeClient()
    monkeypatch.setenv("INFRAI_WEBHOOK_URL", "https://controlled.example/hook")
    monkeypatch.setenv("INFRAI_WEBHOOK_SECRET", "test-secret")
    monkeypatch.setattr(service, "InfraiClient", lambda: client)
    service.main()
    assert client.calls[0][2]["url"] == "https://controlled.example/hook"
    assert json.loads(capsys.readouterr().out)["webhook_id"] == "wh_1"


def test_onboarding_redrives_only_failed_delivery_and_verifies_signature():
    client = FakeClient()
    webhook = onboard_tenant(client, TenantOnboarding("t1", "admin@clinic.test"), "https://example.test/hook", "secret")
    assert webhook["webhook_id"] == "wh_1"
    assert client.calls[0][2]["events"] == ["account.created"]
    assert recover_failed_deliveries(client, "wh_1", "tenant-events") == 1
    assert client.calls[-1][0:2] == ("POST", "/v1/queue/dlq/redrive/tenant-events")
    assert client.calls[-1][2] == {"message_id": "m1"}
    raw = json.dumps({"tenant_id": "t1"}).encode()
    import hashlib, hmac
    sig = hmac.new(b"secret", raw, hashlib.sha256).hexdigest()
    assert verify_incoming_event(raw, sig, "secret")["tenant_id"] == "t1"


def test_redrives_each_failed_delivery_separately():
    class MultipleFailures(FakeClient):
        def request(self, method, path, body=None, query=""):
            if "deliveries" in path:
                return {"data": {"items": [{"delivery_id": "m1", "response_status": 500}, {"delivery_id": "m2", "response_status": 200}, {"delivery_id": "m3", "response_status": 404}, {"delivery_id": "m4", "response_status": None}], "next_cursor": None}}
            return super().request(method, path, body, query)

    client = MultipleFailures()
    assert recover_failed_deliveries(client, "wh_1", "tenant-events") == 2
    assert client.calls == [
        ("POST", "/v1/queue/dlq/redrive/tenant-events", {"message_id": "m1"}),
        ("POST", "/v1/queue/dlq/redrive/tenant-events", {"message_id": "m3"}),
    ]


def test_rate_limit_error_envelope_retries_before_raising(monkeypatch):
    from io import BytesIO
    from urllib.error import HTTPError
    import src.tenant_webhook_service as service

    calls = []
    sleeps = []

    class Response:
        status = 200
        headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self):
            return b'{"ok": true, "data": {}}'

    def urlopen(request, timeout):
        calls.append(request)
        if len(calls) == 1:
            raise HTTPError(request.full_url, 429, "rate limited", {"Retry-After": "2"},
                            BytesIO(b'{"ok": false, "error": {"code": "RATE_LIMITED"}}'))
        return Response()

    monkeypatch.setattr(service, "urlopen", urlopen)
    monkeypatch.setattr(service.time, "sleep", sleeps.append)
    assert InfraiClient(api_key="test").request("GET", "/test")["ok"]
    assert len(calls) == 2
    assert sleeps == [2]
