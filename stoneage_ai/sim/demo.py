"""Print the decision feed for a scripted 4-hour simulated shift.

    python -m stoneage_ai.sim.demo
"""
from __future__ import annotations

from collections import Counter

from stoneage_ai.sim.shift import ShiftParams, feed, run_shift

EVENTS = {
    # tick index (15 s each) -> (description, change)
    240: ("10:00 Verifier drops from 16 to 12 agents (breaks)", lambda s: setattr(s.v, "agents", 12)),
    480: ("11:00 Verifier back to 18 agents", lambda s: setattr(s.v, "agents", 18)),
    600: ("11:30 New file loads with a much higher contact rate", lambda s: setattr(s.p, "contact_rate", 0.6)),
    840: ("12:30 File quality falls off", lambda s: setattr(s.p, "contact_rate", 0.06)),
}


def main() -> None:
    log: list[str] = []

    def on_tick(shift, i):
        if i in EVENTS:
            text, change = EVENTS[i]
            change(shift)
            log.append(f"--- scenario: {text}")

    records, _, shift = run_shift(ShiftParams(contact_rate=0.25), 4 * 3600, seed=11, on_tick=on_tick)
    lines = feed(records, "09:00")
    # merge scenario markers by time
    markers = {int(k * 15): v for k, v in zip(EVENTS, log)}
    out, mi = [], sorted(markers.items())
    for line in lines:
        hh, mm, ss = map(int, line[:8].split(":"))
        t = (hh - 9) * 3600 + mm * 60 + ss
        while mi and mi[0][0] <= t:
            out.append(mi.pop(0)[1])
        out.append(line)
    out += [m for _, m in mi]
    print("\n".join(out))
    c = Counter(r.decision.action.value for r in records)
    print(f"\nReadings: {len(records)}  Actions: {dict(c)}")
    print(f"Fronter abandoned: {shift.f.abandoned}  Verifier abandoned: {shift.v.abandoned}  "
          f"Transfers: {shift.transfers_total}")


if __name__ == "__main__":
    main()
