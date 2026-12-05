"""Read-only VICIdial web client (HTTP Basic auth, admin pages only).

Reads the real-time report and the campaign detail page. The one write method,
``set_dial_level``, is refused unless the caller passes ``allow_write=True``;
the monitor only does that in LIVE mode, which the server must explicitly allow.
Nothing here uploads, deletes or edits leads, lists or campaigns.
"""
from __future__ import annotations

import html as htmllib
import re
import time
from dataclasses import asdict, dataclass, field
from typing import Optional
from urllib.parse import urljoin

import httpx

from stoneage_ai.rules.config import DIAL_LADDER, HARD_CEILING, HARD_FLOOR
from stoneage_ai.rules.models import DialerSnapshot

_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"[ \t\r\f\v]+")


def html_to_text(raw: str) -> str:
    text = re.sub(r"(?i)<br\s*/?>|</tr>|</p>|</div>", "\n", raw)
    text = _TAG.sub(" ", text)
    text = htmllib.unescape(text).replace("\xa0", " ")
    return "\n".join(_WS.sub(" ", ln).strip() for ln in text.splitlines() if ln.strip())


def _int(pattern: str, text: str) -> Optional[int]:
    m = re.search(pattern, text, re.I)
    return int(m.group(1)) if m else None


def _float(pattern: str, text: str) -> Optional[float]:
    m = re.search(pattern, text, re.I)
    return float(m.group(1)) if m else None


@dataclass
class RealtimeReading:
    """Everything parsed from one AST_timeonVDADall.php response."""

    dial_level: Optional[float] = None
    dialable_leads: Optional[int] = None
    hopper: Optional[int] = None
    dropped_pct: Optional[float] = None
    dial_method: Optional[str] = None
    active_calls: Optional[int] = None
    calls_ringing: Optional[int] = None
    calls_waiting: int = 0
    oldest_wait_s: Optional[float] = None
    agents_logged_in: int = 0
    agents_in_calls: int = 0
    agents_waiting: int = 0
    agents_paused: int = 0
    agents_dead: int = 0
    agents_dispo: int = 0
    warnings: list[str] = field(default_factory=list)

    def to_snapshot(self, dialer: str, ts: float) -> DialerSnapshot:
        return DialerSnapshot(
            dialer=dialer,
            ts=ts,
            agents_logged_in=self.agents_logged_in,
            agents_paused=self.agents_paused,
            agents_in_call=self.agents_in_calls + self.agents_dead + self.agents_dispo,
            agents_ready=self.agents_waiting,
            calls_waiting=self.calls_waiting,
            oldest_wait_s=self.oldest_wait_s,
            dial_level=self.dial_level,
        )

    def as_dict(self) -> dict:
        return asdict(self)


def _mmss(s: str) -> float:
    parts = [int(p) for p in s.split(":")]
    total = 0
    for p in parts:
        total = total * 60 + p
    return float(total)


def parse_realtime(raw: str) -> RealtimeReading:
    """Parse the real-time report. Tolerant: unknown wording leaves a warning, not a crash."""
    t = html_to_text(raw)
    r = RealtimeReading()
    r.dial_level = _float(r"DIAL LEVEL:\s*([\d.]+)", t)
    r.dialable_leads = _int(r"DIALABLE LEADS:\s*(\d+)", t)
    r.hopper = _int(r"LEADS IN HOPPER:\s*(\d+)", t)
    r.dropped_pct = _float(r"DROPPED PERCENT:\s*([\d.]+)", t)
    m = re.search(r"DIAL METHOD:\s*([A-Z_\-]+)", t)
    r.dial_method = m.group(1) if m else None

    r.active_calls = _int(r"(\d+)\s+current active calls?", t)
    r.calls_ringing = _int(r"(\d+)\s+calls? ringing", t)
    waiting = _int(r"(\d+)\s+calls? waiting", t)
    if waiting is not None:
        r.calls_waiting = waiting
    elif not re.search(r"NO LIVE CALLS WAITING", t, re.I):
        r.warnings.append("calls-waiting line not recognised; assumed 0")

    agents = _int(r"(\d+)\s+agents? logged in", t)
    if agents is None:
        r.warnings.append("agents-logged-in line not recognised")
    r.agents_logged_in = agents or 0
    r.agents_in_calls = _int(r"(\d+)\s+agents? in calls?", t) or 0
    r.agents_waiting = _int(r"(\d+)\s+agents? waiting", t) or 0
    r.agents_paused = _int(r"(\d+)\s+paused agents?", t) or 0
    r.agents_dead = _int(r"(\d+)\s+agents? in dead calls?", t) or 0
    r.agents_dispo = _int(r"(\d+)\s+agents? in dispo", t) or 0

    # Oldest waiting call: rows in the calls table marked LIVE carry a M:SS dial time.
    waits = [_mmss(m.group(1)) for m in re.finditer(r"\bLIVE\b[^\n]*?\b(\d{1,2}:\d{2}(?::\d{2})?)\b", t)]
    r.oldest_wait_s = max(waits) if waits else None
    if r.dial_level is None:
        r.warnings.append("DIAL LEVEL not found")
    return r


