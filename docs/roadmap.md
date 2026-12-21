# Roadmap

[ShadowGauge](../README.md) helps developers decide which work to delegate and what that decision costs. The parent stays in charge of delivery. Evidence available during a task stays separate from conclusions drawn later.

## M1 · [Paired evaluation](personal-evaluation.md)

The current priority is personal evaluation in VS Code Copilot, Codex CLI and Claude Code.

### Current goal for VS Code Copilot

Measure decisions the parent makes directly alongside task outcomes and live delegation choices. Keep the developer's normal model, tools and workspace unchanged.

| Step | Evidence to collect |
|---|---|
| Capture | Check actual OpenTelemetry exports against unique client calls. Account for missing inputs, tool schemas, retries and compaction. |
| Compare | Give the candidate only the information available before that call. Evaluate proposed actions off the critical path. Report limited task context separately from full trace replay. Never run a proposed command in the developer's workspace. |
| Validate | Use ongoing framework plugin development. Check useful work independently and keep decisions, task outcomes, background reviews and actual adoption separate. |
| Iterate | Use the candidate service for implementation and independent review where practical. Record development usage separately from experimental calls. |
| Finish | Aim for about 80% of observable native calls to launch a comparable alternative. Report usable decisions and distinct validated tasks per 100 calls, added latency, errors and cost. Review gaps on fresh work. If one input source fails, test an authorized alternative and report evidence separately. Stop after validation. |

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
