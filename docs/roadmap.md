# Roadmap

[ShadowGauge](../README.md) helps developers decide which work they could move to another model or API. First compare individual deliverables on real tasks. Then measure what changes when work actually moves. Finally, check whether other teams can reproduce the evaluation.

The parent assistant controls delivery throughout. Track live choices, verified file changes and later quality judgments separately.

## M1 · [Paired evaluation](personal-evaluation.md)

The current priority is independent use in VS Code Copilot, Codex CLI and Claude Code. The [trial guide](quickstart.md) covers opt-in observation across sessions and voluntary export. The [organizer guide](pilot.md) covers a private pilot. Check unaided setup and fresh coverage on everyday tasks before extending the pilot to more teams.

### Current goal

Aim for effective pairs on about 80% of independently verifiable deliverables, both overall and separately for work done by the parent alone. Keep development moving when no comparison is available. Count a completed review with comparable execution toward coverage. Report the subset with a known, distinct reviewer separately for quality analysis.

| Step | Evidence to collect |
|---|---|
| Count | Identify acceptance goals before scoring. Include misses, failures and unresolved requests. Audit revisions and parent–child overlap so one outcome counts once. |
| Compare | Preserve the starting files, request and acceptance criteria. Compare actual delivery with an independent alternative. Separate unmatched execution conditions and controlled reruns. |
| Validate | Use ongoing development on real projects. Report valid pairs per hour and per 100 visible calls, foreground impact, usage, errors, rework and costs. A proposed action or a dispatch does not qualify. |
| Review | Check both rates on fresh work. Audit missing boundaries, review quality and interference before declaring readiness. Track implementation and experiment costs separately. |

### Client checks

- Real client trials covering multiple units per request and recovery after interruption.
- No-wait delivery, so a late or missing candidate never holds up the parent. Late and missing results are tracked.
- Edits that reached disk recorded separately from quality ratings, since two proposals can be equally good when only one is used.
- Related files kept together, with adoption verified and generated artifacts inspected separately.

Run live trials in an ongoing, authorized development session whenever possible. Each trial should advance a real deliverable with independent acceptance checks. Use isolated examples for controlled failures or when testing would interrupt active work.

### When to invite colleagues

Review these checks for each of the three clients before sharing a build.

| Check | Evidence |
| --- | --- |
| Ordinary work | A normal request can produce parallel comparisons. A follow-up can produce another without a new setup or a prompt about evaluation. |
| Fair comparison | Workers receive the same brief and files. Known input differences and uncertain reviewer identity remain visible. |
| Continuity | The parent can proceed with a late or missing candidate. Test interruption and recovery without sending the same candidate request twice. |
| Outcomes | Independent checks verify the work. The report distinguishes acceptability, preference, exact readback, partial edits, identical results and fallback. |
| Measurement | Coverage includes missed dispatches. Failures, retry costs, timing and available usage stay separate from quality. Missing counters stay unknown. |
| Participation | A clean installation records work automatically. A participant can export counts without interpreting them, pause and uninstall. Repeated submissions cannot inflate totals. |

Fix any failure that blocks normal work, exposes private content in contributions or misstates an outcome. Document evidence the client cannot supply. A limitation cannot substitute for a failed check.

When the checks pass, freeze the tested build and stop the iteration. A private trial can then gather independent experience. Sample size, a preferred winner, measured savings and publication are separate questions. Reopen M1 for concrete regressions or new evidence.

## M2 · [Session experiments](context-offload.md)

Compare Native and Hybrid sessions once M1 is reliable.

- Whole-session comparisons with independent acceptance checks, elapsed time, usage and cost.
- Totals that include failed attempts and parent rework.

Confirm acceptance checks are independent of the worker being measured.

Report changes in parent and total usage separately. Check repeated runs before estimating savings, and limit conclusions to the measured workload.

## M3 · Reusable evaluation

Build a common protocol, portable metrics and reproducible workloads. Start with [offline scoring for paired exports](personal-evaluation.md#recompute-a-saved-comparison) and [verification of session reports](context-offload.md#verify-a-saved-report).

Public examples need explicit permission to share, independent checks and a clear account of client and tool differences.

Verify reproducibility on a second project before considering a shared benchmark.