_SELECT = re.compile(r"<select[^>]*name=['\"]?auto_dial_level['\"]?[^>]*>(.*?)</select>", re.I | re.S)
_OPT_SEL = re.compile(r"<option[^>]*\bselected\b[^>]*>\s*([\d.]+)", re.I)
_INPUT = re.compile(r"<input[^>]*name=['\"]?auto_dial_level['\"]?[^>]*value=['\"]?([\d.]+)", re.I)


def parse_campaign_dial_level(raw: str) -> Optional[float]:
    """Read auto_dial_level from the campaign detail page (ADD=31)."""
    m = _SELECT.search(raw)
    if m:
        o = _OPT_SEL.search(m.group(1))
        if o:
            return float(o.group(1))
    m = _INPUT.search(raw)
    return float(m.group(1)) if m else None


class DialerError(RuntimeError):
    pass


class VicidialClient:
    def __init__(self, name: str, admin_url: str, user: str, password: str, timeout: float = 20.0,
                 transport: httpx.AsyncBaseTransport | None = None):
        self.name = name
        self.admin_url = admin_url
        self.base = admin_url.rsplit("/", 1)[0] + "/"
        self._http = httpx.AsyncClient(auth=(user, password), timeout=timeout, transport=transport,
                                       follow_redirects=True, headers={"User-Agent": "StoneageAI/0.1"})

    async def close(self) -> None:
        await self._http.aclose()

    async def _get(self, url: str, params) -> str:
        try:
            resp = await self._http.get(url, params=params)
        except httpx.HTTPError as e:
            raise DialerError(f"{self.name}: network error {type(e).__name__}") from e
        if resp.status_code == 401:
            raise DialerError(f"{self.name}: login refused (check username/password on the setup page)")
        if resp.status_code != 200:
            raise DialerError(f"{self.name}: HTTP {resp.status_code}")
        return resp.text

    async def realtime(self, campaigns: list[str]) -> tuple[RealtimeReading, float]:
        params = [("RTajax", "1"), ("with_inbound", "Y"), ("CALLSdisplay", "1"), ("monitor_active", ""),
                  ("DB", "0"), ("adastats", ""), ("SIPmonitorLINK", ""), ("IAXmonitorLINK", "")]
        params += [("groups[]", c) for c in campaigns]
        raw = await self._get(urljoin(self.base, "AST_timeonVDADall.php"), params)
        return parse_realtime(raw), time.time()

    async def campaign_dial_level(self, campaign: str) -> Optional[float]:
        raw = await self._get(self.admin_url, {"ADD": "31", "campaign_id": campaign})
        return parse_campaign_dial_level(raw)

    async def set_dial_level(self, campaign: str, level: float, *, allow_write: bool = False) -> Optional[float]:
        """Change one campaign's dial level, then read it back. Returns the observed level."""
        if not allow_write:
            raise DialerError("Writes are disabled (SHADOW mode)")
        if self.name != "fronter":
            raise DialerError("Dial level changes are only allowed on the Fronter")
        if level not in DIAL_LADDER or not HARD_FLOOR <= level <= HARD_CEILING:
            raise DialerError(f"Level {level} is not on the allowed ladder {DIAL_LADDER}")
        try:
            resp = await self._http.post(self.admin_url, params={"ADD": "10"},
                                         data={"custom_campaign_id": campaign,
                                               "custom_auto_dial_level": f"{level:g}"})
        except httpx.HTTPError as e:
            raise DialerError(f"{self.name}: network error {type(e).__name__}") from e
        if resp.status_code != 200:
            raise DialerError(f"{self.name}: HTTP {resp.status_code} on dial level change")
        return await self.campaign_dial_level(campaign)
