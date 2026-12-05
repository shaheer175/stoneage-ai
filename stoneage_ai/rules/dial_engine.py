"""Deterministic Fronter dial-level engine.

The engine only decides. An executor applies a decision, reads the level back
from the dialer and reports the outcome with ``on_result``. Until that report
arrives the engine holds, so there is never more than one change in flight.
"""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from typing import Optional

from .config import RulesConfig
from .models import Action, Decision, DialerSnapshot, Severity
from .severity import classify

EPS = 1e-9


def snap_down(level: float, ladder: tuple[float, ...]) -> float:
    below = [v for v in ladder if v <= level + EPS]
    return below[-1] if below else ladder[0]


def next_up(level: float, ladder: tuple[float, ...]) -> Optional[float]:
    above = [v for v in ladder if v > level + EPS]
    return above[0] if above else None


def next_down(level: float, ladder: tuple[float, ...]) -> Optional[float]:
    below = [v for v in ladder if v < level - EPS]
    return below[-1] if below else None


@dataclass
class QueueEvent:
    opened_at: float
    normal_streak: int = 0
    floor_alert_sent: bool = False


@dataclass
class DialEngine:
    cfg: RulesConfig = field(default_factory=RulesConfig)

    def __post_init__(self) -> None:
        self.cfg.validate()
        self.hist: dict[str, deque[DialerSnapshot]] = {
            "fronter": deque(maxlen=32),
            "verifier": deque(maxlen=32),
        }
        self.expected_level: Optional[float] = None
        self.pending: Optional[Decision] = None
        self.verify_failed = False
        self.stale_since: Optional[float] = None
        self.stale_alert_sent = False
        self.last_change_ts: float = -math.inf
        self.last_cut_ts: float = -math.inf
        self.last_heavy_cut_ts: float = -math.inf
        self.raise_times: deque[float] = deque()
        self.override_until: float = -math.inf
        self.elevated_streak = {"fronter": 0, "verifier": 0}
        self.events: dict[str, Optional[QueueEvent]] = {"fronter": None, "verifier": None}

    # ------------------------------------------------------------------ helpers
    def _push(self, snap: DialerSnapshot) -> None:
        h = self.hist[snap.dialer]
        if not h or h[-1].ts != snap.ts:
            h.append(snap)

    def _fresh(self, snap: Optional[DialerSnapshot], now: float) -> bool:
        return snap is not None and now - snap.ts <= self.cfg.stale_after_s

    def _track(self, dialer: str, sev: Severity, now: float) -> None:
        self.elevated_streak[dialer] = self.elevated_streak[dialer] + 1 if sev >= Severity.ELEVATED else 0
        ev = self.events[dialer]
        if sev == Severity.HEAVY:
            if ev is None:
                self.events[dialer] = QueueEvent(opened_at=now)
            else:
                ev.normal_streak = 0
        elif ev is not None:
            ev.normal_streak = ev.normal_streak + 1 if sev == Severity.NORMAL else 0
            if ev.normal_streak >= self.cfg.normal_readings_to_close_event:
                self.events[dialer] = None

    def _decision(self, now, action, level, to, reasons, fs=None, vs=None, alert=None, inputs=None) -> Decision:
        d = Decision(now, action, level, to, reasons, fs, vs, alert, inputs or {})
        if d.changes_level:
            self.pending = d
        return d

    # ----------------------------------------------------------------- evaluate
    def evaluate(
        self, fronter: Optional[DialerSnapshot], verifier: Optional[DialerSnapshot], now: float
    ) -> Decision:
        cfg, ladder = self.cfg, self.cfg.ladder

        # 1. Fronter data must be fresh and include the dial level.
        if not self._fresh(fronter, now) or fronter.dial_level is None:
            if self.stale_since is None:
                self.stale_since = now
            alert = None
            if not self.stale_alert_sent and now - self.stale_since >= cfg.freeze_alert_after_s:
                self.stale_alert_sent = True
                alert = "Fronter data unavailable for over 2 minutes; dial control frozen"
            return self._decision(now, Action.FREEZE, self.expected_level, None,
                                  ["Fronter data is stale or missing"], alert=alert)
        self.stale_since, self.stale_alert_sent = None, False

        level = fronter.dial_level
        self._push(fronter)
        v_ok = self._fresh(verifier, now)
        if v_ok:
            self._push(verifier)

        fs, f_reasons = classify(fronter, self.hist["fronter"], cfg.fronter_bands, cfg)
        vs, v_reasons = (classify(verifier, self.hist["verifier"], cfg.verifier_bands, cfg)
                         if v_ok else (None, []))
        self._track("fronter", fs, now)
        if vs is not None:
            self._track("verifier", vs, now)
        inputs = {
            "fronter": vars(fronter),
            "verifier": vars(verifier) if verifier else None,
            "verifier_fresh": v_ok,
        }

        def out(action, to, reasons, alert=None):
            return self._decision(now, action, level, to, reasons, fs, vs, alert, inputs)

        # 2. One change in flight at a time; a failed verification freezes control.
        if self.pending is not None:
            return out(Action.HOLD, None, ["Waiting for the previous change to be applied and verified"])
        if self.verify_failed:
            return out(Action.FREEZE, None, ["Last change failed verification; waiting for an operator reset"])

        # 3. Manual change detection.
        if self.expected_level is None:
            self.expected_level = level
        elif abs(level - self.expected_level) > EPS:
            prev = self.expected_level
            self.expected_level = level
            self.last_change_ts = now
            self.override_until = now + cfg.manual_override_hold_s
            return out(Action.HOLD, None,
                       [f"Dial level changed outside the AI ({prev} -> {level}); raises paused for "
                        f"{cfg.manual_override_hold_s / 60:.0f} minutes"],
                       alert=f"Manual dial level change detected: {prev} -> {level}")
        overridden = now < self.override_until

        # 4. Ceiling clamp (only outside a manual-override window).
        if level > cfg.ceiling + EPS and not overridden:
            return out(Action.CLAMP_CEILING, cfg.ceiling,
                       [f"Dial level {level} is above the {cfg.ceiling} ceiling"])

        heavy = [r for s, r in ((fs, f_reasons), (vs, v_reasons)) if s == Severity.HEAVY]
        elevated_cut_due = cfg.elevated_cut_enabled and any(
            self.elevated_streak[d] >= cfg.elevated_readings_to_cut for d in ("fronter", "verifier")
        )
        in_cooldown = now - self.last_cut_ts < cfg.cut_cooldown_s
        in_heavy_cooldown = now - self.last_heavy_cut_ts < cfg.cut_cooldown_s

        # 5. Heavy queue on either dialer: cut the Fronter by 2.0.
        #    Only a previous heavy cut blocks this; an earlier 0.5 cut does not.
        if heavy:
            reasons = [r for rs in heavy for r in rs]
            if in_heavy_cooldown:
                return out(Action.HOLD, None, reasons + ["Waiting for the last cut to take effect"])
            target = snap_down(max(cfg.floor, level - cfg.heavy_cut), ladder)
            if target >= level - EPS:
                ev = next((e for e in (self.events["fronter"], self.events["verifier"]) if e), None)
                if ev and not ev.floor_alert_sent:
                    ev.floor_alert_sent = True
                    return out(Action.ALERT, None, reasons + [f"Already at the {cfg.floor} floor"],
                               alert="Heavy queue persists at the minimum dial level; management attention needed")
                return out(Action.HOLD, None, reasons + [f"Already at the {cfg.floor} floor"])
            return out(Action.CUT_HEAVY, target, reasons)

        # 6. Sustained elevated queue: cut by one step.
        if elevated_cut_due:
            reasons = f_reasons + v_reasons
            if in_cooldown:
                return out(Action.HOLD, None, reasons + ["Waiting for the last cut to take effect"])
            target = next_down(level, ladder)
            if target is None:
                return out(Action.HOLD, None, reasons + [f"Already at the {cfg.floor} floor"])
            return out(Action.CUT_ELEVATED, target,
                       reasons + [f"Queue elevated for {cfg.elevated_readings_to_cut} readings"])
        if fs == Severity.ELEVATED or vs == Severity.ELEVATED:
            return out(Action.HOLD, None, f_reasons + v_reasons + ["Queue elevated; no raises"])

        # 7. Raise by 0.5 only when every condition holds.
        why_not = self._raise_blockers(fronter, verifier, v_ok, level, now, overridden)
        if why_not:
            return out(Action.HOLD, None, why_not)
        target = next_up(level, ladder)
        f_hist = list(self.hist["fronter"])[-cfg.raise_idle_readings:]
        avg_idle = sum(s.idle_ratio for s in f_hist) / len(f_hist)
        return out(Action.RAISE, target, [
            f"Fronter {fronter.agents_ready}/{fronter.unpaused} agents idle "
            f"(avg {avg_idle:.0%} over {len(f_hist)} readings)",
            f"Verifier has {verifier.agents_ready} agent(s) available and no queue",
            "No queue on either dialer",
        ])

    def _raise_blockers(self, f, v, v_ok, level, now, overridden) -> list[str]:
        cfg = self.cfg
        if overridden:
            return ["Manual override window active; no raises"]
        if next_up(level, cfg.ladder) is None:
            return [f"At the {cfg.ceiling} ceiling"]
        if not v_ok:
            return ["Verifier data stale or missing; no raises"]
        if f.calls_waiting or v.calls_waiting:
            return ["Calls waiting on a dialer; no raises"]
        since = now - self.last_change_ts
        if since < cfg.min_seconds_between_raises:
            return [f"Last change {since:.0f}s ago; waiting {cfg.min_seconds_between_raises:.0f}s before raising"]
        f_hist = list(self.hist["fronter"])[-cfg.raise_idle_readings:]
        if len(f_hist) < cfg.raise_idle_readings or any(
            s.idle_ratio < cfg.raise_min_idle_ratio for s in f_hist
        ):
            return [f"Fronter idle below {cfg.raise_min_idle_ratio:.0%} in the last {cfg.raise_idle_readings} readings"]
        need_v = max(cfg.raise_min_verifier_available,
                     math.ceil(cfg.raise_min_verifier_available_ratio * v.unpaused))
        if v.agents_ready < need_v:
            return [f"Verifier has {v.agents_ready} available, needs {need_v} before raising"]
        while self.raise_times and now - self.raise_times[0] > 3600:
            self.raise_times.popleft()
        if len(self.raise_times) >= cfg.max_changes_per_hour:
            return [f"{cfg.max_changes_per_hour} raises in the last hour; cap reached"]
        return []

    # ------------------------------------------------------------ apply results
    def on_result(self, decision: Decision, success: bool, observed_level: Optional[float], now: float) -> None:
        """Report the executor's outcome for a level-changing decision."""
        if self.pending is not decision:
            raise ValueError("on_result called for a decision that is not pending")
        self.pending = None
        verified = success and observed_level is not None and abs(observed_level - decision.to_level) < EPS
        if observed_level is not None:
            self.expected_level = observed_level
        if not verified:
            self.verify_failed = True
            return
        self.last_change_ts = now
        if decision.action in (Action.CUT_HEAVY, Action.CUT_ELEVATED, Action.CLAMP_CEILING):
            self.last_cut_ts = now
            if decision.action == Action.CUT_HEAVY:
                self.last_heavy_cut_ts = now
            for d in self.elevated_streak:
                self.elevated_streak[d] = 0
        elif decision.action == Action.RAISE:
            self.raise_times.append(now)

    def reset_freeze(self, observed_level: Optional[float] = None) -> None:
        """Operator action after a failed verification has been investigated."""
        self.verify_failed = False
        self.pending = None
        if observed_level is not None:
            self.expected_level = observed_level
