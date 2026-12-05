"""End-to-end runs of the dial engine against simulated shifts."""
import pytest

from stoneage_ai.rules.config import DIAL_LADDER
from stoneage_ai.rules.models import Action, Severity
from stoneage_ai.sim.shift import ShiftParams, run_shift

SHIFT_S = 4 * 3600


def check_invariants(records):
    last_change_ts = None
    last_heavy_cut = None
    for r in records:
        d = r.decision
        assert r.fronter.dial_level in DIAL_LADDER, r.fronter.dial_level
        if d.changes_level:
            assert d.to_level in DIAL_LADDER and 1.5 <= d.to_level <= 3.5
            if d.action == Action.RAISE:
                assert d.to_level - d.from_level == pytest.approx(0.5)
                assert last_change_ts is None or r.ts - last_change_ts >= 300
            if d.action == Action.CUT_HEAVY:
                assert last_heavy_cut is None or r.ts - last_heavy_cut >= 120
                last_heavy_cut = r.ts
            last_change_ts = r.ts


@pytest.mark.parametrize("seed", range(20))
@pytest.mark.parametrize("contact", [0.08, 0.25, 0.5])
@pytest.mark.parametrize("verifiers", [12, 16, 22])
def test_invariants_hold_across_many_shifts(seed, contact, verifiers):
    records, _, _ = run_shift(
        ShiftParams(contact_rate=contact, verifier_agents=verifiers), SHIFT_S, seed=seed)
    check_invariants(records)


def test_every_heavy_reading_is_answered_by_a_cut_hold_or_alert():
    records, _, _ = run_shift(ShiftParams(contact_rate=0.6, verifier_agents=12), SHIFT_S, seed=3)
    heavy = [r for r in records if Severity.HEAVY in (r.decision.fronter_severity, r.decision.verifier_severity)]
    assert heavy, "scenario should produce heavy queues"
    for r in heavy:
        assert r.decision.action in (Action.CUT_HEAVY, Action.HOLD, Action.ALERT)
        if r.decision.action == Action.HOLD:
            assert any("cut" in x or "floor" in x or "previous change" in x for x in r.decision.reasons)


def test_first_heavy_reading_triggers_immediate_cut_from_high_level():
    records, _, _ = run_shift(ShiftParams(contact_rate=0.6, start_level=3.5), 1800, seed=5)
    first = next(r for r in records
                 if Severity.HEAVY in (r.decision.fronter_severity, r.decision.verifier_severity))
    assert first.decision.action == Action.CUT_HEAVY
    assert first.decision.to_level == 1.5


def test_poor_file_ramps_all_the_way_to_35_and_stays():
    records, _, shift = run_shift(ShiftParams(contact_rate=0.05, verifier_agents=22), 3600, seed=2)
    raises = [r.decision.to_level for r in records if r.decision.action == Action.RAISE]
    assert raises == [2.0, 2.5, 3.0, 3.5]
    assert shift.level == 3.5


def test_understaffed_verifier_holds_the_fronter_back():
    good_v, _, s1 = run_shift(ShiftParams(contact_rate=0.25, verifier_agents=22), SHIFT_S, seed=7)
    thin_v, _, s2 = run_shift(ShiftParams(contact_rate=0.25, verifier_agents=12), SHIFT_S, seed=7)

    def avg_level(rs):
        return sum(r.fronter.dial_level for r in rs) / len(rs)

    assert avg_level(thin_v) < avg_level(good_v)


def test_apply_failure_freezes_engine():
    records, engine, _ = run_shift(ShiftParams(contact_rate=0.05), 1800, seed=1, apply_fails_at=set(range(0, 200)))
    first_change = next(i for i, r in enumerate(records) if r.decision.changes_level)
    after = [r.decision.action for r in records[first_change + 1:]]
    assert after and set(after) == {Action.FREEZE}
    assert engine.verify_failed
