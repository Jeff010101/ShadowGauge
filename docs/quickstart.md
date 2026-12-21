# ShadowGauge for Codex CLI, Claude Code and VS Code Copilot

[中文](quickstart.zh-CN.md)

Use your usual coding assistant. ShadowGauge compares delegated work and, with your permission, work done by the parent alone with a second API. Measurements stay on this machine. You do not need to grade results or read a report.

## Set up once

Use Python 3.11 or newer and a signed-in client with subagents. Unpack the zip outside the project on the client machine. Keep ShadowGauge.pyz there and run the commands from that directory.

**Upgrading?** Finish active work and close clients using this archive before unpacking. Back up the old `.pyz`, keep the same path and settings, and add `--replace` to both the install preview and the install command. To turn on outcome observation for an existing `--unified --all-tasks` install, also add `--outcomes` to both commands. Older installs without it keep working.

The candidate service can receive task text, selected files and proposals. Both workers can incur charges. Use a project approved for that service. The examples use `--all-tasks` and `--outcomes`. Together they are an explicit opt-in to the transfers described under Outcome observation below, and `--all-tasks` includes selected hidden and Git-ignored files. `--outcomes` works only with `--unified --all-tasks`. For a narrow scope, remove both flags and use `'--allow', 'src/*.py'` in PowerShell or `--allow 'src/*.py'` in Bash.

Set `SHADOWGAUGE_B_KEY` through your secret manager in the environment that launches the client. Keep keys out of commands and project files. If VS Code was already open, restart it from that environment. Setting the key in an integrated terminal only affects that shell and its children.

Choose **one** shell. Set the client to `vscode`, `codex` or `claude`. Substitute your project root, full Chat Completions URL and model or route. The example gives the API 600 seconds for long tasks. Adjust `--timeout` as needed. The parent can proceed while a late candidate finishes.

### PowerShell

```powershell
python -I ShadowGauge.pyz demo
$sg = (Resolve-Path ./ShadowGauge.pyz).Path
$client = 'vscode'
$project = 'C:\path\to\project'
$setup = @('install', $client, $project, '--unified', '--all-tasks', '--outcomes',
  '--url', 'https://api.example.com/v1/chat/completions',
  '--model', 'your-route', '--timeout', '600')
python -I $sg @setup --dry-run
```

### Bash

```bash
python3 -I ShadowGauge.pyz demo
sg="$PWD/ShadowGauge.pyz"
client=codex
project=/path/to/project
setup=(install "$client" "$project" --unified --all-tasks --outcomes
  --url https://api.example.com/v1/chat/completions --model your-route --timeout 600)
python3 -I "$sg" "${setup[@]}" --dry-run
```

## Install after review

Check for two PASS lines from the offline demo and review the files listed by the preview. Install in the same shell, then check that `key_available` is true.

```powershell
python -I $sg @setup
python -I $sg status $client $project
```

```bash
python3 -I "$sg" "${setup[@]}"
python3 -I "$sg" status "$client" "$project"
```

## Work normally

- **VS Code Copilot** — Open the exact project folder locally. Session events must be available under `~/.copilot/session-state`. Review trust and hooks, run **Developer: Reload Window** and open a new Copilot Agent chat.
- **Codex CLI** — Start interactively in the project directory. Review the project hooks as well as the workspace before using `codex exec`. In our trial a trusted workspace still had untrusted hooks, so tasks succeeded without collecting data. Enable subagents if you want live delegation.
- **Claude Code** — Start in the project directory. Review the hooks and MCP tools when prompted. A denied tool request can prevent a live comparison.

Ask for a normal development task. Repeat the status command after the first response. Look for `hook_seen: true`. With `--outcomes`, check that `outcomes.total` grows as you work. `outcomes.paired` counts completed comparisons. `outcomes.gaps` includes work still in progress (`planning`, `planned`, `reviewing`) and missed comparisons. Check again later if review is pending.

If the total stays at zero, check project trust, enabled hooks and local session history. Confirm you opened the exact installed folder. Start a fresh conversation after configuration changes. Keep the managed files local.

## Optional handoff and controls

| Action | PowerShell | Bash |
| --- | --- | --- |
| Export counts | `python -I $sg contribute $client $project` | `python3 -I "$sg" contribute "$client" "$project"` |
| Local report | `python -I $sg report $client $project` | `python3 -I "$sg" report "$client" "$project"` |
| Pause | `python -I $sg pause $client $project` | `python3 -I "$sg" pause "$client" "$project"` |
| Resume | `python -I $sg resume $client $project` | `python3 -I "$sg" resume "$client" "$project"` |
| Uninstall | `python -I $sg uninstall $client $project` | `python3 -I "$sg" uninstall "$client" "$project"` |

After an observed delegation or, with `--outcomes`, an observed request, `contribute` prints the path to a cumulative JSON file. Nothing is uploaded. Share only that file if you choose. It contains counts, client type, a route fingerprint, a random series ID and a revision. Version 3 adds cumulative outcome counts, including parent-only requests, with no free text, and can be exported even when nothing was delegated. Version 1 and 2 files remain supported. Repeated exports are linkable. Keep logs and reports private.

## Outcome observation

With `--outcomes`, ShadowGauge watches new authorized parent requests in the background, one observation per new prompt. Candidate and judge calls run automatically and each can incur charges. Requests that began before installation, or whose local session records are unavailable, are not observed. Results can arrive after the turn ends, so repeat `contribute` later to refresh the counts.

**Privacy.** By installing with `--outcomes` you consent to send the user task, a relative file inventory, approved file content, the final answer and both proposals to the candidate service and to the judge. The judge uses the candidate service unless you configured another one. Screening cannot recognize every secret. Use only a project approved for this sharing. Exports contain counts only. Logs and local reports stay private.

**Revocation.** Run `pause` to stop new observations, or `uninstall` to remove the managed setup. Requests already in flight can finish. Local metrics remain until you delete them. Data already sent follows the service's own retention policy.

The optional `decisions` reader and older installs without `--outcomes` are still supported, but `--outcomes` does not need them.

Your own assistant can explain the local report if permitted. Separate quality, preference and verified edits. Pairing alone cannot measure savings. Uninstall preserves local metrics. Remove the archive only after uninstalling.
