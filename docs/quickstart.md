# ShadowGauge for Codex CLI and Claude Code

[中文](quickstart.zh-CN.md)

Use your usual coding assistant. ShadowGauge compares delegated work with a second API and keeps measurements on this machine. You do not need to grade results or read a report.

## Set up once

Use Python 3.11 or newer and a signed-in client with subagents. Unpack the zip outside your project on the machine running the client. Keep it there. From that directory, check the offline demo with `python3 -I ShadowGauge.pyz demo`. Look for two PASS lines.

The candidate service can receive task text, selected files and proposals. Both workers can incur charges. Use a project approved for that service. Set `SHADOWGAUGE_B_KEY` in your client environment through your secret manager. Keep the key out of commands and project files.

In Bash, set the client to `codex` or `claude`. Replace the project path, full Chat Completions URL and route with the values for your trial.

```bash
sg="$PWD/ShadowGauge.pyz"
client=codex
project=/path/to/project
setup=(install "$client" "$project" --unified --all-tasks
  --url https://api.example.com/v1/chat/completions --model your-route)
python3 -I "$sg" "${setup[@]}" --dry-run
```

Review the managed paths. To narrow file access, replace `--all-tasks` with one or more `--allow 'src/*.py'` patterns. Then install and check that `key_available` is true.

```bash
python3 -I "$sg" "${setup[@]}"
python3 -I "$sg" status "$client" "$project"
cd "$project"
"$client"
```

Review project trust, hooks and MCP tools when prompted. Enable subagents in Codex. Start a new conversation and work normally. A delegated task can produce a blind comparison. If the second result is late, work continues. A parent-only request may produce no pair. Run `status` again after a task to check `hook_seen`. Keep the managed files local.

## Optional handoff

From the same shell, run `python3 -I "$sg" contribute "$client" "$project"`. It prints the path of a cumulative JSON file. Share only that file if you choose. It contains counts, the client type, a route fingerprint, a random series ID and a revision. Repeated exports are linkable. Nothing is uploaded by this command. Keep the original logs and reports private.

For your own assistant to interpret the results, run `python3 -I "$sg" report "$client" "$project"` and ask it to explain the local report if permitted. Keep quality, preference and verified edits separate. Pairing alone cannot measure savings.

## Stop

Use `python3 -I "$sg" pause "$client" "$project"` to stop new evaluations. Replace `pause` with `resume` to restart or `uninstall` to remove the integration. Uninstall preserves local metrics. Keep the archive until you have removed the integration.
