import pytest

from stoneage_ai.rules.config import RulesConfig
from stoneage_ai.rules.dial_engine import DialEngine
from stoneage_ai.rules.models import Action, DialerSnapshot, Severity


def fr(ts, level, busy, ready, waiting=0, agents=30, paused=0, oldest=None):
    return DialerSnapshot("fronter", ts, agents, paused, busy, ready, waiting, oldest, level)


def ve(ts, busy, ready, waiting=0, agents=16, paused=0, oldest=None):
    return DialerSnapshot("verifier", ts, agents, paused, busy, ready, waiting, oldest)


def apply(engine, d, now, ok=True):
    engine.on_result(d, success=ok, observed_level=d.to_level if ok else d.from_level, now=now)


# --- Heavy queue -------------------------------------------------------------

def test_brief_example_fronter_30_of_30_busy_8_waiting_cuts_35_to_15():
    e = DialEngine()
    d = e.evaluate(fr(0, 3.5, busy=30, ready=0, waiting=8), ve(0, 8, 8), now=0)
    assert d.action == Action.CUT_HEAVY
    assert (d.from_level, d.to_level) == (3.5, 1.5)
    assert d.fronter_severity == Severity.HEAVY
    assert "all 30 unpaused agents busy and 8 calls waiting" in d.reasons[0]


def test_verifier_queue_cuts_the_fronter_level():
    e = DialEngine()
    d = e.evaluate(fr(0, 3.0, busy=20, ready=10), ve(0, busy=16, ready=0, waiting=6), now=0)
    assert d.action == Action.CUT_HEAVY
    assert d.to_level == 1.5  # 3.0 - 2.0 = 1.0, clamped to the 1.5 floor
    assert d.verifier_severity == Severity.HEAVY


@pytest.mark.parametrize("start,expected", [(3.5, 1.5), (3.0, 1.5), (2.5, 1.5), (2.0, 1.5)])
def test_heavy_cut_never_goes_below_floor(start, expected):
    e = DialEngine()
    d = e.evaluate(fr(0, start, 30, 0, 9), ve(0, 5, 11), now=0)
    assert d.to_level == expected


def test_verifier_with_12_agents_uses_its_own_smaller_threshold():
    e = DialEngine()
    d = e.evaluate(fr(0, 3.0, 20, 10), ve(0, busy=12, ready=0, waiting=4, agents=12), now=0)
    assert d.action == Action.CUT_HEAVY  # heavy at 4 for under 15 agents
    e2 = DialEngine()
    d2 = e2.evaluate(fr(0, 3.0, 20, 10), ve(0, busy=22, ready=0, waiting=4, agents=22), now=0)
    assert d2.action != Action.CUT_HEAVY  # 22 agents: heavy needs 5


def test_long_wait_is_elevated_not_heavy():
    e = DialEngine()
    d = e.evaluate(fr(0, 3.0, 27, 3, waiting=3, oldest=50), ve(0, 5, 11), now=0)
    assert d.fronter_severity == Severity.ELEVATED and d.action == Action.HOLD


def test_no_repeated_cuts_for_the_same_queue_event_then_alert_at_floor():
    e = DialEngine()
    d = e.evaluate(fr(0, 3.5, 30, 0, 8), ve(0, 5, 11), now=0)
    apply(e, d, 0)
    actions = []
    for t in range(15, 120, 15):  # inside the 2-minute cooldown
        actions.append(e.evaluate(fr(t, 1.5, 30, 0, 8), ve(t, 5, 11), now=t).action)
    assert set(actions) == {Action.HOLD}
    d2 = e.evaluate(fr(135, 1.5, 30, 0, 8), ve(135, 5, 11), now=135)
    assert d2.action == Action.ALERT and d2.alert
    d3 = e.evaluate(fr(150, 1.5, 30, 0, 8), ve(150, 5, 11), now=150)
    assert d3.action == Action.HOLD  # alert only once per event


def test_heavy_after_an_elevated_cut_is_not_blocked():
    e = DialEngine()
    for t in (0, 15, 30):
        d = e.evaluate(fr(t, 3.5, 29, 1, waiting=3), ve(t, 5, 11), now=t)
    assert d.action == Action.CUT_ELEVATED and d.to_level == 3.0
    apply(e, d, 30)
    d2 = e.evaluate(fr(45, 3.0, 30, 0, 7), ve(45, 5, 11), now=45)
    assert d2.action == Action.CUT_HEAVY and d2.to_level == 1.5


# --- Elevated ---------------------------------------------------------------

def test_elevated_needs_three_readings_and_blocks_raises():
    e = DialEngine()
    a = [e.evaluate(fr(t, 3.0, 29, 1, 3), ve(t, 5, 11), now=t).action for t in (0, 15)]
    assert a == [Action.HOLD, Action.HOLD]
    d = e.evaluate(fr(30, 3.0, 29, 1, 3), ve(30, 5, 11), now=30)
    assert d.action == Action.CUT_ELEVATED and d.to_level == 2.5


def test_elevated_cut_can_be_switched_off():
    e = DialEngine(RulesConfig(elevated_cut_enabled=False))
    for t in (0, 15, 30, 45):
        d = e.evaluate(fr(t, 3.0, 29, 1, 3), ve(t, 5, 11), now=t)
    assert d.action == Action.HOLD


# --- Raises -----------------------------------------------------------------

def idle_readings(e, start, level, n=4, step=15):
    d = None
    for i in range(n):
        t = start + i * step
        d = e.evaluate(fr(t, level, 15, 15), ve(t, 8, 8), now=t)
    return d


