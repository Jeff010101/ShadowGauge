# ShadowGauge

ShadowGauge compares work from your coding assistant with an alternative model or routing service on the development tasks you already do. It runs locally alongside your assistant. The parent agent plans the work, reviews proposals and controls the workspace.

**Can a different API deliver work you would accept, and what would change if you used it?** ShadowGauge records which proposals met the requirements, which one the parent preferred, and which edits actually reached disk. Two proposals can be equally good even when only one is used.

## Try it locally

From this repository, with Python 3.11 or later, run

```sh
python build.py
python -I ShadowGauge.pyz demo
```

Open the printed `report.html` path. The demo uses fixed responses over loopback. It needs no account, API key or editor. The numbers illustrate the workflow.

**[Connect your coding assistant](docs/user-guide.md)** · [中文快速入门](docs/user-guide.zh-CN.md) · [Roadmap](docs/roadmap.md) · [Read the metrics](docs/personal-evaluation.md) · [Run a session experiment](docs/context-offload.md) · [Contribute](CONTRIBUTING.md)

For a private trial, check [M1 readiness](docs/roadmap.md#when-to-invite-colleagues) before sharing. Run `python build.py --bundle trial.zip` to package the executable and standalone instructions for VS Code Copilot, Codex CLI and Claude Code in [English](docs/quickstart.md) and [Chinese](docs/quickstart.zh-CN.md). Participants use their own accounts and keep their raw data local. [Combine voluntary contributions](docs/personal-evaluation.md#combine-voluntary-contributions) offline.

## Where it fits

The unit of comparison is one independently reviewable task. A change to a library and its tests can travel together. A single chat can produce many comparisons, including follow-ups.

The [trial setup](docs/quickstart.md) enables `--outcomes` for approved projects. It also compares work the parent completes alone. A background observer reads local session records, sends the request and relevant sources to the candidate, then submits both answers for review. The parent can keep working. Run `status` to check `outcomes.total`, `outcomes.paired` and `outcomes.gaps`.

```text
Developer → parent agent → task and initial files
                             ├─ A · native subagent
                             └─ B · candidate API
                                      ↓
             Is B ready when the parent receives the proposals?
               ├─ Yes → parent reviews anonymous X and Y
               └─ No  → parent continues with A, B is evaluated later
                                      ↓
              Parent integrates changes → local readback and metrics
```

The **unified** workflow uses Copilot hooks in local VS Code and an MCP worker in Codex CLI and Claude Code. It avoids waiting for a late candidate. Reviewing two proposals still takes time. Regular Copilot subagents with their own tools and direct parent edits can also supply background comparisons, reported separately. A task can continue even when no comparison is possible.

| What you want to learn | Where to start |
| --- | --- |
| Can a candidate handle the same work? | `--unified` in VS Code Copilot, Codex CLI or Claude Code. Cursor supports `--paired`. |
| Did the parent choose a particular model more often when quality was equal? | [Review outcomes and model groups](docs/personal-evaluation.md) |
| Does offloading work change end-to-end effort, quality or usage? | [Session experiments](docs/context-offload.md) in VS Code Copilot |

Comparisons use your actual workload and depend on what your client delegates. Running two workers costs extra. Use a separate session experiment to estimate savings.

## Before connecting a service

Live evaluation can send task text, selected file contents and proposals to the configured endpoint. Choose a workspace and scope you may share. Profiles, metrics and short-lived replay inputs stay on your machine. See [data handling and controls](docs/user-guide.md#data-and-controls) before enabling it.
