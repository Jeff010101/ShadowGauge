# Roadmap

[ShadowGauge](../README.md) helps developers decide which work to delegate and what that decision costs. The parent stays in charge of delivery. Evidence available during a task stays separate from conclusions drawn later.

## M1 · [Paired evaluation](personal-evaluation.md)

The current priority is personal evaluation in VS Code Copilot, Codex CLI and Claude Code.

- Real client trials covering multiple units per request and recovery after interruption.
- No-wait delivery, so a late or missing candidate never holds up the parent. Late and missing results are tracked.
- Edits that reached disk recorded separately from quality ratings, since two proposals can be equally good when only one is used.
- Related files kept together, with adoption verified and generated artifacts inspected separately.

Run live trials in an ongoing, authorized development session whenever possible. Each trial should advance a real deliverable with independent acceptance checks. Use isolated examples for controlled failures or when testing would interrupt active work.

Confirm that ordinary requests yield several independent comparisons in parallel and on follow-ups.

Move on when each client can demonstrate recovery, timely delivery, accurate readback and separate quality and reliability metrics. Document gaps where the host cannot provide evidence.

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
