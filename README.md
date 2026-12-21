# ShadowGauge

**Which coding tasks could you hand to another model or API and still get results you would accept?**

ShadowGauge is lightweight evaluation middleware for **VS Code Copilot, Codex CLI and Claude Code**. It runs locally through project hooks and Model Context Protocol (MCP) tools. You keep using your coding assistant. ShadowGauge compares its work with an independent attempt by a service you choose.

[中文项目介绍](docs/overview.zh-CN.md) · [Quickstart](docs/quickstart.md) · [中文安装指南](docs/quickstart.zh-CN.md) · [Privacy and security](SECURITY.md)

## What to check before switching

Developers can evaluate a model, an API provider or a router that chooses a model on each request. Teams can compare results across projects using voluntary summaries. The useful question is which tasks you can delegate with confidence.

| Question | Evidence |
| --- | --- |
| Would the result be useful? | Each submission's acceptability, the reviewer's preference and any verified adoption. |
| Would it arrive reliably? | Completion times, missed comparisons, API errors and retries. A rejected API request counts as a service failure. There is no result to grade. |
| Would the switch save time or tokens? | Paired runs record available usage and incur extra calls. Measuring savings is a separate, whole-session experiment in M2. |

## How it works

Install ShadowGauge for a project, choose what it may share and work as usual. The unit of comparison is **one independently verifiable deliverable**. A fix and its regression tests can be one unit across several files. One conversation can produce many units.

```text
            Your assistant plans the work
                         │
                  One deliverable
                 ┌───────┴───────┐
                 │               │
              Native          Candidate
           Your assistant    Another API
          or its subagent    you configure
                 │               │
                 └───────┬───────┘
                    Comparison
                         │
             Local comparison records
```

- **Delegated work.** ShadowGauge gives both workers the task and starting files. If both proposals are ready, your assistant (the parent) can review them with the service names hidden and use either one. In unified text comparisons the parent can continue immediately if the candidate is late. A later review records quality separately. Explicit artifact rendering and the original paired mode can wait for the candidate.
- **Work the parent does itself.** The optional [outcome observer](docs/user-guide.md#compare-complete-deliverables-preview) identifies separate goals in a request and obtains a background alternative from the starting sources. A reviewer compares the deliveries afterward. The candidate cannot overwrite your files.
- **Unequal conditions.** A client may have tools or conversation history the candidate lacks. Known differences are reported. File-only reviews, failed attempts and missing evidence stay outside the matched pair count.

**Both proposals can be acceptable even if the parent picks only one.** ShadowGauge records the judgment, the parent's choice and the files verified on disk separately. A background review supplies no parent choice.

The candidate service reviews background comparisons by default, so a model can judge its own work. These pairs can count toward coverage. For quality analysis, [focus on reviews by a model distinct from both workers](docs/personal-evaluation.md#complete-deliverables). Different route names alone cannot establish that.

## What we are building toward

**M1 is in a private pilot.** The goal is to collect useful comparisons during normal work without making developers wait for a late candidate or score each answer themselves.

| Milestone | Question to answer |
| --- | --- |
| **M1 · Paired evaluation** | Can we obtain reviewed, comparable results for about **80% of observed deliverables**, both overall and for work the parent completes alone? Misses count in the denominator. The percentage is a coverage goal. Actual rates vary by project and client. |
| **M2 · Session experiments** | When work actually moves to another service, how do quality, elapsed time, rework, token use and cost change over a whole session? |
| **M3 · Reusable evaluation** | Can other teams repeat the evaluation on different projects and interpret the results consistently? |

See the [roadmap and readiness checks](docs/roadmap.md) for the evidence needed at each stage.

## Try it

**Have a trial ZIP?** Unpack it outside the project you want to evaluate. Open the included [quickstart](docs/quickstart.md) for a ready-to-paste AI setup request or manual commands for PowerShell and Bash.

**Have the source?** From this checkout, use Python 3.11 or later. Substitute `python3` if needed.

```sh
python build.py
python -I ShadowGauge.pyz demo
```

Look for two `PASS` lines covering source checks and paired API requests. Open the printed HTML report. The demo uses synthetic responses on loopback. It needs no account, editor or API key. To collect real comparisons, continue with the [same setup guide](docs/quickstart.md).

## Choose what to share

Live comparisons use additional API calls and may incur charges. Both scopes can send task text and proposals. Path patterns restrict files only. The optional full-project observer (`--all-tasks --outcomes`) also covers parent-only work across sessions and can send a relative file inventory, selected sources including hidden and ignored files, and final answers. Review the [data boundaries](SECURITY.md) first.

Participants can develop as usual without reading reports. To participate in a shared trial, optionally [export a cumulative summary](docs/personal-evaluation.md#combine-voluntary-contributions). ShadowGauge does not upload that file. It contains a route fingerprint, and its revisions are linkable. Keep local reports and profiles private.

## Documentation

| I want to… | Start here |
| --- | --- |
| Install, check or remove the integration | [English](docs/quickstart.md) · [中文](docs/quickstart.zh-CN.md) |
| Configure another judge, inspect a failure or upgrade | [User guide](docs/user-guide.md) · [中文用户指南](docs/user-guide.zh-CN.md) |
| Run a team trial and combine voluntary submissions | [Trial organizer guide](docs/pilot.md) |
| Understand what is measured and what comes next | [Metrics reference](docs/personal-evaluation.md) · [Roadmap](docs/roadmap.md) |
| Build, test or change the code | [Contributing](CONTRIBUTING.md) |
