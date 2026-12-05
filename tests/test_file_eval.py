from stoneage_ai.rules.file_eval import Diagnosis, SwitchGuard, WindowStats, diagnose
from stoneage_ai.rules.models import DialerSnapshot, Severity


def window(level=3.5, f_busy=20, f_ready=10, v_busy=8, v_ready=8, minutes=10, transfers=10,
           fsev=Severity.NORMAL, vsev=Severity.NORMAL, new_left=None, since_dial=None):
    n = minutes * 4 + 1
    f = [DialerSnapshot("fronter", i * 15, 30, 0, f_busy, f_ready, 0, None, level) for i in range(n)]
    v = [DialerSnapshot("verifier", i * 15, 16, 0, v_busy, v_ready, 0) for i in range(n)]
    return WindowStats(0, (n - 1) * 15, f, v, fsev, vsev, transfers, new_left, since_dial)


def test_idle_at_35_with_verifier_capacity_is_a_poor_file():
    v = diagnose(window(level=3.5, f_busy=18, f_ready=12))
    assert v.diagnosis == Diagnosis.POOR_FILE and v.switch


def test_idle_below_ceiling_means_raise_not_switch():
    v = diagnose(window(level=2.5, f_busy=18, f_ready=12))
    assert v.diagnosis == Diagnosis.UNDER_DIALING and not v.switch


def test_verifier_bottleneck_is_never_blamed_on_the_file():
    v = diagnose(window(level=3.5, f_busy=18, f_ready=12, v_busy=16, v_ready=0, vsev=Severity.ELEVATED))
    assert v.diagnosis == Diagnosis.VERIFIER_CAPACITY and not v.switch


def test_fronter_queue_is_over_dialing():
    v = diagnose(window(fsev=Severity.HEAVY))
    assert v.diagnosis == Diagnosis.OVER_DIALING and not v.switch


def test_too_early_before_five_minutes():
    assert diagnose(window(minutes=4)).diagnosis == Diagnosis.TOO_EARLY


def test_exhausted_list_switches_even_early():
    v = diagnose(window(minutes=2, new_left=50))
    assert v.diagnosis == Diagnosis.FILE_EXHAUSTED and v.switch


def test_busy_agents_with_almost_no_transfers_is_low_quality_and_needs_review():
    v = diagnose(window(f_busy=28, f_ready=2, transfers=1))
    assert v.diagnosis == Diagnosis.LOW_QUALITY_FILE and v.switch and v.needs_review


def test_busy_agents_with_transfers_is_healthy():
    v = diagnose(window(f_busy=28, f_ready=2, transfers=12))
    assert v.diagnosis == Diagnosis.HEALTHY and not v.switch


def test_switch_guard_spacing_and_failure_cap():
    g = SwitchGuard()
    assert g.may_switch(0)[0]
    g.record_switch(0, previous_file_failed=True)
    ok, why = g.may_switch(600)
    assert not ok and "too recent" in why
    g.record_switch(1300, previous_file_failed=True)
    ok, why = g.may_switch(5000)
    assert not ok and "management alerted" in why
    g.record_healthy()
    assert g.may_switch(5000)[0]
