"""Dynamic queue severity for one dialer."""
from __future__ import annotations

from typing import Sequence

from .config import QueueBand, RulesConfig
from .models import DialerSnapshot, Severity


def band_for(unpaused: int, bands: Sequence[QueueBand]) -> QueueBand:
    chosen = bands[0]
    for b in bands:
        if unpaused >= b.min_agents:
            chosen = b
    return chosen


def rising(history: Sequence[DialerSnapshot], readings: int) -> bool:
    """True when calls waiting rose in each of the last ``readings`` readings."""
    if len(history) < readings + 1:
        return False
    tail = [s.calls_waiting for s in list(history)[-(readings + 1):]]
    return all(b > a for a, b in zip(tail, tail[1:]))


def classify(
    snap: DialerSnapshot,
    history: Sequence[DialerSnapshot],
    bands: Sequence[QueueBand],
    cfg: RulesConfig,
) -> tuple[Severity, list[str]]:
    """Return severity plus human-readable reasons. ``history`` ends with ``snap``."""
    band = band_for(snap.unpaused, bands)
    w = snap.calls_waiting
    avail = snap.agents_ready
    name = snap.dialer.capitalize()
    reasons: list[str] = []

    if avail == 0 and w >= band.heavy_waiting:
        reasons.append(
            f"{name}: all {snap.unpaused} unpaused agents busy and {w} calls waiting (heavy at {band.heavy_waiting})"
        )
    if w >= 2 * band.heavy_waiting:
        reasons.append(f"{name}: {w} calls waiting, at least twice the heavy threshold")
    if reasons:
        return Severity.HEAVY, reasons

    if (
        snap.oldest_wait_s is not None
        and snap.oldest_wait_s >= band.long_wait_s
        and w >= band.elevated_waiting
    ):
        reasons.append(f"{name}: oldest call waiting {snap.oldest_wait_s:.0f}s with {w} waiting")
    if w >= band.elevated_waiting and avail <= 1:
        reasons.append(f"{name}: {w} calls waiting with {avail} agent(s) available")
    if w >= cfg.rising_trend_min_waiting and rising(history, cfg.rising_trend_readings):
        reasons.append(f"{name}: calls waiting rising for {cfg.rising_trend_readings} readings (now {w})")
    if reasons:
        return Severity.ELEVATED, reasons

    return Severity.NORMAL, []
