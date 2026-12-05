"""Stoneage AI web server.

Run:  uvicorn stoneage_ai.app.main:app --host 0.0.0.0 --port 8000
Env:  STONEAGE_SECRET_KEY   Fernet key that encrypts stored passwords (required)
      STONEAGE_ADMIN_TOKEN  password for the web UI (required)
      STONEAGE_DATA_DIR     where the database and encrypted secrets live (default ./data)
      STONEAGE_ALLOW_LIVE   set to 1 only when dial-level changes may be applied (default off)
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import BackgroundTasks, Depends, FastAPI, Form, HTTPException, Request, Response
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse

from .agent import Agent
from .approvals import Approvals, parse_approval
from .dialer import DialerError, VicidialClient
from .monitor import Monitor, live_allowed
from .secrets_store import SecretStore
from .store import Store
from . import whatsapp as wa

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("stoneage")

DATA_DIR = Path(os.environ.get("STONEAGE_DATA_DIR", "data"))
STATIC = Path(__file__).parent / "static"
COOKIE = "stoneage_session"

DEFAULT_URLS = {
    "fronter_url": "https://stoneage.aimconnext.com/vicidial/admin.php",
    "verifier_url": "https://stoneagenew.i5.tel/vicidial/admin.php",
}


class Ctx:
    secrets: SecretStore
    store: Store
    monitor: Monitor
    approvals: Approvals
    agent: Agent
    seen_wa_ids: set[str]


ctx = Ctx()


def admin_token() -> str:
    tok = os.environ.get("STONEAGE_ADMIN_TOKEN", "")
    if len(tok) < 8:
        raise RuntimeError("Set STONEAGE_ADMIN_TOKEN (at least 8 characters) to protect the web UI")
    return tok


def _session_value() -> str:
    return hmac.new(admin_token().encode(), b"stoneage-ui", hashlib.sha256).hexdigest()


def require_login(request: Request) -> None:
    if not hmac.compare_digest(request.cookies.get(COOKIE, ""), _session_value()):
        raise HTTPException(status_code=401, detail="login required")


def make_client(name: str) -> Optional[VicidialClient]:
    s = ctx.secrets
    url = s.get(f"{name}_url") or DEFAULT_URLS[f"{name}_url"]
    user, pw = s.get(f"{name}_user"), s.get(f"{name}_pass")
    if not (user and pw):
        return None
    return VicidialClient(name, url, user, pw)


async def notify_all(text: str) -> None:
    s = ctx.secrets
    token, phone_id = s.get("wa_token"), s.get("wa_phone_id")
    if not (token and phone_id):
        return
    for n in wa.allowed_numbers(s.get("wa_allowed_numbers")):
        await wa.send_text(token, phone_id, n, "Stoneage AI: " + text)


async def exec_dial_level(payload: dict) -> str:
    campaign, level = payload["campaign"], float(payload["level"])
    if ctx.monitor.mode != "LIVE" or not live_allowed():
        return f"Not applied: system is in {ctx.monitor.mode} mode (LIVE is required for changes)."
    st = ctx.monitor.states.get(campaign)
    client = make_client("fronter")
    if st is None or client is None:
        return "Not applied: campaign unknown or Fronter login not set up."
    try:
        observed = await client.set_dial_level(campaign, level, allow_write=True)
    finally:
        await client.close()
    st.engine.reset_freeze(observed)
    st.engine.last_change_ts = time.time()
    ok = observed is not None and abs(observed - level) < 1e-6
    ctx.store.audit("human-approved", "dial_level_change",
                    {"campaign": campaign, "to": level, "observed": observed, "verified": ok})
    return (f"Done: campaign {campaign} dial level is now {observed}." if ok
            else f"Change sent but read-back shows {observed}; please check the dialer.")


@asynccontextmanager
async def lifespan(app: FastAPI):
    admin_token()
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    ctx.secrets = SecretStore(DATA_DIR / "secrets.enc")
    ctx.store = Store(DATA_DIR / "stoneage.db")
    ctx.approvals = Approvals(ctx.store)
    ctx.approvals.register("dial_level", exec_dial_level)
    ctx.monitor = Monitor(ctx.store, make_client, notify=notify_all,
                          interval_s=float(os.environ.get("STONEAGE_POLL_S", "15")))
    ctx.agent = Agent(ctx.store, ctx.monitor, ctx.approvals, lambda: ctx.secrets.get("anthropic_api_key"))
    ctx.seen_wa_ids = set()
    ctx.store.audit("system", "startup", {"mode": ctx.monitor.mode, "live_allowed": live_allowed()})
    if os.environ.get("STONEAGE_MONITOR", "1") == "1":
        ctx.monitor.start()
    yield
    await ctx.monitor.stop()


app = FastAPI(title="Stoneage AI", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


# ----------------------------------------------------------------- login / pages
@app.get("/login", response_class=HTMLResponse)
async def login_page():
    return FileResponse(STATIC / "login.html")


@app.post("/login")
async def login(password: str = Form(...)):
    if not hmac.compare_digest(password, admin_token()):
        return RedirectResponse("/login?bad=1", status_code=303)
    resp = RedirectResponse("/", status_code=303)
    resp.set_cookie(COOKIE, _session_value(), httponly=True, samesite="strict",
                    secure=os.environ.get("STONEAGE_INSECURE_COOKIE") != "1", max_age=30 * 86400)
    return resp


@app.post("/logout")
async def logout():
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie(COOKIE)
    return resp


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    try:
        require_login(request)
    except HTTPException:
        return RedirectResponse("/login", status_code=303)
    return FileResponse(STATIC / "index.html")


@app.get("/setup", response_class=HTMLResponse)
async def setup_page(request: Request):
    try:
        require_login(request)
    except HTTPException:
        return RedirectResponse("/login", status_code=303)
    return FileResponse(STATIC / "setup.html")


# ------------------------------------------------------------------------- API
@app.get("/api/setup", dependencies=[Depends(require_login)])
async def get_setup():
    st = ctx.secrets.status()
    for k, v in DEFAULT_URLS.items():
        st[k] = st[k] or v
    return st


@app.post("/api/setup", dependencies=[Depends(require_login)])
async def save_setup(request: Request):
    body = await request.json()
    ctx.secrets.update({k: v for k, v in body.items() if isinstance(v, str)})
    ctx.store.audit("web", "setup_saved", {"fields": sorted(k for k, v in body.items() if v)})
    return {"ok": True, "status": ctx.secrets.status()}


@app.post("/api/test-login/{name}", dependencies=[Depends(require_login)])
async def test_login(name: str):
    if name not in ("fronter", "verifier"):
        raise HTTPException(404)
    client = make_client(name)
    if client is None:
        return {"ok": False, "message": "Username/password not saved yet"}
    try:
        camp = "1001" if name == "fronter" else "001"
        reading, _ = await client.realtime([camp])
        return {"ok": True, "message": f"Login OK. Campaign {camp}: {reading.agents_logged_in} agents logged in, "
                                       f"dial level {reading.dial_level}", "warnings": reading.warnings}
    except DialerError as e:
        return {"ok": False, "message": str(e)}
    finally:
        await client.close()


@app.get("/api/status", dependencies=[Depends(require_login)])
async def status():
    return {
        "monitor": ctx.monitor.status(),
        "decisions": ctx.store.recent_decisions(25, interesting_only=True),
        "pending": [{"code": p.code, "summary": p.summary, "by": p.requested_by} for p in ctx.approvals.list()],
        "setup": {k: bool(v) for k, v in ctx.secrets.status().items()},
    }


@app.post("/api/mode", dependencies=[Depends(require_login)])
async def set_mode(request: Request):
    body = await request.json()
    return {"message": ctx.monitor.set_mode(str(body.get("mode", "")), "web")}


@app.get("/api/chat", dependencies=[Depends(require_login)])
async def chat_history():
    return ctx.store.chat_history("web", "owner", limit=50)


async def handle_text(channel: str, peer: str, text: str) -> str:
    """Approvals are handled here in code, before the AI sees the message."""
    ap = parse_approval(text)
    if ap:
        kind, code = ap
        ctx.store.add_chat(channel, peer, "user", text)
        reply = await ctx.approvals.approve(code, f"{channel}:{peer}") if kind == "approve" \
            else ctx.approvals.reject(code, f"{channel}:{peer}")
        ctx.store.add_chat(channel, peer, "assistant", reply)
        return reply
    return await ctx.agent.chat(channel, peer, text)


@app.post("/api/chat", dependencies=[Depends(require_login)])
async def chat(request: Request):
    body = await request.json()
    text = str(body.get("text", "")).strip()[:4000]
    if not text:
        raise HTTPException(400, "empty message")
    return {"reply": await handle_text("web", "owner", text)}


# ------------------------------------------------------------------- WhatsApp
@app.get("/whatsapp/webhook")
async def wa_verify(request: Request):
    q = request.query_params
    token = ctx.secrets.get("wa_verify_token")
    if q.get("hub.mode") == "subscribe" and token and hmac.compare_digest(q.get("hub.verify_token", ""), token):
        return PlainTextResponse(q.get("hub.challenge", ""))
    raise HTTPException(403)


async def _wa_process(msgs: list[dict]) -> None:
    s = ctx.secrets
    allowed = wa.allowed_numbers(s.get("wa_allowed_numbers"))
    for m in msgs:
        if m["id"] in ctx.seen_wa_ids:
            continue
        ctx.seen_wa_ids.add(m["id"])
        if m["from"] not in allowed:
            ctx.store.audit("whatsapp", "ignored_unknown_number", {"from_suffix": m["from"][-4:]})
            continue
        reply = await handle_text("whatsapp", m["from"], m["text"][:4000])
        await wa.send_text(s.get("wa_token") or "", s.get("wa_phone_id") or "", m["from"], reply)


@app.post("/whatsapp/webhook")
async def wa_receive(request: Request, background: BackgroundTasks):
    body = await request.body()
    if not wa.valid_signature(ctx.secrets.get("wa_app_secret"), body, request.headers.get("x-hub-signature-256")):
        raise HTTPException(403)
    msgs = wa.extract_text_messages(json.loads(body or b"{}"))
    if msgs:
        background.add_task(_wa_process, msgs)
    return {"ok": True}


@app.get("/healthz")
async def healthz():
    return {"ok": True}
