# Reading a comparison

[Overview](../README.md) · [User guide](user-guide.md) · [Session experiments](context-offload.md)

Run `python -I ShadowGauge.pyz report vscode ../my-project --days 30`. Open the printed HTML file. Use `shadow.csv` beside it for unified comparisons, and `pairs.csv` for the explicit MCP workflow. Regenerating reports reads the local database. Use column names when importing CSV files. Older exports used different headers.

## Complete deliverables

The [outcome observer](user-guide.md#compare-complete-deliverables-preview) reports a separate JSON summary. For each cohort, divide valid paired judgments by all identified goals, including misses. Check `provisional_requests` and audit follow-ups before publishing a rate. Report parent-only work separately. A file-only assessment cannot establish equivalent execution. Keep controlled trials out of the live cohort.

| Evidence | What you can conclude |
| --- | --- |
| `proposal_only` | The parent saw two proposals. Its vote records a choice, with no proof of an exact file match. |
| `readback` | The observer also matched files on disk. A parent can still edit those files later. |
| `background` | A reviewer compared a recorded answer or files with a separate candidate. This supplies no parent choice. |
| `artifact_only` | The files can be assessed, but execution conditions differed or could not be verified. Exclude these from matched coverage. |

Keep `parent_votes`, `file_matches` and quality judgments separate. `verified_choices` requires evidence supporting the recorded choice. Under `by_judge`, the reviewer can match both workers (`both`), one (`native_only` or `candidate_only`), or neither (`neither`). The last group is the primary quality comparison. Missing model identities stay `unknown`. Configured route names cannot establish reviewer independence.

`usage` separates native work, planning, boundary checks, candidate calls and judging. `reused` identifies a candidate already counted in a delegation. An interrupted request stays in the denominator. Requests invisible to the client cannot be counted.

When proposals are identical, the run log retains the original choice. New outcome records attribute that vote to `same` so neither worker gets exclusive credit.

A parent can edit a proposal after its first readback. The observer rechecks the proposed files at delivery, including shell writes that produce no editor event. For shell activity, it also checks for changes elsewhere in the observed scope. Compare `file_matches` with `parent_votes`. A switch from A to B keeps the vote for A, records the file match for B and adds no verified vote. If the final edits extend beyond the proposals or no complete match can be verified after adoption, `diverged_delivery` retains the original vote and leaves the delivery unpaired. An unexposed revision can still receive a fresh background comparison. Copilot helper scripts in the session's own `files` directory count as tool activity and stay out of the checkout snapshot.

Read `initial_tests` as counts of the original suite on `base` (starting source), `a` (the native worker's submission) and `b` (the candidate's submission). A unit with two acceptance criteria can yield two judgments from one set of checks. Changes to test files in either submission do not change that suite. Compare each result with the baseline before attributing failures. A passing suite alone cannot turn an unmatched execution environment into a valid pair.

- `native_calls` counts visible response IDs. Streaming fragments sharing an ID count once. `usage.native` covers CLI parent requests with complete counters, including reported Claude cache reads and writes. Missing counters are unknown. Do not add reused pairs to worker totals.
- `parent_usage` counts fully reviewed background deliveries completed by the parent alone. Count a delivery once even when it covers multiple goals. `tokens` pairs complete native and candidate token counts. `copilot` pairs complete billing increments with candidate tokens for the same requests. Billing units and tokens cannot be subtracted. Each delivery needs complete candidate usage and exactly one complete native meter. Ambiguous or missing usage increments `missing` and contributes to neither side. Earlier versions and evaluation overhead remain in the overall usage totals.
- `paired_usage` compares the two workers on the same set of fully reviewed delegations. Each delegation counts once even when it covers multiple goals. Check `metered` and `missing` against `eligible`. Missing usage on either side excludes both from these totals. Copilot can report the native worker late, at session shutdown. Run the observer again over the same window to refresh the totals.
- `copilot_usage` sums changes in session counters across measured requests, including orchestration and children. Never add these to worker totals. Keep `nano_aiu` and `premium_requests` separate from each other and from the `estimated_usd` amounts under `usage`. A field ending in `_reported` counts observations for that field. Cache counts are already included in Copilot input and reasoning in output. Tokenizers and caching can differ across services.
- `observed_foreground_ms` sums user request durations. `handoff_ms` measures the delivery hook on observed delegations. `post_delivery_ms` measures elapsed time from native delivery to background judgment. To estimate added latency, compare equivalent work with the observer off and on.
- In Copilot, `client_hooks.observed_ms` covers time with at least one client hook running. Divide `within_completed_ms` by `completed_request_ms` for the share of completed request time that overlapped hooks. Each interval counts once. Other extensions and concurrent work can contribute. Unmatched events stay outside the timing totals. A missing duration means there was no matching evidence.

A clear correction to the immediately preceding single goal counts once. Only the latest version can earn credit, even if the earlier version succeeded. If the actors differ, the whole chain is mixed. The original votes and any verified choices remain events. Check `superseded` for earlier version statuses, `revisions` for changes across and within requests, `failed_attempts` for reported service failures by role and `missing_artifacts` for one-sided file deliveries. The observer stores digests for the link and its supporting quote. `recovered_formats` records responses where a complete, unambiguous JSON object followed introductory text. Invalid responses remain separate from model quality.

## Recompute a saved comparison

```sh
python -I ShadowGauge.pyz score-pairs /path/to/shadow.csv
```

Use one export at a time. Repeated exports can cover the same work, so do not add their totals together. The command reads the file locally without a client, profile or API key. It prints aggregate JSON without task identifiers, model names or source paths. Keep the original CSV private.

- `recorded_delegations` counts exported delegate rows. Use the original installation's status for dispatch coverage. Missing dispatches cannot be reconstructed from this file.
- `parent` covers direct workspace edits evaluated in the background. It separates verdicts, recorded reviews without a verdict (`judge_no_verdict`) and edits without a recorded review (`unjudged`). Compare `by_arm.with_tokens` with `by_arm.attempts` before using worker totals. Review usage has its own call coverage. Older exports missing the necessary columns return `null` for this block. These edits never count as delegations, choices or adoptions.
- `native_ok`, `api_ok` and `completed_pairs` track delivery. For comparable pairs, `workers` groups token totals by meter and reports missing measurements separately.
- `live` counts comparable reviews offered before an edit was applied. `choice` counts parent decisions, including unknown choices. Identical proposals cannot earn a unique pick. `adopted` requires a verified, unique match on disk. A choice alone cannot establish adoption.
- Older files without `A usage source` group measured tokens by the counters available, without inferring a client. If `Identical proposals` is absent, a verified unique readback or a file matching only one proposal can establish a difference. A shared readback counts as `same`. Other A/B votes count as `unknown` while explicit quality ratings remain available.
- `distinct_reviewer` repeats the live breakdown where the reported reviewer differs from both workers. `late_verdicts` records background judgments separately. `late_distinct` requires comparable inputs, matching conditions and a background judge known to differ from both workers. Older files without `Late judge group` cannot establish this.
- `verified_by_delivery` counts whole edits that matched exactly one proposal on disk. It separates live review, native fallback, API recovery and edits applied before selection. A single delivery can prove which edit reached disk, but gives no evidence of preference. Live ratings require an explicit successful delivery from both workers. Identical edits cannot establish which worker supplied the result.
- `combined_files` counts confirmed contributions within `file_matches.other`. When two reviewed tasks share a file, ShadowGauge checks whether the selected changes together reproduce the entire observed text from the same starting point. Each eligible review contributes one count for that path. One shared file can therefore contribute two counts. This evidence leaves the original file matches, votes and whole-task adoption unchanged. A missing measurement yields `null`, including on older exports.

## Combine voluntary contributions

Unified installations record work locally. Participants can continue coding without reading or grading reports. To contribute, run the following command on the machine running the client. Substitute `claude` or `vscode` as appropriate.

```sh
python3 -I ShadowGauge.pyz contribute codex /path/to/project
```

Only the printed JSON file is intended for handoff. Nothing is uploaded. The export contains fixed integer counts, including token sums by meter, the client type, a fingerprint of the configured endpoint and model, a random series ID and a revision. It holds no task text, file paths, model names or endpoint URLs. The fingerprint can reveal a match to a known route. Revisions of a series are linkable. Keep logs, local reports, configuration and CSVs private.

VS Code participants who opt into `decisions --task-context --watch --send` without an explicit time window can also export live decision counts. Version 2 adds five counters. Older exports remain readable. Repeated reads of a call count once. Local previews, historical runs and full trace replays stay out of these counters.

- Divide `action_sent` and `action_usable` by `action_observed` for dispatch and usable proposal rates. The denominator includes misses. `action_parent` is the subset of observed calls made by the parent.
- Divide `action_agreed` by `action_usable` for first action agreement. It measures similarity in planning with limited context. Keep this separate from task quality and adoption. Sum counts before computing rates and leave rates with a zero denominator unknown.

Version 3 adds an optional `outcomes` object when the installation recorded request outcomes. It holds fixed integer counts only, with no text or per-task records. Versions 1 and 2 stay valid, and `outcome_series` counts the series behind this section.

- Divide `outcome_<group>_paired` by `outcome_<group>_total` for `all`, `parent` (no subagent), `mixed` and `delegated`. Report parent-only work separately.
- `outcome_gap_*` keeps requests without a valid pair in the denominator. This includes a late candidate still being reviewed, a missing or failed one (`candidate_failed`, `missing_artifact`), and `interrupted` requests. Shell-only file reviews (`outcome_artifact_only_*`, `outcome_artifact_accepted_*`) also remain in `outcome_gap_execution_unmatched` and never count as paired.
- `outcome_<group>_paired_delegate`, `outcome_<group>_paired_background` and `outcome_<group>_paired_unknown` split pairs by route for `parent`, `mixed` and `delegated`. `outcome_evidence_*` splits all pairs into `proposal_only`, `readback`, `background` and `unknown`. `outcome_parent_vote_*` and `outcome_verified_choice_*` keep choices apart from exact file matches.
- `outcome_judge_<group>_*` carries `by_judge` for the groups `both`, `native_only`, `candidate_only`, `neither` and `unknown`. Its fields are `paired`, `accepted_a`, `accepted_b`, `a`, `b`, `tie` and `neither`.
- The `outcomes` object carries no token sums or cost totals. Meter token sums sit in `counts`, as described below.

The analyst can place the submitted files in one directory and run the following command in Bash. For PowerShell, see [pooling instructions](pilot.md#collect-and-pool).

```sh
python3 -I ShadowGauge.pyz pool submissions/contribution-*.json
```

Each series covers one client and workspace from the start of a configuration period. Compatible upgrades retain that period. The latest revision replaces earlier counts, including corrections. The result groups counts by client and configured route. Series count installations over time, not unique developers. Results are task-weighted and self-reported. Treat them as observations from the participating workloads.

- Check `observed`, `started`, `completed` and `reviews` separately. Only comparable live reviews contribute to quality, acceptability and choice. `verified_a` and `verified_b` count unique whole edits. The `distinct_` subset requires a reported reviewer model different from both workers.
- For candidate acceptance use `(acceptable_b + acceptable_both) / (reviews - acceptable_unknown)`. Leave the rate undefined for a zero denominator. Report delivery and measurement gaps alongside the rate.
- Under `counts`, each meter (`codex_turn`, `claude_messages`, `host_total` and `input_output`) has `<meter>_pairs`, `<meter>_a` and `<meter>_b`. The export has no cost totals. A zero pair count means no measured total. These sums cover complete, comparable pairs without a native redispatch. They cannot estimate session savings. Individual failures, retry details and timing distributions remain in local reports.

## Follow a task

In unified mode **A** is the native subagent and **B** is the candidate API. Each receives the same task, initial files and virtual tools. Neither worker writes to the project. The parent integrates the result. Equal visible inputs cannot rule out hidden client context or differences in how services route requests.

If a worker requests a file missing from the shared snapshot, the virtual reader returns the available files and tells the worker to continue. It never fetches extra files from disk. Include any required configuration in the original snapshot. Proposals that change undeclared files still fail validation.

For small edits, both workers can send exact replacements instead of repeating an entire file. Each piece of original text must occur exactly once at its step. ShadowGauge expands the edits in memory and presents complete files for review. A missing or ambiguous match invalidates the proposal without applying a partial change.

In unified mode, Codex CLI and Claude Code can receive long briefs and reviews in several MCP results. The worker or parent reads all parts from the same frozen pair. Additional reads do not launch another candidate request. After a large review the parent uses the selected text from that review. The on-disk check still compares the full files.

For multi-file CLI edits, both workers get the full original brief. At review the parent receives the union of the files either worker changed. If a shared reference changed before review, the parent gets `changed_references` to recheck compatibility. The previous reference text stays out of the patch.

When two CLI tasks edit the same file, the second review can preserve a verified change from the same turn. ShadowGauge checks the original and current file hashes and tries both edit orders in memory. The usual check requires unique matches and identical results. When both tasks insert separate Python functions or methods at the same position, ShadowGauge can keep the verified definitions first. It checks for distinct names and reconstructs the original syntax tree and each proposal separately. The parent sees `parallel_changes` and checks compatibility before writing. Conflicting edits and unexplained changes block delivery of the stale patch.

If the parent combines two selections before confirming either, the end-of-turn check can use the existing readbacks from the same turn and checkout. It requires two explicit choices, the same original text, and the same final text. It checks disjoint edits and distinct Python definitions in memory. Additional edits, missing votes, or a third contribution can leave the combination unconfirmed. The check never writes to the workspace.

| Delivery | What happened | How to count it |
| --- | --- | --- |
| `review` | Both proposals were ready when presented to the parent as X and Y in randomized order. | A live opportunity to choose. |
| `native` | A was usable and B was unavailable at delivery. | A fallback. A later background verdict is separate. |
| `recover` | Only B was usable at delivery. | A recovery, with no head-to-head preference. |
| `continue` or `stale` | Neither proposal could be offered or the initial state could no longer be verified. | Inspect the failure or scope change. |

Ordinary subagents may have additional tools. Their background evaluations, direct parent edits and replays are separate from live reviews. A background judge can assess two completed answers but cannot say what the parent would have chosen.

In `shadow.csv`, `Linked worktree` flags comparisons that included a linked Git checkout. One delegation can span multiple checkouts. Direct edits in the same request are grouped separately for each checkout.

For a follow-up in a linked worktree, use absolute paths in `SG_FILES`. If the client repeats an expanded task, ShadowGauge can recover a unique checkout mapping from the same session. It reads the files again. Ambiguous mappings or missing inputs leave the native call unchanged.

In unified mode, `last_request.completed_pairs` counts units where both workers returned usable responses. `last_request.valid_pairs` requires evidence of comparable inputs as well. Neither count implies a live review or adoption.

During a long delegation, B's status, elapsed time and reported usage can appear while A is still running. Count a completed pair only after both workers succeed. A live review also requires a two-proposal handoff. A hook timeout can leave the parent's choice unknown.

## Separate four observations

The parent assesses each proposal against the request before choosing. ShadowGauge maps the anonymous labels back to A and B. Look at these fields together in `shadow.csv`.

| Column | Meaning |
| --- | --- |
| `Acceptable` | Which proposals independently met the requirements as submitted. Values include `a`, `b`, `both`, `neither` and `unknown`. |
| `Quality` | Which was stronger overall. Values include `a`, `b`, `equal` and `unknown`. |
| `Parent decision` | The explicit review verdict, when available. A tie can still have a chosen label. |
| `Parent choice` | The label the parent chose, or its response if it chose neither label. |
| `Identical proposals` | Whether the two proposals shown to the parent were identical. A blank or dash means the evidence is unavailable. |
| `Readback` | Whether the complete set of files matched A or B at the checkpoint. `same` means both match, `unchanged` means no change and `unmatched` means neither proposal matches. `observed` records a file check after a combined decision or a tie without a pick. Neither worker receives adoption credit. |

When the parent picks a label between identical proposals, the export keeps its choice. The summary counts that pick under `same` and gives neither worker exclusive credit. Explicit quality and acceptability ratings still count. For generated artifacts, equality requires matching generators and matching output files.

When the parent picks a proposal in a blind edit review and no file check is recorded, `Readback` shows `not_observed`. The `choices_without_readback` count includes these choices even if the client was interrupted. They contribute to preference only. A recorded mismatch is a separate outcome. Older exports without the `Read only` column return `null` for this count.

For structured text edits, the `Files a`, `Files b`, `Files same`, `Files unchanged` and `Files other` columns count files that match only A, only B, both, the original, or none of them. The counts cover just the changes proposed by workers visible to the parent. An unused input file contributes nothing. Missing evidence stays blank or appears as a dash. A new readback replaces the previous counts for the same pending task.

Use these counts to inspect mixed edits and later adjustments. An exact file match alone cannot show who authored it. Only an exact match across the whole unit can establish verified adoption. The summary pools files from live reviews with matched environments. Single deliveries remain separate in the export.

For example, `both / equal / a / a` means both solutions were acceptable, the parent saw no material quality difference, chose Native and applied it. B was usable. A was adopted. Neither earned a quality win.

The parent sends a short Markdown reference in its answer. It may be visible in raw chat history. Missing or ambiguous assessments stay unknown. Older choice-only records do not acquire ratings. Read-only answers have no file adoption. Edits require one unique, complete match across the original scope after normalizing line endings. A match says nothing about later revisions or user satisfaction.

## Compare like with like

In `status`, `shadow.handoff.ratings` counts live reviews with matching execution conditions. The `all` group includes reviews with unknown model identity. The other groups compare the parent model with both workers, including reported candidate routes.

- `different` means the parent differs from both workers. Start here for the primary comparison.
- `same` means the parent matches at least one worker. Keep these observations to study usability and choice when models overlap.
- `unknown` means available model IDs cannot establish the relationship.

These groups compare IDs reported by clients and services. A proxy can forward different labels to the same backend. Check routing independently before making a claim about distinct models or providers.

In Copilot exports, `Main model` records the model at dispatch and `Review model` records the model on the decision message. CLI clients can report the decision model on the tool event or its response. `Model group` uses decision evidence. Missing or conflicting reviewer labels count as unknown, while the vote stays in the overall results. When rescoring older exports, ShadowGauge accepts the CLI label in `Main model` only with an explicit `Parent model evidence` source. The exploratory `Parent matches` breakdown can still use the dispatch model when a review label is missing.

`B reported models` lists distinct routes observed across calls. `Verified` flags a unique file match, including for a single delivery. Filter on `Delivery` and `Env match` before counting competitive adoption.

Use `acceptable` to estimate how often B was usable. Divide `both + b` by `both + a + b + neither`. Report missing assessments and sample size alongside the rate. For a preference check, `choices_when_both_equal` counts choices only when both were acceptable and quality was explicitly equal. Compare groups and inspect `Shown first`, task mix, model IDs and delivery time before attributing a difference to model preference. Faster candidates have more opportunities to enter live review.

`shadow.handoff.adopted` counts verified edit matches in comparable reviews. `primary_adopted` further requires a distinct parent model. `shadow.handoff.edit_checks` summarizes cross-tests for reviewed edits with matching conditions. `A tests` and `B tests` show each implementation against the available Python suites. Identical suites run once. A pass on both sides is useful evidence of functional agreement. It cannot determine overall quality.

Both workers can try a temporary Python unittest module in memory. It lasts for one check. Only files declared in the task can appear in the proposed changes.

Syntax-only checks and unavailable tests count as incomplete. `missing_module` means the test loader could not import a module absent from the snapshot. `unsupported_filesystem` means a check required a temporary directory or a disk copy of an in-memory source. Run those checks in the parent workspace. Failed assertions and unrelated runtime errors still count as failures.

Use `Full ID` to join records and `Replay source ID` to link retries. Keep failures and late results in reliability and latency totals. Token counts depend on client and service reporting. Missing usage is unknown. Running both workers adds cost. Use the [session experiment](context-offload.md) to assess savings.

## Coverage and evidence

The **Delegation coverage** table distinguishes launches from reviews. `shadow.live_decisions` counts explicit parent decisions after dual delivery. `shadow.judged` counts background verdicts. `shadow.reviewed` counts tasks with either kind of review once. `shadow.review_coverage` divides this count by observed delegations. An audit does not add a second reviewed task. Read-only decisions count here even though they cannot produce file adoption.

**Matched worker comparisons** uses successful delegated pairs with comparable inputs, including late completions. It reports usage on exactly the tasks where both counters are complete, grouped by the native counter source. The report separates missing native counts, missing API counts and pairs missing both. Zero is a reported value. Timing uses its own denominator. Positive lead means B finished first. `B calls with usage` counts responses reporting both input and output. Older multi-call records with unknown coverage keep their raw counters in the CSV but do not contribute to paired token totals. `B request ms` is the CLI provider request time, already included in the worker duration. These figures exclude parent work and cannot measure session savings.

- **Requests.** `shadow.requests.coverage` divides the number of eligible requests with a started delegation comparison by all eligible requests. Multiple launches in a turn count once. A Copilot steer stays with the original request when the prompt and interaction ID match. Direct-only comparisons and requests with no launch are separate. A request in progress can change categories. Unmeasured reasons reflect observed activity. A terminal command alone gives no safe basis for reconstructing the original files.
- **Delegations.** `shadow.coverage` divides started delegation comparisons by observed delegations. The denominator includes observed dispatches without tracking records. Direct edits and replays stay outside this rate. A missing denominator gives no rate. CLI launches tied to an original ticket and its replacement count once. Retries remain in reliability metrics. Older counts without ticket evidence stay unchanged.
- **Launch gaps.** `shadow.launch_gaps.reasons` groups observed delegations that have yet to start a comparison. `untracked_dispatch` means the observer has no matching record. `missed_in_partial_requests` counts such gaps, including recorded skips, in requests where a sibling started. Counts can change while work is in progress.
- **Skipped events.** `shadow.hook_skips` groups skipped preparations, edits and delegations by reason. One request can generate several skips and still start a comparison. Skips count toward neither API failures nor quality votes. For eligible requests without a delegated or direct comparison, `shadow.requests.unmeasured_with_skips` counts those with any recorded skip. `skips_by_request` counts each of these once per observed reason. Reasons can overlap and do not establish why a comparison was missed.
- **Quality.** In `shadow.handoff.preference`, divide `b_at_least_as_good` by `quality_known` to measure how often B matched or beat A among explicit quality ratings on comparable live reviews. Both can be unacceptable. The `by_model` and `by_first` choice counts include only explicit, acceptable ties. Compare the two splits to check for reviewer overlap and presentation effects.
- **Review agreement.** `shadow.handoff.audits` compares a [second opinion](user-guide.md#optional-second-opinion) with the parent's quality rating. Agreement requires matching conditions, a reported model distinct from both workers and the parent, and a comparable outcome on both sides. A verdict of neither does not establish equality. The CSV distinguishes a different endpoint from a different model. Late results get a background verdict only. They never become live votes.
- **Follow-up.** After a verified match, ShadowGauge keeps local hashes of changed paths, original and adopted text. At later eligible turn boundaries it checks observed editor writes against the latest adoption per path. A change to any tracked file can flag a revision or a restoration of that file. A recognized validation command with an exit code in the same chat is associated with the latest adopted turn. A failing check could concern unrelated work. Manual edits, changes made solely through the shell and missing events may go unseen. Missing observations are unknown, even if the original proposal passed every test.

## Next-action agreement

The [task context reader](user-guide.md#optional-next-action-comparison) predicts a next step with a smaller information set than the native model. It freezes each actor's progress before exposing its decision. Compression of the native context does not erase the separate action history. Agent prompts are counted separately from parent prompts.

For `context=task`, `observed` counts distinct native response IDs. `sent` counts dispatched alternatives, including those that failed after dispatch. `usable` counts structured suggestions with an action class and a nonempty description. `distinct_inputs` counts unique projected states among usable pairs. Each metric answers a different question. Coverage alone cannot establish comparable quality.

- Divide `action_matches` by `usable` for first-action agreement. A response with parallel tools contributes just its first tool. The other tools still inform later decisions.
- Compare `candidate_matches_with_baseline` to `baseline_matches` over the same `baseline_observed` calls. The baseline repeats the preceding action. First steps have no baseline.
- `target_matches` requires both class and file to match. Its denominator is `targeted`, the native first actions with a recognized project file.
- Tool completion indicates a client event. It cannot prove that a test suite passed. Multiple reasonable actions can differ. Read task-level outcomes before concluding that one provider is better.

## Copilot decisions

The [optional reader](user-guide.md#optional-copilot-decision-replay) prints a cumulative JSON summary for each chat. Use the **latest line per session**. Keep call, task and delegation counts separate. Ten tool decisions may all contribute to one task.

| Field | Interpretation |
|---|---|
| `observed`, `parent` | Unique native assistant response IDs in the local session stream and the subset attributed to the parent. Failed requests without a response ID are outside this denominator. |
| `matched`, `ready`, `reasons` | ID-matched chat spans, reproducible visible contexts, and gaps such as missing history, compaction, unsupported content or a user opt-out. Calls with gaps stay in the denominator. |
| `sent`, `coverage` | Native decisions with a dispatched candidate request and their fraction of observed responses. A failed response can still count as a dispatch. |
| `usable`, `usable_rate` | Two structurally readable next steps and their fraction of observed responses. Names, object arguments and required keys are checked. Execution, full schema validation and task correctness require separate evidence. |
| `exact_proposals`, `offline_verdicts` | Equal text and ordered actions ignoring tool call IDs, and randomized reviews. A denotes native, B candidate. A tie is a separate rating. These votes do not record adoption. |
| `distinct_reviewer` | Votes with known reported reviewer and worker model IDs where the reviewer differs from both. The two workers can share a model. |
| `status`, `review_status`, `worker_ms`, `review_ms` | Delivery outcomes and summed service times. Background time does not measure editor delay. |
| `known_native_tokens`, `known_worker_tokens`, `known_review_tokens` | Reported usage only. Check metered counts for missing usage. Native usage covers all metered observations, worker usage covers only metered replays. Replay adds consumption and cannot by itself demonstrate savings. |

In the tested file exporter, a successful compaction reports a summary but omits the runtime’s selection of earlier user messages. Replaying the summary alone would change the task. Affected calls stay visible under `context_changed`. A failed compaction leaves the current history intact.

A local `decisions.sqlite` stores derived results keyed by a hash of the chat, response ID and candidate destination. It contains no prompts or proposed edits. The separate raw export **does** contain content. Stored verdicts remain available with matching session events even after trace removal. Matching and native usage still require the trace. A null rate means no measured sample. A pending or interrupted claim is marked `unfinished` and is never automatically resent. Decision summaries stay separate from the task report and shared contribution counts.

## API compatibility and execution reliability

Use `status` for totals by role and `reliability.csv` for individual executions. A failed call cannot give the other side a quality win. A successful delivery can still receive a poor review. An API compatibility error describes what the endpoint rejected. The error alone cannot identify which component introduced the field.

In VS Code, the hook replaces `SG_FILES` with the frozen JSON workspace. If Copilot returns a background agent ID, collect that result with `read_agent`. A changed prompt in the task history is expected. Resending the same task creates another billable attempt.

`input_repeats.checked` counts launches with a request ID and a local fingerprint of the task and frozen files. Within each request, `input_repeats.repeated` counts launches after the first with matching inputs, even if the worker model changes. The report flags these attempts because they can give one task extra weight. Paraphrases can go undetected. Coverage, votes and usage still count each attempt. The fingerprint stays out of the HTML, CSV and shared contribution.

`missing_brief` means the delegated worker received the original file list instead of the shared task and returned no usable structured proposal. Check the client hook log for a timeout. This is a local delivery failure. The API result remains visible separately.

| Field | Meaning |
| --- | --- |
| `actor` | Native worker, candidate, API baseline, background judge or audit. Host rows show additional failures or interruptions in eligible turns, including CLI worker errors. A Codex wait result and a notification for the same worker count once. Claude Code interruptions require an explicit client flag. Host successes are unavailable, so these rows have no success rate. |
| `route`, `model` | Requested route and reported model when available. A client can report a router alias without revealing its backend. |
| `group`, `reason`, `parameter` | Failure class, specific reason and recognized parameter. Compatibility failures are a subset of failures. Interruptions are separate. |
| `json_error`, `finish_reason` | For a rejected worker reply, `empty_content` means blank text and `invalid_start` means decoding failed at the first character. A reported `stop` or a missing finish reason alone cannot establish truncation. |
| `observed_tokens`, `token_source` | Usage observed on an unsuccessful attempt or interruption. Summaries separate sources and show how many attempts reported each counter. A linked Codex turn can report a partial total that grows as records arrive. Claude Code can report a worker total. Multi-step API workers require counters on every call. Reviews can report a subtotal for metered calls. These values stay outside matched usage and savings estimates. |
| `anchor_error`, `repeated_action` | The first rejected exact edit and the type of repeated action in the same virtual workspace, when observed. The original error remains visible after a correction. No edit text is exported. |
| `outer_http`, `http` | Wrapper status and underlying status when both are visible. |
| `pair_id` | Short local ID for joining both workers to a comparison. It is blank for unlinked errors. |
| `calls`, `retries`, `redispatches` | Worker steps, repeated requests and native task relaunches are distinct. A replacement counts when it claims its ticket. A successful judge retry keeps the first formatting error in `retry_reason`. |
| `before_recovery_ms`, `resume_ms` | Time from ticket assignment to recovery request, then from request to replacement claim. The second value stays blank for an unclaimed ticket. These intervals can overlap worker time. Do not add them to elapsed time. |
| `invalid_submissions`, `replacements` | Native proposals rejected during CLI validation and the count of exact replacements in a delivered proposal. Neither measures API retries. Blank values mean no recorded event. |
| `ms`, `retry_wait_ms`, `retry_ms` | Execution duration, reported retry delay and measured duration of repeated calls. These can overlap. Parallel sums cannot establish the user's added wait. |

For a failed direct call, `request_id` and `request_time` identify the response and local send time if a recognized trace header was present. When a judge retries, `retry_of_id` and `retry_of_time` refer to the first failed call, even if the retry succeeded. A trace ID helps the provider locate a request. It does not establish fault. Keep these IDs private when sharing reports.

Copilot can flag a model call as recoverable before it succeeds or returns a terminal error. The `recoverable` group counts these notifications once per hook invocation. `recoverable_reasons` lists their causes in `status`. A connection reset alone cannot identify the responsible service. These events do not increase failure or retry counts.

Blank fields indicate missing evidence. Direct API requests report local retries only. Providers may retry internally. Simulations and replays are excluded. In unified mode, running `status` or `report` imports available failure metadata from enrolled local sessions. Event logs can rotate before import. ShadowGauge retains normalized labels and measurements without copying error bodies, prompts or request headers into reliability records.

The background judge can return an explanation followed by a single JSON verdict on its own final line. The CSV marks this as `final_verdict` in `Judge format recovered`. Multiple verdict objects, extra keys or text after the verdict invalidate this recovery. `Judge format error` records the final format failure when available. Explanations are discarded.

Review token totals include each call that reported both input and output, including formatting retries. Coverage counts calls, so a successful retry with 80 reported tokens after an unmetered attempt appears as `80 (1/2 calls)`. That subtotal is a lower bound. If neither call reports usage, the total stays unknown. Judge and audit columns in `shadow.csv` separate known subtotals, metered calls and all calls. The input and output columns require complete reporting for the respective count.

## Failure labels

| Signal | Interpretation |
| --- | --- |
| `service_config` | A local credential profile is missing, invalid or points to a different service. No request was sent. Check the profile or reinstall with explicit endpoint and environment variable settings. |
| `output_limit` or `incomplete` | The service stopped before a usable completion. Check the requested budget and service limits. |
| `invalid` | The response could not be parsed. Inspect `A Format error` or `B Format error` for `non_json`, `invalid_json` or `wrong_type` when available. |
| `invalid_action` | The proposed action failed validation, for example a write outside the snapshot. |
| `native_failed` | The client reported a failed native subagent. A started comparison counts toward coverage. It cannot count as a completed pair, a cancellation or a win for either side. |
| `delegate_launch_failed` in hook skips | The observer could not start. The native task keeps its original prompt and later direct edits remain eligible. |
| `source_unavailable` | The hook could not recheck the inputs. The parent gets the unverified native response with a warning. No winner is recorded. |
| `read_only_text` in a recovered format column | An explicitly read-only task returned ordinary prose. Only advice was recovered. |
| `http_…` or a timeout | Check the endpoint, credentials, availability and time budget. |

To retry a retained, eligible unit, replace `FULL_ID` in `python -I ShadowGauge.pyz replay vscode ../my-project FULL_ID`. This sends another request using the current installation, consumes tokens and leaves project files untouched. Inputs expire after 24 hours. Replay results do not change the original evaluation.

## Explicit pairs and artifacts

For `--paired`, inspect `pairs.csv` for input equivalence, decision and confirmation. Keep unverified edits separate. For generated files, the parent reviews generator code, renders both proposals only when safe and authorized, inspects the actual outputs and confirms the chosen files. A generator that looks plausible is insufficient evidence of a successful render.

For a slow Copilot delegation, check `shadow.handoff.candidate_pending_native` in status. It counts running delegations where an API result is available and the observer has yet to see native completion. In `shadow.csv`, native turns cover only matched start and end events for that worker. A turn without a visible message or tool call is not proof of a retry or a provider failure.

## CLI evidence

In unified mode the Stop hook checks pending selections from the current turn if the parent skipped `sg_confirm`. A missing or unreadable file leaves adoption unverified. For combined decisions and ties without a pick, the hook checks files against the proposals shown at review. The first successful check is retained. The hook never writes a proposal or waits for a worker.

The CSV field `CLI configured origin vs B` compares the scheme, hostname and effective port of the CLI environment (`OPENAI_BASE_URL` or `ANTHROPIC_BASE_URL`) with B. Only `same` or `different` is recorded. A blank or dash means unknown. Profiles may override environment variables, and a single gateway can route to many models. Use this hint to investigate shared routing. It cannot establish provider identity or change a model comparison.

For edits to existing files, both workers may send complete files or exact replacements. Replacements run in order against the original snapshot in memory. Each search string must match exactly once at its step. When the same task adds a file, an edit with an empty search string supplies the entire new file. Use the same form to populate an empty file. Omitted existing files stay unchanged, including empty files. The reviewer sees complete reconstructed proposals.

For a large multi-file change, either unified worker can use `stage` to keep complete files in its private workspace across replies. This runs no tests and changes no project files. Only `finish` submits the combined proposal for one review. Extra calls count toward time and usage. A single file must still fit in a reply unless the worker uses exact replacements.

Claude Code and Codex workers can finish a call without returning a proposal. For registered attempts, an exact `unavailable` reply counts as a delivery failure and `denied` counts as an interruption. Repeated waits and end-of-turn notifications count once. A replacement preserves the original delegation count. Neither outcome is a quality verdict.

For malformed JSON proposals, `reliability.csv` records the parser category in `json_error` and whether the endpoint reported a normal stop in `finish_reason`. In Copilot the native worker can expose a parse error without an endpoint stop reason. An unexpected end alone cannot establish a service cutoff. Explicit length stops are classified as `output_limit` separately.

In unified CLI mode, the first `sg_review` freezes which proposals the parent sees. The parent never waits for a missing candidate. A pair that the parent never fetched counts as a delegation and carries any measured usage. It stays out of the handoff denominator.

In `shadow.csv`, `B lead ms` measures candidate completion relative to native submission. `B lead at review ms` measures successful candidate completion relative to the first parent review. A negative first value and a positive second value mean B finished in time for review even though A submitted first. Neither value measures time spent waiting. The first successful review freezes the candidate set and its timestamp before file checks. Fetching another page cannot admit a late result.

For native-only CLI reviews, `CLI native-only reason` distinguishes a later delivery (`completed_late`), a successful result unavailable for review (`not_offered`), an unsuccessful attempt (`unsuccessful`), and no result as of export (`no_result_yet`). Only successful, timed deliveries enter the median. `score-pairs` reproduces these counts in `native_only_reasons`, alongside `review_timing` and its `ready_between` count. Missing columns in older files yield `null`.

The offline `judge_usage` and `audit_usage` totals cover recorded delegations, including retries and attempts excluded from quality scores. Each total reports calls, calls with usage and known tokens. Missing usage remains unknown. Parent-only work and replay are separate.

If a background comparison of a direct parent edit receives prose in place of a JSON action, it can request one correction using the same frozen inputs within the original deadline. The response text is discarded. The correction adds a metered call and its duration appears as `retry_ms` in `reliability.csv` when available. This never delays the parent or retries a live worker.

For CLI reviews, compare the shared requirements for **one independently reviewable unit**. Include its applicable project rules, references and earlier decisions. Independent work assigned elsewhere has its own criteria. Two different solutions can have identical inputs.

The `Input gaps` column in `shadow.csv` records why a comparison may lack equivalent inputs. A parent can identify `missing_criteria`, `private_hints`, `different_sources`, `different_tools` or `other`. `parent_different` means the parent reported a difference without specifying which. Worker declarations (`native_extra`) are separate from observed tool use (`observed_tools`). Missing declarations are labeled `parent_unknown` or `native_unknown`. `input_gaps` counts reviewed units once per label, so counts may overlap. Earlier exports without this column return `null` on rescoring.

For paged CLI tasks, `Brief parts served` and `Review parts served` count distinct parts returned out of the total. A retry starts with fresh brief coverage. A missing part excludes that pair from matched comparisons. If both views are incomplete, `Input gaps` includes both `partial_brief` and `partial_review`. The original exclusion reason remains available. Actual decisions, file matches and usage remain visible. Full coverage shows what the tool returned. It cannot prove what the model understood.

`Applied before choice` means a target changed between review and selection. ShadowGauge records the stated decision, quality and per-file matches without offering another write. Only an exact match of the entire selected proposal verifies the files. Partial matches remain unverified. Both cases stay out of blind preference and adoption comparisons. The flag does not identify who changed the files. A fallback can have a verified file match without a live choice. Identical files cannot identify the author.

On later eligible turns in the same chat, structured editor events or a new verified write can identify a revision or restoration. An exact match to both proposals replaces the earlier file record without crediting either worker. Codex checks use the current turn's local execution headers and matching command IDs. Claude Code checks use completed foreground shell events, including reported test failures. ShadowGauge stores the outcome without the command or its output. Compound commands, background jobs and missing evidence can leave the outcome unknown. One check can cover multiple tasks in the same adopted turn.

Model and token fields depend on the host. A model name reported by a client may describe a configured route. For workers using multiple models, every reported model must differ from the reviewer for a distinct-model comparison. Missing model evidence leaves the group unknown. An API compatibility failure affects delivery statistics and cannot establish implementation quality.

### Native worker model selection

`shadow.handoff.model_selection` compares recorded delegations by their original random assignment. Pinned models are outside this experiment. For eligible VS Code tasks the parent can nominate a suitable built-in model from the live task tool. The hook applies the suggestion on a 50% random draw per task. The default arm keeps the client choice. A missing suggestion leaves the client in control in either arm. For CLI tickets the parent can declare a model from the tool catalog when encouraged.

Read each count with its own denominator. **Suggested** records whether a nomination was supplied where that information was collected. **Requested** counts named choices retained for dispatch, excluding withdrawn choices. **Different** compares the reported native worker with the original parent when both can be identified. A different label does not prove a different backend. Missing evidence, including fields absent from earlier CSV exports, stays unknown. The reviewer overlap groups use the model that rated the proposals when available.

### Delivery and timing

For large CLI edits, the parent can review exact replacements instead of full files. ShadowGauge replays each proposal against the frozen inputs and uses replacements only if they reproduce the full result and reduce the response size. Ambiguous matches fall back to full files. The final check still compares the complete files on disk.

In the shared VS Code sandbox, a missing or ambiguous replacement rejects the entire proposed batch. The worker receives one chance to correct it with a unique match or complete file text. Both workers get the same feedback. It contains the path and edit number without repeating file contents. Extra API calls and usage count toward delivery. Native completion never waits for an API correction.

A resumed CLI worker is timed from its own claim. Recovery delay stays in the end-to-end timeline. Matched worker comparisons require confirmed environment parity and no known extra inputs. Positive API lead means the API finished first, negative means the native worker finished first, and zero means a tie at millisecond resolution. Tasks with missing timestamps stay out of this breakdown.

### Native worker usage

For a completed unified CLI pair, ShadowGauge matches the parent session, worker, submission and returned pair ID against local client records. A summary can accompany the ID. Multiple distinct IDs leave the usage unattributed. When the linked worker transcript shows a successful external tool result before submission, ShadowGauge keeps the original declaration and marks the inputs as different. Tool discovery and denied calls alone do not establish extra input. The choice, usage and file verification remain visible. The usage reader stores counts, model IDs and their sources. It does not copy transcripts, paths or session IDs. Both CSV exports use the same `A usage source` values.

| Source | How to interpret the counts |
| --- | --- |
| `codex_turn` | A completed worker turn. Per-request counts must agree with the cumulative counters. A wait result or an asynchronous completion notification can identify the worker. |
| `claude_messages` | Each response ID counts once, even when several content blocks repeat its usage. The final output count and all input categories are included. |

Cache reads and writes are already included in input. `A host counter` preserves a separate raw Claude Code counter that can cover only the last response. Missing or conflicting usage stays unknown. A successful tool call that supplied extra context before submission can still exclude the pair from matched comparisons even when usage is missing. Worker totals alone cannot establish session savings or billing.

`A reported models` lists distinct model IDs from worker responses when available. `response` identifies evidence from a matched Claude message. `post_tool_use` is a client label and may be a routing alias. A difference between a client label and a response ID alone cannot establish that the parent and native worker used different models.

In `shadow.csv`, `Native redispatched` indicates whether a replacement claimed the task. Offline scoring splits matched usage into `workers.tokens` (no redispatch), `workers.redispatched_tokens` (final worker only) and `workers.unknown_scope_tokens` (missing flag in older exports). Earlier attempts can add cost. Timing and adoption still include these tasks.

CLI worker elapsed times start at pair reservation, including process startup. Candidate request time excludes local processing. For a multi-step worker, the report sums provider calls including a failed final call. Request time and estimated cost each require that measurement on every call. Missing values stay unknown, while a reported zero counts. The reliability table shows how many failed executions contributed to the failed time total. If an alternate Codex worker never claims its ticket, the recovery instruction uses the client default. The original choice still describes intent. A withdrawn request is excluded from model matching. An expired pair with no native result counts as interrupted and has no inferred native duration.

When a CLI reports a worker error, ShadowGauge links the launch to its assignment using the ticket and a session-specific hash of the worker or tool identifier. A known failure replaces the interruption placeholder for that attempt. A failed first attempt followed by a successful retry keeps both records under the same pair ID. Repeated notifications count once. An error with no reliable link stays separate. Recovery time does not measure how long the failed worker ran.

## Missed work

In unified VS Code sessions, `shadow.parent.partial_inputs` counts offline workspace comparisons where a delegation also named an external dependency. The reviewer sees the original parent request, eligible project inputs and the proposals. The external dependency stays outside the snapshot. Only changed files become output targets. A turn with no changes to the captured files launches no such comparison.

These records have `Source=parent` and `Partial inputs=True` in `shadow.csv`. A background preference cannot establish which proposal the parent would have chosen with matching inputs. The original dispatch still contributes to the denominator for delegation coverage. Its offline review adds no live pair, adoption or primary quality win.

Check `shadow.hook_skips` for skipped hook events and refused snapshots. For example, `prepare_sensitive_source` counts calls to `sg_prepare` that stopped at source inspection before dispatch. A retry counts as another event. Several events can belong to one request. An `outside_checkout` event points to a target outside the configured project and linked worktrees. `git_ignored` and `missing_file` identify distinct file access cases. The counters retain no paths or file contents. These events count toward coverage analysis only.
