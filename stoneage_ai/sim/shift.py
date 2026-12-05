"""A simple, seeded simulation of a Fronter + Verifier shift.

It is not a model of VICIdial internals. It produces readings with the shapes
the rules engine will see (agents busy, ready, paused, calls waiting, oldest
wait), so the rules can be tested end to end before touching a real dialer.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Callable, Optional

from stoneage_ai.rules.dial_engine import DialEngine
from stoneage_ai.rules.models import Action, Decision, DialerSnapshot


@dataclass
class ShiftParams:
    dt_s: float = 15.0
    fronter_agents: int = 30
    fronter_paused: int = 0
    verifier_agents: int = 16
    verifier_paused: int = 0
    contact_rate: float = 0.25  # answered-human share of dial attempts (file quality)
    fronter_talk_s: float = 120.0
    transfer_rate: float = 0.12  # share of Fronter calls transferred to the Verifier
    verifier_talk_s: float = 420.0
    abandon_after_s: float = 60.0
    start_level: float = 1.5


def _poisson(rng: random.Random, lam: float) -> int:
    if lam <= 0:
        return 0
    l, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rng.random()
        if p <= l:
            return k
        k += 1


@dataclass
class _Side:
    agents: int
    paused: int
    talk_s: float
    busy: int = 0
    queue: list[float] = field(default_factory=list)  # wait ages in seconds
    abandoned: int = 0
    handled: int = 0

    @property
    def unpaused(self) -> int:
        return self.agents - self.paused

    @property
    def ready(self) -> int:
        return max(0, self.unpaused - self.busy)

    def tick(self, rng: random.Random, dt: float, arrivals: int, abandon_after: float) -> int:
        """Advance one tick. Returns calls completed this tick."""
        p_done = 1 - math.exp(-dt / self.talk_s)
        done = sum(1 for _ in range(self.busy) if rng.random() < p_done)
        self.busy -= done
        self.queue = [a + dt for a in self.queue]
        kept = [a for a in self.queue if a < abandon_after]
        self.abandoned += len(self.queue) - len(kept)
        self.queue = kept + [0.0] * arrivals
        take = min(self.ready, len(self.queue))
        self.queue.sort(reverse=True)  # oldest first
        self.queue = self.queue[take:]
        self.busy += take
        self.handled += take
        return done

    def snapshot(self, name: str, ts: float, level: Optional[float]) -> DialerSnapshot:
        return DialerSnapshot(
            dialer=name, ts=ts, agents_logged_in=self.agents, agents_paused=self.paused,
            agents_in_call=self.busy, agents_ready=self.ready, calls_waiting=len(self.queue),
            oldest_wait_s=max(self.queue) if self.queue else None,
            dial_level=level,
        )


@dataclass
class TickRecord:
    ts: float
    fronter: DialerSnapshot
    verifier: DialerSnapshot
    decision: Decision
    transfers: int


class Shift:
    def __init__(self, params: ShiftParams, seed: int = 1):
        self.p = params
        self.rng = random.Random(seed)
        self.ts = 0.0
        self.level = params.start_level
        self.f = _Side(params.fronter_agents, params.fronter_paused, params.fronter_talk_s)
        self.v = _Side(params.verifier_agents, params.verifier_paused, params.verifier_talk_s)
        self.transfers_total = 0
        self.inflight = 0  # calls dialed last tick that answer this tick (ring time)

    def step(self) -> int:
        p, dt = self.p, self.p.dt_s
        answered, self.inflight = self.inflight, 0
        f_done = self.f.tick(self.rng, dt, answered, p.abandon_after_s)
        # Lines dialed now for the agents who are ready now; they answer next tick,
        # by which time some of those agents may be busy: that is how queues form.
        lam = self.f.ready * self.level * p.contact_rate * (dt / 30.0)
        self.inflight = _poisson(self.rng, lam)
        xfers = sum(1 for _ in range(f_done) if self.rng.random() < p.transfer_rate)
        self.v.tick(self.rng, dt, xfers, p.abandon_after_s * 3)
        self.transfers_total += xfers
        self.ts += dt
        return xfers

    def snapshots(self) -> tuple[DialerSnapshot, DialerSnapshot]:
        return self.f.snapshot("fronter", self.ts, self.level), self.v.snapshot("verifier", self.ts, None)


def run_shift(
    params: ShiftParams,
    seconds: float,
    seed: int = 1,
    engine: Optional[DialEngine] = None,
    on_tick: Optional[Callable[[Shift, int], None]] = None,
    apply_fails_at: Optional[set[int]] = None,
) -> tuple[list[TickRecord], DialEngine, Shift]:
    """Run the engine against a simulated shift; the simulated executor applies
    each change and reports the read-back level."""
    shift = Shift(params, seed)
    engine = engine or DialEngine()
    records: list[TickRecord] = []
    for i in range(int(seconds / params.dt_s)):
        if on_tick:
            on_tick(shift, i)
        xfers = shift.step()
        f, v = shift.snapshots()
        d = engine.evaluate(f, v, shift.ts)
        if d.changes_level:
            failed = apply_fails_at is not None and i in apply_fails_at
            if not failed:
                shift.level = d.to_level
            engine.on_result(d, success=not failed, observed_level=shift.level, now=shift.ts)
        records.append(TickRecord(shift.ts, f, v, d, xfers))
    return records, engine, shift


def feed(records: list[TickRecord], start_hhmm: str = "09:00", only_changes: bool = True) -> list[str]:
    h, m = map(int, start_hhmm.split(":"))
    out = []
    for r in records:
        d = r.decision
        if only_changes and not d.changes_level and d.action not in (Action.ALERT, Action.FREEZE) and not d.alert:
            continue
        t = h * 3600 + m * 60 + int(r.ts)
        stamp = f"{t // 3600 % 24:02d}:{t // 60 % 60:02d}:{t % 60:02d}"
        fr, ve = r.fronter, r.verifier
        state = (f"F {fr.agents_in_call}/{fr.unpaused} busy, {fr.calls_waiting} waiting | "
                 f"V {ve.agents_in_call}/{ve.unpaused} busy, {ve.calls_waiting} waiting")
        line = f"{stamp}  {d.summary()}  [{state}]"
        if d.alert:
            line += f"  ALERT: {d.alert}"
        out.append(line)
    return out
