# Install ShadowGauge

[中文](quickstart.zh-CN.md)

ShadowGauge helps you decide which coding tasks another model or API could handle. Keep using your usual assistant. On eligible tasks, ShadowGauge compares a deliverable with an alternative from the service you choose. Your assistant controls what goes into the project.

The current pilot measures quality, reliability and coverage. A background review records no choice by your assistant. Paired runs cost extra and cannot establish savings. You can contribute a summary without reading a report or grading answers.

**You need** Python 3.11+, Git for a Git project, a signed-in client and a service that supports non-streaming Chat Completions. Use `vscode` for local VS Code Copilot, `codex` for Codex CLI or `claude` for Claude Code.

Unpack the ZIP outside your target project on the machine running the client. If you have the source instead, run `python build.py` from its root. Keep `ShadowGauge.pyz` at a stable path. Run commands from its directory.

## Choose what may leave the project

Both choices can incur API charges. One task may trigger several calls. For a spending cap, use your provider’s budget controls. The candidate service reviews by default. If you choose another reviewer, approve that service too. It can receive the task, paths, starting sources, both answers and check results. Screening can miss secrets.

| Choice | What it enables |
| --- | --- |
| **Selected paths** | Compare eligible work with files matching your patterns. Task text and proposals can still be sent. Paths do not filter the prompt. |
| **Full outcomes** | Also observe work done by the parent alone across new sessions. The observer reads eligible working files locally. The service can receive the request, relative file inventory, selected contents including hidden or Git-ignored files, proposed work units, both submissions, check results and final answers. Background comparisons run automatically. |

Set `SHADOWGAUGE_B_KEY` through your secret manager in the environment that launches the client. Never paste its value into chat, commands or files. If the client was already running, restart it from that environment. An integrated terminal cannot change its parent process.

## Install with your AI assistant

Fill in the brackets, choose one scope and paste this request. For manual installation, skip to the next section.

> Install ShadowGauge from [trusted archive directory or source checkout] for [client] in [absolute project path]. Use [full HTTPS Chat Completions URL] and [model or route]. My approved scope is [selected path patterns OR full outcomes]. Use the variable name SHADOWGAUGE_B_KEY. Never read out or save its value. Follow the included quickstart. Check Python, build only if needed, run the offline demo and preview with --dry-run. Show the scope, data sent, endpoint and managed paths. Apply only that approved setup. Preserve existing settings and stop on conflicts. Run status and tell me how to check the first task. Leave trust prompts and optional sharing to me.

## Install manually

Use one shell. Replace the project, client, endpoint, model and example path pattern. The commented line switches to full outcomes if authorized. The example gives the service 600 seconds per request.

### PowerShell

```powershell
python -I ShadowGauge.pyz demo
$sg = (Resolve-Path ./ShadowGauge.pyz).Path
$client = 'vscode'
$project = (Resolve-Path 'C:\path\to\project').Path
$scope = @('--allow', 'src/*.py')
# $scope = @('--all-tasks', '--outcomes')
$setup = @('install', $client, $project, '--unified',
  '--url', 'https://api.example.com/v1/chat/completions',
  '--model', 'your-route', '--timeout', '600') + $scope
python -I $sg @setup --dry-run
```

### Bash

```bash
python3 -I ShadowGauge.pyz demo
sg="$PWD/ShadowGauge.pyz"
client=codex
project=/path/to/project
scope=(--allow 'src/*.py')
# scope=(--all-tasks --outcomes)
setup=(install "$client" "$project" --unified
  --url https://api.example.com/v1/chat/completions
  --model your-route --timeout 600 "${scope[@]}")
python3 -I "$sg" "${setup[@]}" --dry-run
```

### Check the preview and apply

Look for two `PASS` lines from the demo. Confirm the destination, scope and files listed by the preview. It does not contact your service. Apply in the same shell.

```powershell
python -I $sg @setup
python -I $sg status $client $project
```

```bash
python3 -I "$sg" "${setup[@]}"
python3 -I "$sg" status "$client" "$project"
```

## Verify your first task

1. Confirm `key_available` is true in the setup shell. This checks presence only. If false, fix the environment before testing.
2. Open the installed project root. Inspect the generated files and review trust prompts. In VS Code reload the window and start a new Copilot Agent chat. In Codex start interactively and review project hooks separately from workspace trust before using `codex exec`. In Claude Code review hooks and MCP tools.
3. Ask for an ordinary change within scope. Run the same `status` command after the response. `hook_seen` should turn true. If it stays false, check the project path and hook permissions.
4. For full outcomes, check `automatic_outcomes` and `outcomes.total`. If the total stays zero, check local session history. VS Code needs events in `~/.copilot/session-state`. `outcomes.paired` counts completed pairs. `outcomes.gaps` includes pending work and misses. Check again after background review. Selected-path installs can have no pair when the parent works alone.

## Controls and voluntary sharing

| Action | PowerShell | Bash |
| --- | --- | --- |
| Export summary | `python -I $sg contribute $client $project` | `python3 -I "$sg" contribute "$client" "$project"` |
| Local report | `python -I $sg report $client $project` | `python3 -I "$sg" report "$client" "$project"` |
| Pause | `python -I $sg pause $client $project` | `python3 -I "$sg" pause "$client" "$project"` |
| Resume | `python -I $sg resume $client $project` | `python3 -I "$sg" resume "$client" "$project"` |
| Uninstall | `python -I $sg uninstall $client $project` | `python3 -I "$sg" uninstall "$client" "$project"` |

After observations are recorded, `contribute` prints a local JSON path. It uploads nothing. Review and share only that file if you choose. It includes counts, available token sums, client, route fingerprint, series ID and revision. Revisions are linkable and a known route may be recognizable. No task text, source, key or local path is included.

Keep reports and profiles private. Generated files can contain local paths. Inspect `git status` before committing. Pause before confidential work. In-flight calls may finish. Uninstall keeps local metrics. Provider retention policies still apply.

**Upgrading?** Finish active work and close clients using the archive. Back up the old executable, replace it at the same path and repeat your original preview and install with `--replace`. Review any scope changes first. Reopen the client and verify a new task.

**Configuration conflict?** Save your edits separately. Compare them with the managed files before retrying an upgrade or uninstall. If a preview rejects a client configuration, check its JSON syntax and preserve your existing settings.
