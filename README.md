# ShadowGauge

**Can another model or API deliver work you would accept on your own coding tasks?**

ShadowGauge runs alongside VS Code Copilot, Codex CLI and Claude Code. It gives a second service the same task and starting files, then records what each side delivered. Your coding assistant stays in charge of the workspace.

[Get started](docs/quickstart.md) · [中文安装指南](docs/quickstart.zh-CN.md) · [User guide](docs/user-guide.md) · [Privacy and security](SECURITY.md)

## Try it

**Have a trial ZIP?** Unpack it outside the project you want to evaluate. Open the included [quickstart](docs/quickstart.md) for a ready-to-paste AI setup request or manual commands for PowerShell and Bash.

**Have the source?** From this checkout, use Python 3.11 or later. Substitute `python3` if needed.

```sh
python build.py
python -I ShadowGauge.pyz demo
```

Look for two `PASS` lines and open the printed HTML report. The demo uses synthetic responses on loopback. It needs no account, editor or API key. To collect real comparisons, continue with the [same setup guide](docs/quickstart.md).

## What a comparison means

One unit is a deliverable you can evaluate on its own, such as a change and its tests. It can span files. A conversation can produce many units.

| During development | What ShadowGauge can measure |
| --- | --- |
| A delegated task has two proposals ready | The parent reviews anonymous proposals. Its preference and verified file changes are recorded separately. |
| The candidate is late | The parent can continue with the native result. A later review measures quality without inventing a parent choice. |
| The parent does the work itself | With optional outcome observation, a background worker uses the original request and starting sources. A reviewer compares the submissions after delivery. |
| The two environments differ | File-only evidence and missed comparisons stay visible outside the matched comparison count. |

The reviewer can find both answers acceptable. A review does not tell you which code was actually used. A different route name does not guarantee a different underlying model. [How to interpret the evidence](docs/personal-evaluation.md)

## Choose what to share

Live comparison uses additional API calls and may incur charges. Start with approved paths or enable full-project observation. The latter can send task text, a relative file inventory, selected sources including hidden and ignored files, final answers and proposals. Review the [data boundaries](SECURITY.md) first.

Participants can develop as usual without reading reports. To participate in a shared trial, optionally [export a cumulative summary](docs/personal-evaluation.md#combine-voluntary-contributions). ShadowGauge does not upload that file. Keep local reports and profiles private.

## Project status

**M1 is ready for a private pilot.** The current focus is reliable collection on everyday work. Coverage depends on the client, task and available evidence. Running both sides adds work, so paired data alone cannot establish savings.

| I want to… | Start here |
| --- | --- |
| Install, check or remove the integration | [English](docs/quickstart.md) · [中文](docs/quickstart.zh-CN.md) |
| Configure another judge, inspect a failure or upgrade | [User guide](docs/user-guide.md) · [中文用户指南](docs/user-guide.zh-CN.md) |
| Run a team trial and combine voluntary submissions | [Trial organizer guide](docs/pilot.md) |
| Understand what is measured and what comes next | [Metrics reference](docs/personal-evaluation.md) · [Roadmap](docs/roadmap.md) |
| Build, test or change the code | [Contributing](CONTRIBUTING.md) |
