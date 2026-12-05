from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class Severity(int, Enum):
    NORMAL = 0
    ELEVATED = 1
    HEAVY = 2


@dataclass(frozen=True)
class DialerSnapshot:
    """One reading of a dialer. Counts follow VICIdial agent states.

    ``agents_ready`` are READY/waiting agents (available for a call).
    ``agents_in_call`` includes INCALL, DISPO and dead-call states (not available).
    """

    dialer: str  # "fronter" | "verifier"
    ts: float  # epoch seconds when read
    agents_logged_in: int
    agents_paused: int
    agents_in_call: int
    agents_ready: int
    calls_waiting: int
    oldest_wait_s: Optional[float] = None
    dial_level: Optional[float] = None  # Fronter only: level observed on the dialer

    @property
    def unpaused(self) -> int:
        return max(0, self.agents_logged_in - self.agents_paused)

    @property
    def idle_ratio(self) -> float:
        return self.agents_ready / self.unpaused if self.unpaused else 0.0

    @property
    def available_ratio(self) -> float:
        return self.idle_ratio


class Action(str, Enum):
    HOLD = "HOLD"
    FREEZE = "FREEZE"
    CUT_HEAVY = "CUT_HEAVY"
    CUT_ELEVATED = "CUT_ELEVATED"
    RAISE = "RAISE"
    CLAMP_CEILING = "CLAMP_CEILING"
    ALERT = "ALERT"


@dataclass
class Decision:
    ts: float
    action: Action
    from_level: Optional[float]
    to_level: Optional[float]
    reasons: list[str]
    fronter_severity: Optional[Severity] = None
    verifier_severity: Optional[Severity] = None
    alert: Optional[str] = None
    inputs: dict = field(default_factory=dict)

    @property
    def changes_level(self) -> bool:
        return self.to_level is not None and self.from_level is not None and self.to_level != self.from_level

    def summary(self) -> str:
        lvl = f"{self.from_level} -> {self.to_level}" if self.changes_level else f"at {self.from_level}"
        return f"{self.action.value} ({lvl}): " + "; ".join(self.reasons)
