import hashlib
import hmac
import json
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient


@pytest.fixture
def app_client(tmp_path, monkeypatch):
    monkeypatch.setenv("STONEAGE_SECRET_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("STONEAGE_ADMIN_TOKEN", "test-admin-pass")
    monkeypatch.setenv("STONEAGE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("STONEAGE_MONITOR", "0")
    monkeypatch.setenv("STONEAGE_INSECURE_COOKIE", "1")
    import importlib
    import stoneage_ai.app.main as main
    importlib.reload(main)
    with TestClient(main.app) as c:
        yield c, main


def login(c):
    r = c.post("/login", data={"password": "test-admin-pass"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"


def test_ui_requires_login(app_client):
    c, _ = app_client
    assert c.get("/api/status").status_code == 401
    assert c.get("/", follow_redirects=False).headers["location"] == "/login"
    r = c.post("/login", data={"password": "wrong"}, follow_redirects=False)
    assert "bad" in r.headers["location"]


def test_setup_never_returns_secrets(app_client, tmp_path):
    c, _ = app_client
    login(c)
    c.post("/api/setup", json={"fronter_user": "Stoneagebrain", "fronter_pass": "s3cret-value",
                               "anthropic_api_key": "sk-test-xyz"})
    body = c.get("/api/setup").text
    assert "s3cret-value" not in body and "sk-test-xyz" not in body
    st = c.get("/api/setup").json()
    assert st["fronter_pass"] is True and st["fronter_user"] == "Stoneagebrain"
    assert st["verifier_pass"] is False
    raw = (tmp_path / "secrets.enc").read_bytes()
    assert b"s3cret-value" not in raw
    # Empty value keeps the stored one.
    c.post("/api/setup", json={"fronter_pass": ""})
    assert c.get("/api/setup").json()["fronter_pass"] is True
    audit = c.get("/api/status").text
    assert "s3cret-value" not in audit


def test_whatsapp_verify_and_signature(app_client):
    c, main = app_client
    login(c)
    c.post("/api/setup", json={"wa_verify_token": "vt-123", "wa_app_secret": "appsecret",
                               "wa_allowed_numbers": "+92 300 1234567"})
    ok = c.get("/whatsapp/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "vt-123",
                                            "hub.challenge": "42"})
    assert ok.status_code == 200 and ok.text == "42"
    assert c.get("/whatsapp/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "no",
                                              "hub.challenge": "42"}).status_code == 403
    payload = json.dumps({"entry": [{"changes": [{"value": {"messages": [
        {"id": "m1", "from": "15550001111", "type": "text", "text": {"body": "status"}}]}}]}]}).encode()
    assert c.post("/whatsapp/webhook", content=payload,
                  headers={"x-hub-signature-256": "sha256=bad"}).status_code == 403
    sig = "sha256=" + hmac.new(b"appsecret", payload, hashlib.sha256).hexdigest()
    r = c.post("/whatsapp/webhook", content=payload, headers={"x-hub-signature-256": sig})
    assert r.status_code == 200
    # Unknown number is ignored (never reaches the AI).
    kinds = [a["kind"] for a in main.ctx.store.recent_audit()]
    assert "ignored_unknown_number" in kinds


def test_chat_approval_handled_in_code(app_client):
    c, main = app_client
    login(c)
    r = c.post("/api/chat", json={"text": "OK 9999"}).json()
    assert r["reply"].startswith("No pending")
    p = main.ctx.approvals.create("dial_level", {"campaign": "1001", "level": 2.0}, "Set 1001 to 2.0", "test")
    r = c.post("/api/chat", json={"text": f"OK {p.code}"}).json()
    assert "SHADOW" in r["reply"]  # refused: not LIVE


class FakeMessages:
    def __init__(self, script):
        self.script, self.calls = list(script), []

    async def create(self, **kw):
        self.calls.append(kw)
        return self.script.pop(0)


def block(**kw):
    return SimpleNamespace(**kw)


async def test_agent_tool_loop(tmp_path):
    from stoneage_ai.app.agent import Agent
    from stoneage_ai.app.approvals import Approvals
    from stoneage_ai.app.monitor import Monitor
    from stoneage_ai.app.store import Store
    store = Store(":memory:")
    mon = Monitor(store, lambda n: None)
    ap = Approvals(store)
    agent = Agent(store, mon, ap, lambda: "k")
    fake = FakeMessages([
        SimpleNamespace(stop_reason="tool_use", content=[
            block(type="tool_use", id="t1", name="propose_dial_level",
                  input={"campaign": "1001", "level": 3.0, "reason": "idle agents"})]),
        SimpleNamespace(stop_reason="end_turn", content=[block(type="text", text="Code bhej diya.")]),
    ])
    agent._client = lambda: SimpleNamespace(beta=SimpleNamespace(messages=fake))
    reply = await agent.chat("web", "owner", "1001 ko 3 kar do")
    assert reply == "Code bhej diya."
    assert len(ap.list()) == 1 and ap.list()[0].payload == {"campaign": "1001", "level": 3.0}
    first = fake.calls[0]
    assert first["model"] == "claude-opus-5-5" and first["fallbacks"] == "default"
    assert "server-side-fallback-2026-07-01" in first["betas"]
    tool_result = fake.calls[1]["messages"][-1]["content"][0]
    assert tool_result["type"] == "tool_result" and "OK " in tool_result["content"]
    hist = store.chat_history("web", "owner")
    assert [h["role"] for h in hist] == ["user", "assistant"]
