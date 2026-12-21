# Contributing to ShadowGauge

Use Python 3.11 or later. Start from the repository root. The core and the default test suite use the standard library. Some tests open loopback sockets and create temporary projects. No external model credentials are needed for the offline checks.

```sh
python -m unittest discover -s tests -q
python build.py
python -I ShadowGauge.pyz demo
```

If the default archive is in active use, run `python build.py --pilot` to build `ShadowGauge-Pilot.pyz` alongside it and use that name for the demo. Keep any previous archive referenced by a rollback profile. See the [user guide](docs/user-guide.md) for optional Python checks and live setup.

With Ruff installed, run

```sh
python -m ruff check shadowgauge tests sg.py build.py
python -m ruff format --check --line-length 100 shadowgauge tests sg.py build.py
```

To package a trial, use `python build.py --bundle ShadowGauge-trial.zip` from a clean checkout. Follow the [organizer guide](docs/pilot.md) and [privacy checklist](SECURITY.md).

## Code map

| Area | Entry points |
| --- | --- |
| CLI and installation | `sg.py`, `shadowgauge/integrations.py`, `shadowgauge/control.py` |
| Client events and task selection | `continuous.py`, `observe.py`, `shadow_trace.py` |
| Unified delivery and background work | `handoff.py`, `shadow.py`, `shadow_agent.py` |
| Outcome observation and voluntary summaries | `outcome_watch.py`, `outcomes.py`, `contribution.py` |
| Requests and evaluation | `provider.py`, `core.py`, `shadow_review.py` |
| Reports and session experiments | `report.py`, `pilot.py`, `pilot_store.py`, `pilot_report.py` |

## Change checklist

- Keep native and candidate inputs comparable. Preserve the parent's ability to continue when a candidate fails or arrives late.
- Cover the behavior and a failure path with synthetic tests. Check that missing judgments remain unknown and that a choice alone cannot verify a file edit.
- Use authorized ongoing work for live checks when possible. Use disposable projects for isolated tests and failure injection. Keep tokens, local project paths, chat logs, profiles, reports and built archives out of commits.
- Update the [user guide](docs/user-guide.md) and [metrics reference](docs/personal-evaluation.md) when behavior or exported fields change. See [project scope](docs/roadmap.md) for the evaluation goals.
