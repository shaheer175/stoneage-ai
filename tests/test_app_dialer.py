from pathlib import Path

import httpx
import pytest

from stoneage_ai.app.dialer import (DialerError, VicidialClient, parse_campaign_dial_level, parse_realtime)

FIX = Path(__file__).parent / "fixtures"


def test_parse_busy_realtime():
    r = parse_realtime((FIX / "realtime_busy.html").read_text())
    assert r.dial_level == 2.5
    assert r.dialable_leads == 18234 and r.hopper == 4998 and r.dropped_pct == 1.73
    assert r.dial_method == "RATIO"
    assert (r.active_calls, r.calls_ringing, r.calls_waiting) == (14, 6, 3)
    assert (r.agents_logged_in, r.agents_in_calls, r.agents_waiting, r.agents_paused) == (22, 15, 0, 4)
    assert (r.agents_dead, r.agents_dispo) == (1, 2)
    assert r.oldest_wait_s == 65
    assert r.warnings == []
    s = r.to_snapshot("fronter", 100.0)
    assert s.agents_in_call == 18 and s.agents_ready == 0 and s.calls_waiting == 3 and s.dial_level == 2.5


def test_parse_quiet_realtime():
    r = parse_realtime((FIX / "realtime_quiet.html").read_text())
    assert r.dial_level == 1.9 and r.calls_waiting == 0 and r.agents_waiting == 7
    assert r.oldest_wait_s is None and r.warnings == []


def test_parse_unknown_page_warns_not_crashes():
    r = parse_realtime("<html>Login required</html>")
    assert r.dial_level is None and r.agents_logged_in == 0
    assert any("DIAL LEVEL" in w for w in r.warnings)


def test_parse_campaign_dial_level():
    page = ('<select size=1 name=auto_dial_level><option>1.0</option><option SELECTED>3.0</option>'
            '<option>3.5</option></select>')
    assert parse_campaign_dial_level(page) == 3.0
    assert parse_campaign_dial_level("<input type=text name=auto_dial_level value='2.5'>") == 2.5
    assert parse_campaign_dial_level("nothing") is None


def _client(handler, name="fronter"):
    return VicidialClient(name, "https://dialer.example/vicidial/admin.php", "u", "p",
                          transport=httpx.MockTransport(handler))


async def test_realtime_request_shape_and_auth():
    seen = {}

    def handler(req: httpx.Request):
        seen["url"] = str(req.url)
        seen["auth"] = req.headers.get("authorization")
        return httpx.Response(200, text=(FIX / "realtime_quiet.html").read_text())

    c = _client(handler)
    r, _ = await c.realtime(["1001"])
    await c.close()
    assert "/vicidial/AST_timeonVDADall.php" in seen["url"] and "groups%5B%5D=1001" in seen["url"]
    assert seen["auth"].startswith("Basic ")
    assert r.dial_level == 1.9


async def test_login_refused():
    c = _client(lambda req: httpx.Response(401))
    with pytest.raises(DialerError, match="login refused"):
        await c.realtime(["1001"])
    await c.close()


async def test_write_guards():
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(200, text="<select name=auto_dial_level><option selected>2.0</option></select>")

    c = _client(handler)
    with pytest.raises(DialerError, match="disabled"):
        await c.set_dial_level("1001", 2.0)
    with pytest.raises(DialerError, match="ladder"):
        await c.set_dial_level("1001", 4.0, allow_write=True)
    with pytest.raises(DialerError, match="ladder"):
        await c.set_dial_level("1001", 1.0, allow_write=True)
    assert calls == []
    assert await c.set_dial_level("1001", 2.0, allow_write=True) == 2.0
    assert calls[0].method == "POST" and b"custom_auto_dial_level=2" in calls[0].content
    await c.close()
    v = _client(handler, name="verifier")
    with pytest.raises(DialerError, match="only allowed on the Fronter"):
        await v.set_dial_level("001", 2.0, allow_write=True)
    await v.close()
