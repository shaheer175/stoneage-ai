"""Background monitor: reads both dialers and runs the rules engine.

Modes
-----
SHADOW  (default) decisions are logged, nothing is changed on any dialer.
LIVE    the engine's level changes are applied to the Fronter and verified.
        Only possible when the server is started with STONEAGE_ALLOW_LIVE=1.
PAUSED  no polling.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

from stoneage_ai.rules.dial_engine import DialEngine
from stoneage_ai.rules.models import Action, Decision, DialerSnapshot

from .dialer import DialerError, RealtimeReading, VicidialClient
from .store import Store

log = logging.getLogger("stoneage.monitor")

MODES = ("SHADOW", "LIVE", "PAUSED")

# Fronter campaign -> Verifier campaigns that take its transfers (from discovery notes).
DEFAULT_CAMPAIGN_MAP = {"1001": ["001"], "1002": ["002", "Medicare"]}


@dataclass
class CampaignState:
    campaign: str
    verifier_campaigns: list[str]
    engine: DialEngine = field(default_factory=DialEngine)
    fronter: Optional[RealtimeReading] = None
    verifier: Optional[RealtimeReading] = None
    fronter_ts: float = 0.0
    verifier_ts: float = 0.0
    last_decision: Optional[Decision] = None
    error: Optional[str] = None


def live_allowed() -> bool:
    return os.environ.get("STONEAGE_ALLOW_LIVE") == "1"


class Monitor:
    def __init__(self, store: Store, client_factory: Callable[[str], Optional[VicidialClient]],
                 campaign_map: dict[str, list[str]] | None = None, interval_s: float = 15.0,
                 notify: Callable[[str], "asyncio.Future | None"] | None = None):
        self.store = store
        self.client_factory = client_factory
        self.interval_s = interval_s
        self.mode = "SHADOW"
        self.notify = notify
        self.states = {c: CampaignState(c, v) for c, v in (campaign_map or DEFAULT_CAMPAIGN_MAP).items()}
        self._task: Optional[asyncio.Task] = None
        self.last_tick: float = 0.0
        self.last_error: Optional[str] = None

    # ----------------------------------------------------------------- control
    def set_mode(self, mode: str, actor: str) -> str:
        mode = mode.upper()
        if mode not in MODES:
            return f"Unknown mode {mode}. Use one of {MODES}."
        if mode == "LIVE" and not live_allowed():
            self.store.audit(actor, "mode_refused", {"requested": mode})
            return ("LIVE mode is locked on this server (STONEAGE_ALLOW_LIVE is not set). "
                    "Staying in " + self.mode + ".")
        prev, self.mode = self.mode, mode
        self.store.audit(actor, "mode", {"from": prev, "to": mode})
        return f"Mode changed {prev} -> {mode}."

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None

    async def _run(self) -> None:
        while True:
            if self.mode != "PAUSED":
                try:
                    await self.tick()
                except Exception as e:  # keep the loop alive whatever happens
                    self.last_error = f"{type(e).__name__}: {e}"
                    log.exception("monitor tick failed")
            await asyncio.sleep(self.interval_s)

    # -------------------------------------------------------------------- tick
    async def tick(self, now: float | None = None) -> None:
        fr = self.client_factory("fronter")
        vr = self.client_factory("verifier")
        if fr is None:
            self.last_error = "Fronter login is not set up yet (open /setup)"
            return
        self.last_error = None
        try:
            for st in self.states.values():
                await self._tick_campaign(st, fr, vr, now)
        finally:
            await fr.close()
            if vr:
                await vr.close()
        self.last_tick = time.time()

    async def _tick_campaign(self, st: CampaignState, fr: VicidialClient, vr: Optional[VicidialClient],
                             now: float | None) -> None:
        st.error = None
        f_snap = v_snap = None
        try:
            st.fronter, st.fronter_ts = await fr.realtime([st.campaign])
            f_snap = st.fronter.to_snapshot("fronter", st.fronter_ts)
            self.store.add_snapshot(f"fronter:{st.campaign}", st.fronter.as_dict())
        except DialerError as e:
            st.error = str(e)
        if vr is not None:
            try:
                st.verifier, st.verifier_ts = await vr.realtime(st.verifier_campaigns)
                v_snap = st.verifier.to_snapshot("verifier", st.verifier_ts)
                self.store.add_snapshot(f"verifier:{','.join(st.verifier_campaigns)}", st.verifier.as_dict())
            except DialerError as e:
                st.error = (st.error + "; " if st.error else "") + str(e)
        now = now if now is not None else time.time()
        d = st.engine.evaluate(f_snap, v_snap, now)
        await self._handle(st, d, fr, now)

    async def _handle(self, st: CampaignState, d: Decision, fr: VicidialClient, now: float) -> None:
        executed = False
        if d.changes_level:
            if self.mode == "LIVE" and live_allowed():
                try:
                    observed = await fr.set_dial_level(st.campaign, d.to_level, allow_write=True)
                    st.engine.on_result(d, True, observed, now)
                    executed = observed is not None and abs(observed - d.to_level) < 1e-6
                    self.store.audit("ai", "dial_level_change",
                                     {"campaign": st.campaign, "from": d.from_level, "to": d.to_level,
                                      "observed": observed, "verified": executed})
                    if not executed:
                        await self._notify(f"Campaign {st.campaign}: dial level change to {d.to_level} did not "
                                           f"verify (read back {observed}). Control frozen until reset.")
                except DialerError as e:
                    st.engine.on_result(d, False, None, now)
                    self.store.audit("ai", "dial_level_change_failed", {"campaign": st.campaign, "error": str(e)})
                    await self._notify(f"Campaign {st.campaign}: dial level change failed ({e}). Control frozen.")
            else:
                shadow_ack(st.engine, d, now)
        st.last_decision = d
        self.store.add_decision(st.campaign, d, self.mode, executed)
        if d.alert:
            await self._notify(f"Campaign {st.campaign}: {d.alert}")

    async def _notify(self, text: str) -> None:
        self.store.audit("ai", "alert", text)
        if self.notify:
            try:
                res = self.notify(text)
                if asyncio.iscoroutine(res):
                    await res
            except Exception:
                log.exception("notify failed")

    # ------------------------------------------------------------------ status
    def status(self) -> dict:
        out = {"mode": self.mode, "live_allowed": live_allowed(), "last_tick": self.last_tick,
               "error": self.last_error, "campaigns": {}}
        for c, st in self.states.items():
            d = st.last_decision
            out["campaigns"][c] = {
                "verifier_campaigns": st.verifier_campaigns,
                "fronter": st.fronter.as_dict() if st.fronter else None,
                "verifier": st.verifier.as_dict() if st.verifier else None,
                "last_decision": d.summary() if d else None,
                "last_action": d.action.value if d else None,
                "error": st.error,
            }
        return out


def shadow_ack(engine: DialEngine, d: Decision, now: float) -> None:
    """In SHADOW mode, pretend the change happened for pacing only.

    Cooldowns and raise caps advance as if the change was made, so the shadow log
    shows a realistic cadence, but the expected level stays at the real level so
    the engine never mistakes its own imaginary change for a manual override.
    """
    engine.pending = None
    if d.action in (Action.CUT_HEAVY, Action.CUT_ELEVATED, Action.CLAMP_CEILING):
        engine.last_cut_ts = now
        engine.last_change_ts = now
        if d.action == Action.CUT_HEAVY:
            engine.last_heavy_cut_ts = now
        for k in engine.elevated_streak:
            engine.elevated_streak[k] = 0
    elif d.action == Action.RAISE:
        engine.last_change_ts = now
        engine.raise_times.append(now)
