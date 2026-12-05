"""Settings for the deterministic dial-level and file rules.

Hard limits (the dial ladder, floor and ceiling) live in code as constants.
Settings may narrow them but never widen them: see ``RulesConfig.validate``.
"""
from __future__ import annotations

from dataclasses import dataclass, field

# Hard limits from the Stoneage brief. Not configurable upward.
DIAL_LADDER: tuple[float, ...] = (1.5, 2.0, 2.5, 3.0, 3.5)
HARD_FLOOR = DIAL_LADDER[0]
HARD_CEILING = DIAL_LADDER[-1]


@dataclass(frozen=True)
class QueueBand:
    """Queue thresholds that apply when a dialer has at least ``min_agents`` unpaused agents."""

    min_agents: int
    elevated_waiting: int
    heavy_waiting: int
    long_wait_s: float


DEFAULT_BANDS: tuple[QueueBand, ...] = (
    QueueBand(min_agents=0, elevated_waiting=2, heavy_waiting=4, long_wait_s=45),
    QueueBand(min_agents=15, elevated_waiting=3, heavy_waiting=5, long_wait_s=45),
    QueueBand(min_agents=25, elevated_waiting=3, heavy_waiting=5, long_wait_s=45),
)


@dataclass(frozen=True)
class RulesConfig:
    floor: float = HARD_FLOOR
    ceiling: float = HARD_CEILING
    step_up: float = 0.5
    heavy_cut: float = 2.0
    elevated_cut: float = 0.5
    elevated_cut_enabled: bool = True

    fronter_bands: tuple[QueueBand, ...] = DEFAULT_BANDS
    verifier_bands: tuple[QueueBand, ...] = DEFAULT_BANDS

    stale_after_s: float = 60.0
    freeze_alert_after_s: float = 120.0
    elevated_readings_to_cut: int = 3
    rising_trend_readings: int = 3
    rising_trend_min_waiting: int = 2

    raise_min_idle_ratio: float = 0.20
    raise_idle_readings: int = 4
    raise_min_verifier_available: int = 1
    raise_min_verifier_available_ratio: float = 0.10
    min_seconds_between_raises: float = 300.0  # "wait approximately 5 minutes"
    cut_cooldown_s: float = 120.0
    normal_readings_to_close_event: int = 2

    manual_override_hold_s: float = 1800.0
    max_changes_per_hour: int = 12

    def validate(self) -> None:
        if self.floor < HARD_FLOOR or self.ceiling > HARD_CEILING or self.floor > self.ceiling:
            raise ValueError(
                f"floor/ceiling must stay within {HARD_FLOOR}..{HARD_CEILING}; got {self.floor}..{self.ceiling}"
            )
        if self.floor not in DIAL_LADDER or self.ceiling not in DIAL_LADDER:
            raise ValueError("floor and ceiling must be values on the dial ladder")
        for bands in (self.fronter_bands, self.verifier_bands):
            if not bands or bands[0].min_agents != 0:
                raise ValueError("queue bands must start at min_agents=0")
            for b in bands:
                if not 0 < b.elevated_waiting <= b.heavy_waiting:
                    raise ValueError("need 0 < elevated_waiting <= heavy_waiting")

    @property
    def ladder(self) -> tuple[float, ...]:
        return tuple(v for v in DIAL_LADDER if self.floor <= v <= self.ceiling)


@dataclass(frozen=True)
class FileRulesConfig:
    observe_window_s: float = 600.0
    min_observe_s: float = 300.0
    poor_file_idle_ratio: float = 0.20
    min_transfers_per_busy_agent_hour: float = 1.0  # placeholder until Stoneage confirms
    exhausted_new_leads: int = 200
    exhausted_no_dial_s: float = 180.0
    verifier_low_available_ratio: float = 0.10
    min_seconds_between_switches: float = 1200.0
    max_consecutive_failed_files: int = 2
    switch_reasons_requiring_review: frozenset[str] = field(
        default_factory=lambda: frozenset({"LOW_QUALITY_FILE"})
    )
