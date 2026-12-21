# Run a private trial

This guide is for the organizer. Participants follow the [quickstart](quickstart.md). Explain how much data may leave the project, which services receive it and how to pause. Coverage varies by client and task.

## Package one common build

Build once from a clean checkout. Record the commit and keep the ZIP outside the project being evaluated.

```sh
git rev-parse HEAD
python build.py --bundle ShadowGauge-trial.zip
```

Give everyone the same ZIP. Do not mix builds within one trial. Upgrading mid-trial follows the upgrade steps in the [quickstart](quickstart.md).

## Check that a new participant can start unaided

Ask someone who has not seen the setup to follow only the ZIP and the quickstart. They should run the demo, preview, apply and check that `hook_seen` turns true after one ordinary task. Fix the documentation or build before inviting others.

## Agree on scope and judge

Participants choose between selected paths and full outcomes. Read the [data boundaries](../SECURITY.md) with them. To measure work completed by the parent alone across sessions, use `--all-tasks --outcomes` where approved. Keep selected-path trials separate.

The reviewer uses the candidate service by default. If you need the judge to be independent of the candidate, configure a separate one using the [user guide](user-guide.md) and use the same setting for everyone. Approve that service for the task, starting files, submissions and check results.

## Sample fairly

Invite participants and tasks by a rule you write down before collecting. Ask each person to export after ordinary work, including tasks that went poorly. Do not hand-pick favorable sessions.

## Collect and pool

Participants run `contribute` and send only the printed JSON file. Ask them to leave endpoints, model names and provider names out of the message and file name. Use a separate `contributions` folder for each build, scope and reviewer setup. The files do not identify those settings.

PowerShell does not expand wildcards for programs, so expand first.

```powershell
$files = @(Get-ChildItem -Path .\contributions -Filter contribution-*.json -File | ForEach-Object { $_.FullName })
python -I .\ShadowGauge.pyz pool @files
```

```bash
python3 -I ./ShadowGauge.pyz pool contributions/contribution-*.json
```

Pooling keeps the latest revision of each series and groups results by client and route fingerprint. In each group, report `outcome_series` out of `series` before calculating coverage. A missing outcome section provides no evidence of how many tasks were attempted.

## Read the metrics

Start with `outcome_all_paired / outcome_all_total`. Report the two counts as well as the percentage. Repeat with `outcome_parent_paired / outcome_parent_total` to check work completed without a subagent. A zero denominator means there is no estimate. Keep missed work, unfinished reviews and unmatched execution visible.

Track interruptions and time spent waiting for comparisons on the same kinds of tasks with observation enabled and paused. Ask participants about unexpected prompts or changes to their workflow.

Separate background reviews from parent decisions. Use `outcome_judge_neither_paired` to see how many judgments came from a reviewer whose reported model differed from both workers. When that number is zero, report workflow coverage and withhold claims about relative model quality.

See the [metrics reference](personal-evaluation.md#combine-voluntary-contributions) for definitions and the [roadmap](roadmap.md#when-to-invite-colleagues) for the pilot checks.