def test_raise_by_half_step_when_both_dialers_have_capacity():
    e = DialEngine()
    d = idle_readings(e, 0, 1.5)
    assert d.action == Action.RAISE and (d.from_level, d.to_level) == (1.5, 2.0)


def test_raises_wait_five_minutes_between_steps_and_stop_at_35():
    e = DialEngine()
    t, level, raises = 0, 1.5, []
    while t < 3600:
        d = e.evaluate(fr(t, level, 15, 15), ve(t, 8, 8), now=t)
        if d.changes_level:
            apply(e, d, t)
            raises.append((t, d.to_level))
            level = d.to_level
        t += 15
    assert [lvl for _, lvl in raises] == [2.0, 2.5, 3.0, 3.5]
    gaps = [b[0] - a[0] for a, b in zip(raises, raises[1:])]
    assert all(g >= 300 for g in gaps)
    assert level == 3.5


def test_no_raise_without_verifier_capacity_or_with_stale_verifier():
    e = DialEngine()
    for t in (0, 15, 30, 45):
        d = e.evaluate(fr(t, 2.0, 15, 15), ve(t, busy=16, ready=0), now=t)
    assert d.action == Action.HOLD and "Verifier has 0 available" in d.reasons[0]
    e2 = DialEngine()
    for t in (0, 15, 30, 45):
        d = e2.evaluate(fr(t, 2.0, 15, 15), ve(t - 120, 8, 8), now=t)
    assert d.action == Action.HOLD and "stale" in d.reasons[0]


def test_stale_verifier_still_allows_cuts_from_fronter_data():
    e = DialEngine()
    d = e.evaluate(fr(0, 3.5, 30, 0, 9), None, now=0)
    assert d.action == Action.CUT_HEAVY


def test_raise_needs_four_idle_readings():
    e = DialEngine()
    d = idle_readings(e, 0, 1.5, n=3)
    assert d.action == Action.HOLD


# --- Freeze, verification, overrides ---------------------------------------

def test_stale_fronter_freezes_and_alerts_after_two_minutes():
    e = DialEngine()
    d = e.evaluate(fr(0, 2.0, 15, 15), ve(100, 8, 8), now=100)
    assert d.action == Action.FREEZE and d.alert is None
    d = e.evaluate(fr(0, 2.0, 15, 15), ve(220, 8, 8), now=220)
    assert d.action == Action.FREEZE and d.alert


def test_failed_verification_freezes_until_reset():
    e = DialEngine()
    d = e.evaluate(fr(0, 3.5, 30, 0, 8), ve(0, 5, 11), now=0)
    apply(e, d, 0, ok=False)
    d2 = e.evaluate(fr(200, 3.5, 30, 0, 8), ve(200, 5, 11), now=200)
    assert d2.action == Action.FREEZE
    e.reset_freeze(observed_level=3.5)
    d3 = e.evaluate(fr(215, 3.5, 30, 0, 8), ve(215, 5, 11), now=215)
    assert d3.action == Action.CUT_HEAVY


def test_only_one_change_in_flight():
    e = DialEngine()
    e.evaluate(fr(0, 3.5, 30, 0, 8), ve(0, 5, 11), now=0)
    d = e.evaluate(fr(15, 3.5, 30, 0, 8), ve(15, 5, 11), now=15)
    assert d.action == Action.HOLD and "previous change" in d.reasons[0]


def test_manual_change_is_respected_for_raises_but_cuts_still_work():
    e = DialEngine()
    e.evaluate(fr(0, 2.0, 15, 15), ve(0, 8, 8), now=0)
    d = e.evaluate(fr(15, 3.0, 15, 15), ve(15, 8, 8), now=15)
    assert d.action == Action.HOLD and d.alert and "Manual" in d.alert
    d = idle_readings(e, 30, 3.0, n=30)  # 7.5 minutes of idle agents
    assert d.action == Action.HOLD and "override" in d.reasons[0]
    d = e.evaluate(fr(600, 3.0, 30, 0, 8), ve(600, 5, 11), now=600)
    assert d.action == Action.CUT_HEAVY


def test_level_above_ceiling_is_clamped_after_override_window():
    e = DialEngine()
    e.evaluate(fr(0, 3.5, 15, 15), ve(0, 8, 8), now=0)
    e.evaluate(fr(15, 4.0, 15, 15), ve(15, 8, 8), now=15)  # someone set 4.0
    d = e.evaluate(fr(30, 4.0, 15, 15), ve(30, 8, 8), now=30)
    assert d.action == Action.HOLD
    d = e.evaluate(fr(1900, 4.0, 15, 15), ve(1900, 8, 8), now=1900)
    assert d.action == Action.CLAMP_CEILING and d.to_level == 3.5


@pytest.mark.parametrize("kw", [dict(ceiling=4.0), dict(floor=1.0), dict(floor=3.5, ceiling=3.0)])
def test_config_cannot_widen_hard_limits(kw):
    with pytest.raises(ValueError):
        DialEngine(RulesConfig(**kw))


def test_narrower_config_is_allowed():
    e = DialEngine(RulesConfig(ceiling=3.0))
    t, level = 0, 2.5
    for _ in range(200):
        d = e.evaluate(fr(t, level, 15, 15), ve(t, 8, 8), now=t)
        if d.changes_level:
            apply(e, d, t)
            level = d.to_level
        t += 15
    assert level == 3.0
