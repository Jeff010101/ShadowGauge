# User guide

[Overview](../README.md) · [中文用户指南](user-guide.zh-CN.md) · [Metrics](personal-evaluation.md) · [Session experiments](context-offload.md)

Received a trial zip? Follow the [trial quickstart](quickstart.md). Normal development collects observations locally. You can [contribute cumulative counts](personal-evaluation.md#combine-voluntary-contributions) without reading a report or sharing raw logs.

Use the offline demo to check your environment. Then try a small project with a coding assistant and a Chat Completions endpoint. Start with a scoped install and review the files it will manage.

## 1. Check the environment

Run these commands from the ShadowGauge checkout. Keep the checkout outside the project you want to evaluate.

```sh
python --version
python build.py
python -I ShadowGauge.pyz demo
```

Use Python 3.11 or newer. The core uses the standard library. The demo should print `PASS` and the location of a local HTML report with synthetic data. No editor, model download or external request is needed. Use `python3` if that is the name of your interpreter.

Live use requires an agent-capable client with project instructions, hooks and tool access. For VS Code unified mode, use a local Copilot Agent session whose events are available under `~/.copilot/session-state`. In a Git repository the installer and hooks need access to Git. Keep the interpreter, archive and profile at stable paths.

### Optional Python checks

To run both proposals against both Python test suites, create a dedicated environment next to the archive before installing. On Windows use

```powershell
python -m venv .shadowgauge/runtime
$py = (Resolve-Path .shadowgauge/runtime/Scripts/python.exe).Path
& $py -m pip install wasi-python==0.1.8 wasmtime==51.0.0
```

On macOS or Linux the interpreter is `.shadowgauge/runtime/bin/python`. Use that interpreter for the installation below. Look for `WASI ready`. Without the optional runtime, Python checks cover syntax only. Tests use an in-memory copy of the supplied Python files. They do not have access to your shell, GPU, host packages or live working tree.

## 2. Connect a candidate

Use the full HTTPS endpoint ending in `/chat/completions`, a model or routing ID and a bearer token. Only literal loopback addresses support HTTP. The service must accept non-streaming requests and return text in `choices[0].message.content`. It should follow JSON instructions.

Set `SHADOWGAUGE_B_KEY` through your normal environment or secret manager. To reuse a different variable, pass `--key-env VARIABLE_NAME`. Supply the name only. **The editor and its child processes must inherit this variable.** A value set only in a terminal that starts after the editor will not reach existing hooks. Restart the client from the configured environment if needed.

If you already keep a local service profile, use `--local-profile NAME` in place of `--url` and `--key-env`. Keep `--model`. ShadowGauge reads `~/.config/NAME/setup.json` (for example, `{"base_url":"https://api.example.com/v1"}`) and a single-line token from `~/.config/NAME/key`. The base URL accepts an HTTPS host with an optional `/v1` path. Only use a profile you control. The installed endpoint must still match before each key read. Rotating the key needs no reinstall. If an older install script used a provider-specific shortcut, replace it with this option. Existing saved profiles still work.

The following examples target local VS Code Copilot. Replace the project path, URL and model. The example permits Python files in `src/` and `tests/`. A `--dry-run` checks the proposed installation and lists managed paths. It does not test credentials or contact the service.

### PowerShell

```powershell
$sg = (Resolve-Path ./ShadowGauge.pyz).Path
$project = (Resolve-Path ../my-project).Path
$py = (Get-Command python).Source  # Omit if you set $py to the optional runtime
$setup = @(
    'install', 'vscode', $project, '--unified',
    '--url', 'https://api.example.com/v1/chat/completions',
    '--model', 'your-model-or-route',
    '--allow', 'src/*.py', '--allow', 'tests/*.py',
    '--timeout', '180'
)
& $py -I $sg @setup --dry-run
```

Check the preview, then install and verify the profile.

```powershell
& $py -I $sg @setup
& $py -I $sg status vscode $project
```

### Bash

```bash
sg="$PWD/ShadowGauge.pyz"
project="../my-project"
py=python3  # Use .shadowgauge/runtime/bin/python for optional checks
setup=(install vscode "$project" --unified
  --url https://api.example.com/v1/chat/completions
  --model your-model-or-route
  --allow 'src/*.py' --allow 'tests/*.py' --timeout 180)
"$py" -I "$sg" "${setup[@]}" --dry-run
```

After checking the preview, run

```bash
"$py" -I "$sg" "${setup[@]}"
"$py" -I "$sg" status vscode "$project"
```

### Choose the scope

- Repeat `--allow` for relative paths or patterns. Quote patterns so your shell leaves them intact. Use forward slashes. A `*` can match across subdirectories. The scope filters file access, **not the contents of a prompt**. Read-only tasks can include the whole request.
- If your original request says `local only` or `no network access`, automatic comparison skips it. If the parent later adds an offline tool restriction to a delegated task, that restriction is passed to both workers. It does not cancel the approved comparison. Use `pause` before confidential work.
- In continuous pairing, `--all-tasks` includes project text selected for the task, **including hidden and Git-ignored files**. The set of files sent depends on the task. Automatic outcome observation, described below, first reads eligible project files locally. Credential stores, repository internals, detected secrets, links and raw binaries remain excluded. Use `--allow` instead for a narrower scope that respects Git exclusions. This filters files only. Task text may still contain private data. Screening cannot recognize every secret.
- `--unified` implies continuous pairing. The default has no per-session or daily start cap. Set `--limit N` for an optional daily limit in UTC on continuous pairing starts. `--limit 0` removes it. It does not limit automatic outcome observation, readers or the total number of API requests. One comparison can use multiple API calls.
- `--timeout` sets the API time budget in seconds. The default is 30. A late unified candidate can finish in the background. `--max-output-tokens 0` leaves output length to the service. A positive value requests a budget within its capabilities. For HTTPS endpoints at `/v1/chat/completions`, `--max-output-tokens auto` first requests `/v1/models` on the same origin with the same credential. If the route lists no usable limit, ShadowGauge leaves the budget to the service. Optional `--max-task-bytes` and `--max-source-bytes` default to zero, with no local input budget. A source budget applies to the selected request, not to the local inventory that outcome observation reads.

### Optional second opinion

In unified mode add `--judge-model your-review-model` to the install command for a second, randomized blind review. This uses the candidate endpoint and credential by default. For a separate provider, also set `--judge-url https://review.example.com/v1/chat/completions` and provide its credential in `SHADOWGAUGE_JUDGE_KEY` or name another variable with `--judge-key-env`. The candidate key is never copied to a separately configured URL. Approve the reviewer for the task, starting sources, both submissions and check results.

Check the endpoint in the preview. **The reviewer receives the task, original sources and both proposals.** Enable it only where that transfer is allowed. It runs in the background and uses additional tokens. A reviewer can share a model with a worker. Inspect the returned IDs in the report.

With no reviewer configured, live evaluations use only the parent. Background evaluations still use the candidate service to judge completed proposals.

## 3. Start a development session

Open the exact project root. Review the project hooks and any trust prompts. Hooks run local commands, so trust the project only after reviewing the preview and the managed files. In VS Code run **Developer: Reload Window** and start a **new Copilot Agent chat**. Use your usual parent model.

Try a normal task with two independent changes under the allowed paths, each with a test. No special command or explicit request for an A/B test is needed. The parent decides whether and how to delegate. It can keep working while a candidate finishes. Copilot follow-up instructions stay with the original request when the prompt and interaction ID match.

In PowerShell, check progress and generate a report.

```powershell
& $py -I $sg status vscode $project
& $py -I $sg report vscode $project --days 30
```

In Bash use `"$py" -I "$sg" status vscode "$project"` and `"$py" -I "$sg" report vscode "$project" --days 30`.

| Signal | What it tells you |
| --- | --- |
| `key_available` | This CLI process can read a credential. Endpoint access still needs a real request. |
| `hook_seen` | The client has started a session with this installation. It can be false before the first request. |
| `shadow.observed` and `shadow.started` | The monitor saw delegations and started comparisons. |
| `shadow.input_repeats` | Launches checked for matching tasks and frozen files, and how many repeated earlier inputs in the same request. Every attempt still counts toward usage and coverage. |
| `shadow.launch_gaps` | Delegations without a comparison so far, including missed siblings in partially covered requests. An untracked dispatch has no known cause. |
| `shadow.requests` | Unique eligible requests with a delegation comparison, only a direct comparison, or no launch observed. |
| `shadow.hook_skips` | Skipped preparations, edits and delegations by reason. Retries count as separate events. |
| `last_request.active_named_sg_workers` | Active native workers named `sg-developer` or `shadowgauge`. |
| `last_request.sg_hook_timeouts` | Copilot hook timeouts attributed to ShadowGauge, grouped by hook. Check for missing evidence before interpreting a result. |
| `shadow.handoff.audits` | Background opinions on live reviews, model overlap and agreement. |
| `shadow.handoff.followup` | Later observed edits, reversions and validation outcomes after adoption. |
| `shadow.handoff.reviews` | Both proposals were offered to the parent. |
| `shadow.handoff.ratings` | Explicit assessments of acceptability and quality, grouped by model overlap. |
| `shadow.handoff.adopted` | Entire edits that matched one proposal on disk. |
| `shadow.parent` and `shadow.passive` | Background results for direct edits and regular subagents. |
| `reliability` | Delivery failures, API compatibility, observed retries and time by role. |

The report command prints a local HTML path. Open **API compatibility and execution reliability** or inspect `reliability.csv` beside the report. Read **Failed work (ms)** alongside **Failures with duration**. A total based on 2 of 3 failures covers just those two. Failed direct calls can include a provider request ID and send time for private troubleshooting. For CLI retries, use the pair ID to find a failed first attempt alongside the final delivery when the client supplies enough evidence. See [how to read the evidence](personal-evaluation.md) for missing values and adoption rules. Use the `Files` columns in `shadow.csv` to check how many proposed edits reached disk intact. Partial matches leave whole-task adoption unchanged.

**Recoverable events** counts Copilot model errors that the client marked as recoverable. Check `reason` in `reliability.csv` for details. A single notification cannot tell you whether the client retried or the task failed.

For a failed or interrupted attempt, check `observed_tokens` and `token_source` in `reliability.csv`. A blank means usage is unknown. A reported zero is a measurement. Keep these counts separate from matched comparisons.

A `prepare_sensitive_source` event means the source check stopped a comparison before sending anything to the candidate. It has no effect on quality scores. If no comparison started, check `shadow.requests.unmeasured_with_skips` in `status`. Its companion `skips_by_request` counts each affected request once per reason. Reasons can overlap.

To [recompute a saved comparison](personal-evaluation.md#recompute-a-saved-comparison) offline, run `python -I ShadowGauge.pyz score-pairs /path/to/shadow.csv`. The JSON separates parent choices from verified edits by delivery. The `file_matches` field reproduces the live file counts. It is `null` when no eligible row has a complete breakdown, including older exports. A native fallback or API recovery can be verified without counting as a win. Use status on the original installation for dispatch coverage.

The `parent` block counts direct edits reviewed in the background. It separates missing reviews from reviews without a verdict. Check how many worker attempts and review calls reported tokens before comparing usage. These results have no parent choice.

When two selected changes reach disk together, `combined_files` counts each confirmed contribution to the shared file. One file can count once for each review. This does not give either proposal a whole-task win. A blank count means the export lacks evidence of a combination.

`distinct_reviewer` requires a recorded decision model different from both workers. A model seen only at dispatch cannot establish who reviewed the result. Votes with unknown reviewer identity remain in the overall totals.

Check `review_timing` and `native_only_reasons` for CLI delivery. A late result may receive a background verdict without changing the original adoption. `judge_usage` and `audit_usage` count known review tokens, including retries and reviews excluded from quality scoring. See [CLI evidence](personal-evaluation.md#cli-evidence) for timing and coverage details.

Start with **Delegation coverage**. A review offer means both proposals were available. Look for a live decision to confirm the parent made a choice. An API-only delivery can rescue a task without establishing a preference.

**Worker usage across all delegations** (`worker_usage` in the exported score) includes workers with complete token counts even when a proposal failed or only one side delivered. **Matched worker comparisons** is the subset with two comparable results. Do not add the two totals or treat the difference as savings.

During parallel Copilot work, ShadowGauge checks all inputs before delivery. After delivery it verifies the full set of proposed changes, so an edit to shared reference material alone cannot invalidate another task's adoption.

In **Native worker model selection**, compare the default and encouraged groups. Check how often the parent suggested a model and how often the worker actually ran with a different model label. Each count includes its own denominator. See [how selection works](personal-evaluation.md#native-worker-model-selection).

Check `Parent decision`, `Parent choice` and `Readback` separately. If both workers delivered the same result, the report keeps the choice and ratings without crediting either worker alone. Model groups compare reported IDs. Different labels can share a backend.

To measure changes in total usage, see the optional [session experiment](context-offload.md). Check how many complete blocks share a stable parent model and task category. Compare parent and total usage separately for blocks that passed all independent checks, had a failure or lacked checks. The overall comparison keeps all assignments, including sessions with no offload.

### Compare complete deliverables (preview)

Start the observer before sending the next request in an existing session. Use the installed full-project profile and the same session root and operating system account as the client. Choose one command.

```sh
python -I ShadowGauge.pyz outcomes vscode ../my-project --session SESSION_UUID --watch
python -I ShadowGauge.pyz outcomes codex ../my-project --session SESSION_UUID --watch
python -I ShadowGauge.pyz outcomes claude ../my-project --session SESSION_UUID --watch
```

Use the parent session UUID. Copilot Agent Host stores sessions under `~/.copilot/session-state`. For Codex, use the UUID at the end of the rollout filename under `$CODEX_HOME/sessions` (default `~/.codex/sessions`). Claude Code uses the transcript filename without `.jsonl` under `$CLAUDE_CONFIG_DIR/projects` (default `~/.claude/projects`). CLI formats vary. Check the first observed task locally before relying on the totals. A missing transcript or mismatched workspace prevents observation.

Use `--checkout /path/to/worktree` for a linked checkout. An optional `--scope tests/framework` narrows the file inventory to a checkout-relative directory. It does not filter requests or final answers.

The default is local observation. Add `--send` to authorize paid comparisons for new requests. With `--send` the observer first reads eligible project files locally to freeze a baseline. The planner receives the user request and eligible file names. The candidate works from initial files. A separate review receives the original task, evidence and both submissions, including changed files and any accompanying answer. A worker can provide a patch and its verification notes together. File adoption is checked against the files alone. Use this only where sharing those materials is allowed. No editor settings change. Stop with Ctrl+C. The observer cannot apply changes or vote in the editor.

Read the latest JSON line. `coverage.all` and `coverage.parent` give separate ratios for all work and work without subagents. A request starts as one provisional unit. When planning proposes several deliverables, a second check keeps dependent criteria together. Its cost appears under `usage.boundary_check`. Only completed reviews of two recorded submissions count toward coverage. Review boundaries before drawing conclusions, especially follow-ups across turns. Misses stay in `gaps`. A missing denominator gives a null rate. `offline` counts background reviews, `parent_votes` counts explicit choices and `judge_matches` shows potential model overlap. A vote alone cannot establish adoption. Reused worker usage is already in the underlying pair. To inspect a past window without dispatching, omit `--watch` and supply `--since` with an ISO timestamp and UTC offset.

In an all-task profile, a delegate may explicitly include a document that Git ignored and the initial request did not name. The observer checks only that path within the approved scope. Its current text must match the shared input and its modification time must predate or equal the start of the request.

Use `paired_by_route` to see what was compared within each group. `delegate` counts valid comparisons of two worker proposals. `background` compares the recorded delivery with a separately generated candidate. A mixed task can follow either route. `unknown` preserves comparisons with no recognized route. Each group sums to its paired count. These counts do not tell you which result the parent adopted.

For work done by the parent alone, check `parent_usage.tokens.measured` before comparing token totals. `parent_usage.copilot` shows Copilot billing and candidate tokens for the same deliveries. These units do not establish token savings.

For worker costs, compare `paired_usage.native` and `paired_usage.candidate` on the `metered` delegations. Copilot may report worker tokens only after session shutdown. Recheck the same window without `--send` or `--watch`. Missing counters leave the quality result intact. Session totals overlap with worker usage. See [Reading a comparison](personal-evaluation.md#complete-deliverables) for timing and cost definitions.

Within one observation window, the planner may receive the previous single acceptance criterion. It can link an explicit correction or retry by quoting the current request. Linked work uses the updated criterion and the files at the start of the revision. The previous answer and votes stay out of the candidate prompt. Only the final version contributes to quality and coverage. All recorded attempts contribute to usage. Check ambiguous, nonadjacent and multi-goal follow-ups separately. A restart clears the in-memory criterion.

For Python changes, the planner can select existing `unittest` files when testing is allowed. With the optional WebAssembly runtime, the observer runs the selected original suite on the starting code and both submissions in separate guests. Only status labels reach the review, in the same shuffled order as the submissions. `initial_tests` counts each set of runs once, even for a multi-goal request. A missing dependency or a syntax-only check does not establish a test outcome.

With a continuous all-task profile, the observer can include a Git-ignored text file explicitly named in the request. The path must be inside the observed scope and pass the same source checks. Other files in the ignored folder stay out of the inventory.

The background worker can search the initial snapshot, including eligible files it has not opened. A literal search returns matching paths and line numbers. Reading file contents is a separate step subject to the source budget. Searches include the worker’s own staged changes and never consult the live checkout.

A worker can propose a new file inside the observed scope without naming it in advance. The observer compares the initial inventory with the recorded edits. If terminal tools were involved and the edits account for the scoped changes, `artifact_only` reports the file review separately. It adds nothing to matched execution coverage. `verified_choices` counts choices with confirmed readback. `inconclusive_reasons` distinguishes insufficient evidence from malformed or inconsistent reviews.

### Automatic outcome observation (optional)

In a unified `--all-tasks` installation, add `--outcomes` to the install command. This is an explicit opt-in. Each new prompt then starts a detached observer for that session, which runs the same comparison as `outcomes --send`. Calls run automatically and can incur charges. Review the preview first.

- **Limits.** It observes only requests that start after the prompt hook launches. Earlier history is never replayed. It reads the client's local session records, gives up if they do not appear within about a minute, and exits after about a minute of idle time. It stops when the profile is paused or changed. It cannot apply changes or vote. Requests with attachments, unknown edit targets, unverified tools or a changed checkout appear as gaps. Coverage is measured, not guaranteed.
- **What is sent.** Before planning, the observer reads eligible project files locally to freeze a baseline, including uncommitted work. The planner receives the request and the sorted inventory of eligible file names. The candidate worker receives the request and the selected initial files, plus any frozen files it opens or searches. For a request with several deliverables, an independence check receives the request and the proposed deliverables. The reviewer receives the request, the initial sources, both submissions (the final answer and the changed files) and initial test statuses. It uses the candidate service unless you configured a separate review. Content that looks sensitive is withheld, but screening cannot recognize every secret.
- **Privacy.** The local database keeps digests, statuses, counts and model IDs, not request or answer text. Your client's own history is separate.
- **Opt out.** A request that asks for local-only work, no network, or no uploading, sharing or evaluation service is skipped as `opt_out`. `pause` stops new comparisons. Run it before confidential work.
- **Interruption.** When an observer stops, requests it left registered, planning, planned or reviewing are marked `interrupted`. They are not resumed and stay in the denominator as gaps.
- **CLI clients.** The prompt hook starts the observer for ordinary prompts without a ticket. These receive a background comparison. A live proposal pair is used only when that request delegated through a ticket.

See [Reading a comparison](personal-evaluation.md#complete-deliverables) for the evidence groups and [shared counts](personal-evaluation.md#combine-voluntary-contributions) for the optional version 3 export.

### Optional next-action comparison

Use this independent reader to study how a candidate handles a task when the full input trace is unavailable. It uses existing local Copilot session events. It does not enable telemetry or change editor policy. Use it only where sharing the task and progress data is permitted.

```sh
python -I ShadowGauge.pyz decisions vscode ../my-project --task-context --watch
```

Start the reader before the next request. It follows new tasks in both open and new chats rooted in this project. To follow just one chat, add `--session UUID` from `~/.copilot/session-state`. To review an earlier window use `--session UUID --since 2026-01-01T09:00:00+08:00` with the appropriate time and offset. A single pass with a session and no time filter includes its whole local history.

- The default is a local inspection. Add `--send` to submit each new eligible decision to the installed `--all-tasks` candidate. Each submission incurs its own cost. This is separate from automatic task pairing and its sampling budget.
- The shared data includes the current user or delegated task, prior action types, tool completion flags and eligible relative file names. Task descriptions themselves can contain sensitive data. The reader excludes tool argument bodies, command output, assistant replies, private reasoning and the current action. Candidate suggestions never execute.
- Inspect the latest line for each chat. [Next-action metrics](personal-evaluation.md#next-action-agreement) describe agreement on the first action class. This provides limited evidence about planning. Use the full task report for independent outcome checks and actual adoption.
- Ctrl+C stops the reader. A normal project session works without it. Do not sum this reader’s counts with full trace replay of the same calls.

### Optional Copilot decision replay

This experimental reader covers choices made directly by the parent, including tool calls. It runs in a separate terminal. Normal task pairing works without it.

**Check access first.** A content trace can contain instructions, code, tool output, private messages and data from other workspaces. Use a private local file outside source control, limit capture to an authorized session and avoid unrelated activity. Do not attach the trace to a report. If the local Agent Host supports file export, these are the relevant VS Code user settings. Replace the path with an absolute path in an existing private directory.

```json
{
  "chat.agentHost.otel.exporterType": "file",
  "chat.agentHost.otel.outfile": "/absolute/private/copilot.jsonl",
  "chat.agentHost.otel.captureContent": true,
  "chat.agentHost.otel.enabled": true
}
```

Start the reader **before** opening a fresh local Copilot Agent chat in the project. Use the same trace path in both places.

```sh
python -I ShadowGauge.pyz decisions vscode ../my-project --trace /absolute/private/copilot.jsonl --watch
```

This only reads local evidence. Look for `trace_available`, then check `observed`, `matched` and `ready`. If no records appear, verify the active user profile, the export file and the session's working directory. If the settings show **Managed by organization**, confirm the effective output path with your administrator. An enabled exporter alone does not guarantee a local file. Earlier missing context cannot be recovered by turning on capture later. Use `--session UUID` for one existing session under `~/.copilot/session-state`. Omit `--watch` with a UUID for a single pass.

- Add `--send` only with permission to share complete visible prefixes and an installed VS Code `--all-tasks` profile. The candidate gets system instructions, prior messages, tool results and available function schemas. Its proposals never run. Filtering cannot guarantee removal of secrets or unrelated material.
- Add `--judge` with `--send` to share both proposals and their context with the configured reviewer. It defaults to the candidate service. Select this on the first run. Repeated reads do not request a second vote or resend a claimed call.
- Each new decision can send a growing context and incur separate charges. This explicit replay runs independently of the normal task sampling budget. Check [decision metrics](personal-evaluation.md#copilot-decisions) before expanding a trial.

Stop the reader with Ctrl+C. Restore the previous export settings and dispose of the local trace according to your retention policy. Stopping the reader alone leaves the editor's exporter running.

## Other clients

Use the same endpoint and scope. Replace `vscode` with the client ID and replace `--unified` with the flags below. Use the same client ID for status, reporting and removal.

| Client | ID and flags | Setup check |
| --- | --- | --- |
| VS Code Copilot | `vscode` · `--unified` | Review `.github` hooks and instructions, then check the project MCP server in `.vscode/mcp.json`. |
| Codex CLI | `codex` · `--unified` | Review `AGENTS.md` and project configuration, agent and hooks under `.codex/`. Trust the project and required tools. Enable subagents. |
| Cursor desktop | `cursor` · `--paired` | Review `.cursor/` rules and hooks. Enable the project MCP server and check for `sg_prepare`. |
| Cursor CLI | `cursor` · `--paired --cursor-cli` | Review the MCP permissions added to `.cursor/cli.json`. Server approval is separate. Use a separate profile from desktop. |
| Claude Code | `claude` · `--unified` | Review `.mcp.json` and the project settings, rules and agent under `.claude/`. Approve the project server if appropriate. |

Start a new session after installation. For remote development, install where the agent runs and verify access to the candidate from that environment.

For unified CLI comparisons the parent prepares an MCP ticket and the native agent redeems it. Both workers receive the same task and initial files. The native worker returns an ID. The first `sg_review` shows all proposals available at that instant, without waiting. Reopening the review keeps the same proposals and labels. Later responses are for background evaluation only. Generated artifacts use the separate paired rendering and inspection workflow, which can wait for the candidate up to its timeout.

When a CLI review is excluded, look at `Input gaps` in `shadow.csv`. Alignment covers the requirements and working context of that subtask. A difference between solutions is a quality question. See [CLI evidence](personal-evaluation.md#cli-evidence) for the labels.

The CLI tools split large briefs and reviews into pages automatically. Reading more pages does not launch another API worker. Missing pages exclude the pair from matched comparisons.

For native worker usage, check `A usage source` in the CSV exports. ShadowGauge reads the matching local worker transcript and keeps counts and model evidence without copying messages. Missing counts stay unknown. The report shows which worker lacked complete counts. When `Native redispatched` is `True`, only the last native worker’s usage is counted and shown separately. On an existing Claude Code installation, finish active work, preview the original install command with `--replace --dry-run`, then use `--replace` to register `SubagentStop`. Start a new session.

For small changes to existing files, both workers can send exact replacements. ShadowGauge reconstructs the complete files from the same snapshot before review. Full-file proposals still work. No extra setup is needed.

CLI workers can run in parallel. For changes to the same file, the parent should apply and confirm the first ready change before reviewing the next. `parallel_changes` marks verified edits preserved in the proposals, including distinct Python functions or methods added at the same insertion point. The parent checks compatibility and controls what gets written. If it combines both edits before confirming either one, the file may match neither proposal exactly. Keep the combined work. Do not rewrite it for the measurement.

The parent calls `sg_choose` before editing and `sg_confirm` after writing the selected files. If the parent has already applied the entire selected proposal, ShadowGauge verifies the files during the choice. If the files have changed, ShadowGauge records the rating and file matches without offering a stale patch. A late choice stays out of blind comparisons. If confirmation is missing, the Stop hook checks the files at the end of the turn. A combined result or a tie without a pick can show file matches without awarding either worker a win. See [CLI evidence](personal-evaluation.md#cli-evidence) for verification and routing details.

If the native worker starts but returns no pair ID, the parent can call `sg_recover` once. A completed candidate is available for immediate review. Otherwise the native worker can resume with the original inputs. Recovery with one proposal counts separately from a blind comparison. The Readback column shows no file match until the parent checks the files.

Check `shadow.requests`, `shadow.handoff` and `latest` in status. Use `pairs.csv` for MCP decisions and `shadow.csv` for delivery and background outcomes. These views can describe the same task. Ordinary CLI agents without a ticket contribute to observed dispatch counts when the client reports them. Their outputs are not automatically paired. Direct edit comparisons require a visible edit target before the write and a stop hook. Arbitrary shell writes can be missed.

Codex and Claude Code also accept `--paired` for the original workflow that waits for the candidate up to its timeout.

For VS Code, `--paired --shadow` adds background observation of ordinary subagents to the MCP workflow. Choose `--unified` for automatic delivery based on candidate readiness.

In unified VS Code sessions, a delegation can name both temporary dependencies and project files. The native task continues unchanged. ShadowGauge saves the initial state of the named, eligible project files only. If those files change, even through a script, it can review the edits after the turn. Look for `Partial inputs` in `shadow.csv`. Undeclared shell writes can still go unseen.

## Data and controls

An eligible request can send the task, approved source text and both proposals for evaluation to your endpoint. Direct edits may send the original parent request. With `--outcomes` or `--send`, parent-only requests, file names and final answers can also be sent. Each review and replay can consume tokens. Do not include confidential material that the endpoint may not receive.

Profiles are under `.shadowgauge/` beside the archive by default. To place them elsewhere, pass `--data PATH` **before** the command every time. Keep profiles outside the evaluated repository. Each client and workspace has its own profile. Generated project files can include absolute local paths. Inspect `git status` before committing project changes.

Unified replay inputs include task text, file snapshots and proposals. They expire after 24 hours and are removed on subsequent access. Pausing or uninstalling clears replay inputs. Local metrics and reports remain for analysis. They can include timestamps, model IDs, counts, decisions and check results. Treat them as private. `contribute` writes a cumulative counts file locally and uploads nothing. Share only that file if you choose. Repeated exports are linkable. Your client's own chat history and provider retention policies are separate.

To erase retained local data, uninstall first and wait for active requests to finish. Identify the profile for that client and project in your data directory. Remove only that profile and any local reports or exports you no longer need. Other projects can share the same data directory.

Use the same PowerShell variables as above. Run only the command you need.

| Operation | Command |
| --- | --- |
| Stop new evaluations and clear replay inputs | `& $py -I $sg pause vscode $project` |
| Resume for new sessions | `& $py -I $sg resume vscode $project` |
| Preview a change to the existing setup | `& $py -I $sg @setup --replace --dry-run` |
| Apply a reviewed change | `& $py -I $sg @setup --replace` |
| Restore the previous managed setup | `& $py -I $sg restore vscode $project` |
| Remove the managed setup | `& $py -I $sg uninstall vscode $project` |

Requests already in flight can complete. Pause before starting confidential work. Reload the window and start a new session after changing the setup. A changed installation keeps a rollback copy. Keep the previous executable available. If you edited a managed file, reconcile your changes first. ShadowGauge refuses to overwrite it.

### Upgrade an existing installation

1. Finish active comparisons and close clients using the archive. A running Python process can keep the old file offsets and fail to load modules if you overwrite the `.pyz`.
2. Keep a copy of the old archive. Put the new one at the same path and keep the same profile directory. Preview the original install command with `--replace --dry-run`, then apply it with `--replace`.
3. Reopen the client, start a new session and check `status`. To roll back, close the client again. Use `restore` for the previous managed setup if it changed, and put the saved archive back separately.

For a side-by-side upgrade in VS Code unified mode, keep the old archive and run the same install command from a new named `.pyz` in that directory. Use the original interpreter and profile with `--replace --dry-run` first and `--replace` to apply. A compatible path or guidance refresh retains the session binding and evaluation history. Running processes may still use the previous version until restarted. Service, permission or tool changes can clear active comparisons.

### Linked Git worktrees

Add `--include-worktrees` to a unified install to include targeted paths in registered Git worktrees of the same repository. Use absolute paths for linked files. One delegation can span several checkouts. Both workers see the same relative paths with a distinct prefix per checkout. The parent gets the path mapping for integration. Repeated direct edits share one comparison per request per checkout.

If you open the linked checkout in its own VS Code window, preview `& $py -I $sg install-worktree vscode $project ../my-feature --dry-run`. Remove `--dry-run` to install an independent profile there.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| No report yet | Run a task first. Reporting needs a local metrics database. |
| No hook activity | Check the workspace root, project trust and hook paths. Reload and start a new agent chat. |
| Hooks run but no pair starts | Check `paused`, `skipped_requests` and `shadow.hook_skips`. A parent-only discussion may have no comparison. In unified all-task mode a worker without a file list can run with native tools and a background comparison. Only verified shared inputs qualify for live blind review. |
| Native subagent fails | Check the actual model in the client's task details. A custom endpoint may serve the native worker too. Compare the client's error with the A and B statuses before attributing an outage to either service. |
| Agent appears stuck | Inspect `last_request.pending_tools`, `pending_other_permissions`, `active_subagents` and `session_lock_timeouts`. Resolve pending client prompts. A slow native worker can still delay its own result. |
| Candidate fails | Check the endpoint, model ID, credential in the client environment and `B status` in the report. See [failure labels](personal-evaluation.md#failure-labels). |
| Configuration already exists | Use the original archive and profile path. Preview `--replace` and resolve any conflicting files first. |
