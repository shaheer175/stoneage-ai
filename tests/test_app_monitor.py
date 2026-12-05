import httpx

from stoneage_ai.app.approvals import Approvals, parse_approval
from stoneage_ai.app.dialer import VicidialClient
from stoneage_ai.app.monitor import Monitor
from stoneage_ai.app.store import Store


def page(level, waiting, logged, free, in_calls, paused=0):
    w = f"{waiting} calls waiting" if waiting else "NO LIVE CALLS WAITING"
    return (f"DIAL LEVEL: {level}<br>{w}<br>{logged} agents logged in {in_calls} agents in calls "
            f"{free} agents waiting {paused} paused agents 0 agents in dead calls 0 agents in dispo")


class Floor:
    def __init__(self):
        self.fronter = page(2.5, 0, 20, 6, 14)
        self.verifier = page(0, 0, 10, 4, 6)
        self.writes = []

    def factory(self, name):
        def handler(req: httpx.Request):
            if req.method == "POST":
                self.writes.append(req)
            return httpx.Response(200, text=self.fronter if name == "fronter" else self.verifier)
        return VicidialClient(name, f"https://{name}.example/vicidial/admin.php", "u", "p",
                              transport=httpx.MockTransport(handler))


async def test_shadow_mode_never_writes_and_logs_would_be_cut():
    floor, store = Floor(), Store(":memory:")
    alerts = []
    m = Monitor(store, floor.factory, campaign_map={"1001": ["001"]}, notify=alerts.append)
    t = 1000.0
    await m.tick(now=t)
    # Heavy verifier queue: nobody free, 6 calls waiting.
    floor.verifier = page(0, 6, 10, 0, 10)
    await m.tick(now=t + 15)
    d = m.states["1001"].last_decision
    assert d.action.value == "CUT_HEAVY" and d.to_level == 1.5  # 2.5 - 2.0 = 0.5, held at the 1.5 floor
    assert floor.writes == []
    rows = store.recent_decisions(10)
    assert rows[0]["mode"] == "SHADOW" and rows[0]["executed"] == 0
    # The next reading at the real level is not mistaken for a manual change.
    await m.tick(now=t + 30)
    assert "outside the AI" not in m.states["1001"].last_decision.summary()
    assert floor.writes == []


async def test_live_mode_locked_without_env(monkeypatch):
    monkeypatch.delenv("STONEAGE_ALLOW_LIVE", raising=False)
    m = Monitor(Store(":memory:"), lambda n: None)
    assert "locked" in m.set_mode("LIVE", "test")
    assert m.mode == "SHADOW"
    monkeypatch.setenv("STONEAGE_ALLOW_LIVE", "1")
    m.set_mode("LIVE", "test")
    assert m.mode == "LIVE"


async def test_live_mode_applies_and_verifies(monkeypatch):
    monkeypatch.setenv("STONEAGE_ALLOW_LIVE", "1")
    floor, store = Floor(), Store(":memory:")
    m = Monitor(store, floor.factory, campaign_map={"1001": ["001"]})
    m.set_mode("LIVE", "test")
    await m.tick(now=1000.0)
    floor.verifier = page(0, 6, 10, 0, 10)
    floor.fronter = floor.fronter  # read-back page still says 2.5 -> verification fails -> freeze
    await m.tick(now=1015.0)
    assert len(floor.writes) == 1
    assert any(a["kind"] == "dial_level_change" for a in store.recent_audit())
    await m.tick(now=1030.0)
    assert m.states["1001"].last_decision.action.value == "FREEZE"


async def test_no_fronter_login_reports_setup():
    m = Monitor(Store(":memory:"), lambda n: None)
    await m.tick()
    assert "not set up" in m.last_error


def test_parse_approval():
    assert parse_approval("OK 1234") == ("approve", "1234")
    assert parse_approval("ok1234") == ("approve", "1234")
    assert parse_approval("haan 4321") == ("approve", "4321")
    assert parse_approval("cancel 1234") == ("reject", "1234")
    assert parse_approval("ok") is None
    assert parse_approval("ok 1234 and raise more") is None


async def test_approvals_flow():
    store = Store(":memory:")
    ap = Approvals(store)
    ran = []

    async def ex(p):
        ran.append(p)
        return "done"

    ap.register("x", ex)
    p = ap.create("x", {"a": 1}, "do x", "test")
    assert (await ap.approve("0000", "me")).startswith("No pending")
    assert await ap.approve(p.code, "me") == "done" and ran == [{"a": 1}]
    assert (await ap.approve(p.code, "me")).startswith("No pending")
