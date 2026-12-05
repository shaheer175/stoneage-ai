"""File performance diagnosis: tells a bad file apart from a capacity problem."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional, Sequence

from .config import HARD_CEILING, FileRulesConfig
from .models import DialerSnapshot, Severity


class Diagnosis(str, Enum):
    TOO_EARLY = "TOO_EARLY"
    HEALTHY = "HEALTHY"
    VERIFIER_CAPACITY = "VERIFIER_CAPACITY"
    OVER_DIALING = "OVER_DIALING"
    UNDER_DIALING = "UNDER_DIALING"
    POOR_FILE = "POOR_FILE"
    LOW_QUALITY_FILE = "LOW_QUALITY_FILE"
    FILE_EXHAUSTED = "FILE_EXHAUSTED"


SWITCH_DIAGNOSES = {Diagnosis.POOR_FILE, Diagnosis.LOW_QUALITY_FILE, Diagnosis.FILE_EXHAUSTED}


@dataclass(frozen=True)
class WindowStats:
    """Aggregated readings for one observation window of the active list."""

    start_ts: float
    end_ts: float
    fronter: Sequence[DialerSnapshot]
    verifier: Sequence[DialerSnapshot]
    fronter_severity_max: Severity
    verifier_severity_max: Optional[Severity]
    transfers: int  # transfers received by the Verifier in-group in the window
    new_leads_remaining: Optional[int] = None
    seconds_since_list_last_dialed: Optional[float] = None

    @property
    def duration_s(self) -> float:
        return self.end_ts - self.start_ts

    @property
    def fronter_idle_avg(self) -> float:
        return sum(s.idle_ratio for s in self.fronter) / len(self.fronter) if self.fronter else 0.0

    @property
    def verifier_available_avg(self) -> Optional[float]:
        if not self.verifier:
            return None
        return sum(s.available_ratio for s in self.verifier) / len(self.verifier)

    @property
    def level_always_at_ceiling(self) -> bool:
        return bool(self.fronter) and all(
            s.dial_level is not None and s.dial_level >= HARD_CEILING - 1e-9 for s in self.fronter
        )

    @property
    def busy_agent_hours(self) -> float:
        if len(self.fronter) < 2:
            return 0.0
        dt = self.duration_s / (len(self.fronter) - 1)
        return sum(s.agents_in_call for s in self.fronter[:-1]) * dt / 3600


@dataclass
class FileVerdict:
    diagnosis: Diagnosis
    switch: bool
    needs_review: bool
    reasons: list[str] = field(default_factory=list)


def diagnose(stats: WindowStats, cfg: FileRulesConfig = FileRulesConfig()) -> FileVerdict:
    def v(d: Diagnosis, *reasons: str) -> FileVerdict:
        switch = d in SWITCH_DIAGNOSES
        return FileVerdict(d, switch, switch and d.value in cfg.switch_reasons_requiring_review, list(reasons))

    # Exhaustion is decisive whatever the window length.
    if stats.new_leads_remaining is not None and stats.new_leads_remaining <= cfg.exhausted_new_leads:
        return v(Diagnosis.FILE_EXHAUSTED, f"Only {stats.new_leads_remaining} NEW leads left in the list")
    if (stats.seconds_since_list_last_dialed is not None
            and stats.seconds_since_list_last_dialed >= cfg.exhausted_no_dial_s):
        return v(Diagnosis.FILE_EXHAUSTED,
                 f"List not dialed for {stats.seconds_since_list_last_dialed:.0f}s")

    if stats.duration_s < cfg.min_observe_s:
        return v(Diagnosis.TOO_EARLY, f"Only {stats.duration_s / 60:.1f} minutes observed")

    # Capacity problems first: never blame the file for a Verifier bottleneck.
    va = stats.verifier_available_avg
    if (stats.verifier_severity_max is not None and stats.verifier_severity_max >= Severity.ELEVATED) or (
        va is not None and va < cfg.verifier_low_available_ratio
    ):
        return v(Diagnosis.VERIFIER_CAPACITY,
                 "Verifier queue building or under "
                 f"{cfg.verifier_low_available_ratio:.0%} of verifiers available; keep the file")
    if stats.fronter_severity_max >= Severity.ELEVATED:
        return v(Diagnosis.OVER_DIALING, "Fronter queue building; cut dial level, keep the file")

    idle = stats.fronter_idle_avg
    if idle >= cfg.poor_file_idle_ratio:
        if stats.level_always_at_ceiling and stats.duration_s >= cfg.observe_window_s:
            return v(Diagnosis.POOR_FILE,
                     f"Fronter {idle:.0%} idle at dial level {HARD_CEILING} for the full window "
                     "with Verifier capacity available")
        return v(Diagnosis.UNDER_DIALING, f"Fronter {idle:.0%} idle below the ceiling; raise dial level")

    bah = stats.busy_agent_hours
    if bah > 0 and stats.duration_s >= cfg.observe_window_s:
        rate = stats.transfers / bah
        if rate < cfg.min_transfers_per_busy_agent_hour:
            return v(Diagnosis.LOW_QUALITY_FILE,
                     f"Agents busy but only {rate:.2f} transfers per busy agent-hour "
                     f"(minimum {cfg.min_transfers_per_busy_agent_hour})")
    return v(Diagnosis.HEALTHY, "Agents busy, transfers flowing, no queue")


@dataclass
class SwitchGuard:
    """Stops file churn: spacing between switches and a cap on consecutive failures."""

    cfg: FileRulesConfig = field(default_factory=FileRulesConfig)
    last_switch_ts: float = -math.inf
    consecutive_failed: int = 0

    def may_switch(self, now: float) -> tuple[bool, str]:
        if self.consecutive_failed >= self.cfg.max_consecutive_failed_files:
            return False, (f"{self.consecutive_failed} files in a row underperformed; "
                           "switching stopped, management alerted")
        wait = self.cfg.min_seconds_between_switches - (now - self.last_switch_ts)
        if wait > 0:
            return False, f"Last switch too recent; {wait / 60:.0f} more minutes before another"
        return True, "ok"

    def record_switch(self, now: float, previous_file_failed: bool) -> None:
        self.last_switch_ts = now
        self.consecutive_failed = self.consecutive_failed + 1 if previous_file_failed else 0

    def record_healthy(self) -> None:
        self.consecutive_failed = 0
