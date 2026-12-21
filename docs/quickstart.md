# ShadowGauge for Codex CLI, Claude Code and VS Code Copilot

[中文](quickstart.zh-CN.md)

Use your usual coding assistant. ShadowGauge compares delegated work with a second API and keeps measurements on this machine. You do not need to grade results or read a report.

## Set up once

Use Python 3.11 or newer and a signed-in client with subagents. Unpack the zip outside the project on the client machine. Keep ShadowGauge.pyz there and run the commands from that directory.

**Upgrading?** Finish active work and close clients using this archive before unpacking. Back up the old `.pyz`, keep the same path and settings, and add `--replace` to both the install preview and the install command.

The candidate service can receive task text, selected files and proposals. Both workers can incur charges. Use a project approved for that service. The examples use `--all-tasks`, which includes selected hidden and Git-ignored files. To narrow file access, replace it with `'--allow', 'src/*.py'` in PowerShell or `--allow 'src/*.py'` in Bash.

Set `SHADOWGAUGE_B_KEY` through your secret manager in the environment that launches the client. Keep keys out of commands and project files. If VS Code was already open, restart it from that environment. Setting the key in an integrated terminal only affects that shell and its children.

Choose **one** shell. Set the client to `vscode`, `codex` or `claude`. Substitute your project root, full Chat Completions URL and model or route. The example gives the API 600 seconds for long tasks. Adjust `--timeout` as needed. The parent can proceed while a late candidate finishes.

### PowerShell

```powershell
python -I ShadowGauge.pyz demo
$sg = (Resolve-Path ./ShadowGauge.pyz).Path
$client = 'vscode'
$project = 'C:\path\to\project'
$setup = @('install', $client, $project, '--unified', '--all-tasks',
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
setup=(install "$client" "$project" --unified --all-tasks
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
- **Codex CLI or Claude Code** — Start the client in the project directory. Enable subagents in Codex. Review trust, hooks and MCP tools when prompted and start a new conversation.

Ask for a normal development task. A delegation can trigger a blind comparison. A parent-only task may produce no pair. Repeat the status command to check `hook_seen`. Keep the managed files local.

## Optional handoff and controls

| Action | PowerShell | Bash |
| --- | --- | --- |
| Export counts | `python -I $sg contribute $client $project` | `python3 -I "$sg" contribute "$client" "$project"` |
| Local report | `python -I $sg report $client $project` | `python3 -I "$sg" report "$client" "$project"` |
| Pause | `python -I $sg pause $client $project` | `python3 -I "$sg" pause "$client" "$project"` |
| Resume | `python -I $sg resume $client $project` | `python3 -I "$sg" resume "$client" "$project"` |
| Uninstall | `python -I $sg uninstall $client $project` | `python3 -I "$sg" uninstall "$client" "$project"` |

After an observed delegation, `contribute` prints the path to a cumulative JSON file. Nothing is uploaded. Share only that file if you choose. It contains counts, client type, a route fingerprint, a random series ID and a revision. Repeated exports are linkable. Keep logs and reports private.

For VS Code, the optional next-action reader can also compare decisions made directly by the parent. Run it separately before your next request. It works in open chats without changing editor settings. Live counts can be exported even when no task was delegated. Each candidate request costs extra. Action agreement alone says nothing about which solution worked better.

Use `python -I ShadowGauge.pyz decisions vscode "$project" --task-context --watch` for a local preview. In a project approved for full sharing with `--all-tasks`, append `--send` to compare new tasks and include counts in the export. This shares task text, previous action types, completion flags and eligible relative file names. Stop the reader with Ctrl+C.

Your own assistant can explain the local report if permitted. Separate quality, preference and verified edits. Pairing alone cannot measure savings. Uninstall preserves local metrics. Remove the archive only after uninstalling.
