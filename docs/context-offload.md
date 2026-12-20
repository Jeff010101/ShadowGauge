# Measuring the effect of offloading

[Overview](../README.md) · [Setup](user-guide.md) · [Paired evaluation](personal-evaluation.md)

Use the optional VS Code Copilot session experiment to ask whether offloading work reduces end-to-end effort while preserving quality. A paired task measures alternatives on the same input. A session experiment changes how the work is done.

## Set up an experiment

Follow the [environment and credential setup](user-guide.md#1-check-the-environment). Use a separate Git workspace for this experiment. One workspace runs one workflow at a time. From the ShadowGauge checkout, preview the installation with your own project, endpoint, model and allowed paths.

```sh
python -I ShadowGauge.pyz install vscode ../my-project --pilot compare --strategy adaptive --hybrid-percent 50 --allow 'src/*.py' --allow 'tests/*.py' --url https://api.example.com/v1/chat/completions --model your-model-or-route --timeout 180 --wait 12 --limit 0 --session-limit 0 --dry-run
```

Review the preview. Run the same command without `--dry-run` to install. Reload VS Code and open a fresh local Agent session for each task.

- `compare` assigns eligible **sessions** in randomized blocks. At 50 percent one of two is Hybrid. At 75 percent three of four are Hybrid. Follow-ups keep the original assignment.
- `native` records a baseline. `hybrid` enables offloading on every eligible session. `observe` is useful for checking local measurement. Native and Observe make no candidate requests.
- `adaptive` can request work on initial tasks and subsequent tool events. Other strategies include `research` for retrieval, `inline` for a patch or advice and `execute` for additional tool-based work.

Hybrid may send the request and selected source to your endpoint. Automatic selection uses tracked paths with their **current contents**, including uncommitted edits. Keep private information out of tasks and selected files. The parent reviews suggestions and controls integration.

`--wait` sets the work budget per trigger, including indexing. `--timeout` sets the API timeout. Zero daily and session limits remove those call caps. Session experiments have distinct input and file selection limits. Read `status` for the effective values.

The current policy requests JSON edits and still accepts earlier framed proposals. Start fresh pilot chats after upgrading. New assignments form separate blocks so results from the two instructions are never pooled in one block.

## Inspect and measure

```sh
python -I ShadowGauge.pyz status vscode ../my-project
python -I ShadowGauge.pyz preview vscode ../my-project "Add a helper to src/app.py"
python -I ShadowGauge.pyz report vscode ../my-project --days 30
```

Preview shows local selection for a task. Use the session identifier from local status to record an independent check. Replace `SESSION_ID` with its unique prefix and `pass` with `fail` or `unknown` as appropriate.

```sh
python -I ShadowGauge.pyz feedback vscode ../my-project --source independent SESSION_ID pass
```

Regenerate the report after feedback. Keep the parent model, settings and acceptance criteria stable. In `pilot.html` and `pilot.json`, compare Native and Hybrid sessions by their original randomized policy. Every assigned session counts, including failures and sessions without a dispatch. A positive Native minus Hybrid difference means Hybrid used less of that resource per session. Check coverage alongside the difference. A missing value in either arm leaves that comparison blank. Missing independent verdicts remain unknown.

The report reconstructs each policy's randomized blocks in assignment order. Each block has one Native session and either one or three Hybrid sessions. The report compares Native usage with the mean Hybrid usage in the same block for both parent and combined tokens. If a time window cuts through a block, the visible sessions still count toward the overall means. Only complete blocks with all values present contribute to the direction counts. Tasks within a block can differ in difficulty.

The `composition` counts describe all complete blocks, including those missing usage. A block is `same` when every session has the same observed, stable parent model and task category. A known difference in either field gives `different`. A missing or ambiguous observation, a model change or a policy change gives `unknown`. The selected model alone cannot establish a match. These counts leave the original assignment groups intact. Even sessions with the same category can differ in scope.

Check the missing counts beside each metric. They count complete blocks where Native, at least one Hybrid session, or both sides lack that measurement. A failed external call with unknown usage can leave combined tokens missing even when parent tokens are available. If missing data clusters around failures, the measured blocks can overstate the benefit of offloading.

Version 4 reports also split complete blocks by independent checks in `blocks.by_check`. A known failure puts a block in `any_fail` even if another check is missing. Only blocks with every session independently accepted enter `all_pass`. The rest are `unknown`. Each group shows lower, equal, higher and unmeasured usage separately for parent and combined tokens. These groups help explain the outcomes. Keep all assignments in the overall comparison to avoid selecting only successful runs.

Copilot totals include the parent and subagents. Combined tokens add external API usage once, including measured failed calls. Failed checks and subsequent parent writes indicate possible rework. Session span includes idle gaps. Time in parent turns excludes gaps between turns. Copilot nanoAIU at shutdown and estimated external USD use different units. Compare similar workloads with independent checks before drawing conclusions about cost or quality.

A session continued under a changed policy keeps its original assignment and is marked as mixed once it starts a follow-up under the new policy. A call still marked `started` has no recorded outcome. An interruption can leave it in that state even if the service processed the request.

In `pilot.json`, compare the selected `model` with `actual_models` reported on parent messages. An Auto selection can resolve to a single model for the whole session. For failed calls, check `rows[].calls[]` for a recognized request ID, timestamp and failure details. Keep these private. A local `deadline` means the draft missed the handoff. For adaptive hooks, a request already in flight can finish after the hook exits. ShadowGauge can then fill in `request_status`, `request_ms` and any usage returned. The original delivery outcome stays unchanged. A late draft never reaches the editor. The request duration overlaps the hook wait. Count its tokens once as part of candidate usage. If the process ends before metering, leave usage unknown.

Use [pause, resume or uninstall](user-guide.md#data-and-controls) to manage the experiment.

## Verify a saved report

Keep the report local. Use the same ShadowGauge revision that produced it. Replace the path below with the file shown by the report command.

```sh
python -I ShadowGauge.pyz verify-report /path/to/pilot.json
```

This offline check recomputes incidents, comparisons and aggregates from the saved session rows. It leaves the file untouched and exits with a nonzero status for an unreadable report or a mismatch. A difference can reflect a change in the calculations between revisions. A match establishes consistency with the saved rows. It cannot establish their origin or completeness.
