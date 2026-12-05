# Stoneage AI: rules engine (Phase 0)

Deterministic dial-level, queue and file-diagnosis rules for the Stoneage AI
Operations Manager, plus a seeded shift simulator to test them. Nothing here
talks to VICIdial or the scrubber yet.

- `stoneage_ai/rules/config.py`: settings; hard limits (1.5 to 3.5 ladder) are code constants
- `stoneage_ai/rules/severity.py`: dynamic queue severity per dialer (Normal, Elevated, Heavy)
- `stoneage_ai/rules/dial_engine.py`: one decision per reading (freeze, cut 2.0, cut 0.5, raise 0.5, hold), verification and manual-override handling
- `stoneage_ai/rules/file_eval.py`: bad file vs capacity problem diagnosis, and switch anti-churn guard
- `stoneage_ai/sim/`: shift simulator and a scripted demo

```
python -m pytest -q              # 220 tests
python -m stoneage_ai.sim.demo   # decision feed for a scripted 4-hour shift
```

Design and plan: see the "Stoneage AI Operations Manager: Discovery, Architecture and Plan" doc.
