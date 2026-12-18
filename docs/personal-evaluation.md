# Reading a comparison

[Overview](../README.md) · [User guide](user-guide.md) · [Session experiments](context-offload.md)

Run `python -I ShadowGauge.pyz report vscode ../my-project --days 30`. Open the printed HTML file. Use `shadow.csv` beside it for unified comparisons, and `pairs.csv` for the explicit MCP workflow. Regenerating reports reads the local database. Use column names when importing CSV files. Older exports used different headers.

## Follow a task

In unified mode **A** is the native subagent and **B** is the candidate API. Each receives the same task, initial files and virtual tools. Neither worker writes to the project. The parent integrates the result. Equal visible inputs cannot rule out hidden client context or differences in how services route requests.

| Delivery | What happened | How to count it |
| --- | --- | --- |
| `review` | Both proposals were ready at native delivery. The parent saw X and Y in randomized order. | A live opportunity to choose. |
| `native` | A was usable and B was unavailable at delivery. | A fallback. A later background verdict is separate. |
| `recover` | Only B was usable at delivery. | A recovery, with no head-to-head preference. |
| `continue` or `stale` | Neither proposal could be offered or the initial state could no longer be verified. | Inspect the failure or scope change. |

Ordinary subagents may have additional tools. Their background evaluations, direct parent edits and replays are separate from live reviews. A background judge can assess two completed answers but cannot say what the parent would have chosen.

## Separate four observations

The parent assesses each proposal against the request before choosing. ShadowGauge maps the anonymous labels back to A and B. Look at these fields together in `shadow.csv`.

| Column | Meaning |
| --- | --- |
| `Acceptable` | Which proposals independently met the requirements as submitted. Values include `a`, `b`, `both`, `neither` and `unknown`. |
| `Quality` | Which was stronger overall. Values include `a`, `b`, `equal` and `unknown`. |
| `Parent choice` | What the parent said it used. Values include `a`, `b`, `mix`, `tie` and `reject`. |
| `Readback` | Whether the complete set of files matched A or B at the checkpoint. `same` means both match, `unchanged` means no change and `unmatched` means neither proposal matches. |

For example, `both / equal / a / a` means both solutions were acceptable, the parent saw no material quality difference, chose Native and applied it. B was usable. A was adopted. Neither earned a quality win.

The parent sends a short Markdown reference in its answer. It may be visible in raw chat history. Missing or ambiguous assessments stay unknown. Older choice-only records do not acquire ratings. Read-only answers have no file adoption. Edits require one unique, complete match across the original scope after normalizing line endings. A match says nothing about later revisions or user satisfaction.

## Compare like with like

In `status`, `shadow.handoff.ratings` counts live reviews with matching execution conditions. The `all` group includes reviews with unknown model identity. The other groups compare the parent model with both workers, including reported candidate routes.

- `different` means the parent differs from both workers. Start here for the primary comparison.
- `same` means the parent matches at least one worker. Keep these observations to study usability and choice when models overlap.
- `unknown` means available model IDs cannot establish the relationship.

The CSV keeps the dispatch model in `Main model` and the model recorded on the parent's decision in `Review model`. `Model group` uses the latter when available, otherwise the dispatch model. Filter out missing review models if you need confirmed reviewer identity. `B reported models` lists distinct routes observed across calls. `Verified` flags a unique file match, including for a single delivery. Filter on `Delivery` and `Env match` before counting competitive adoption.

Use `acceptable` to estimate how often B was usable. Divide `both + b` by `both + a + b + neither`. Report missing assessments and sample size alongside the rate. For a preference check, `choices_when_both_equal` counts choices only when both were acceptable and quality was explicitly equal. Compare groups and inspect `Shown first`, task mix, model IDs and delivery time before attributing a difference to model preference. Faster candidates have more opportunities to enter live review.

`shadow.handoff.adopted` counts verified edit matches in comparable reviews. `primary_adopted` further requires a distinct parent model. `shadow.handoff.edit_checks` summarizes cross-tests for reviewed edits with matching conditions. `A tests` and `B tests` show each implementation against the available Python suites. Identical suites run once. A pass on both sides is useful evidence of functional agreement. It cannot determine overall quality. Syntax-only checks and unavailable tests count as incomplete.

Use `Full ID` to join records and `Replay source ID` to link retries. Keep failures and late results in reliability and latency totals. Token counts depend on client and service reporting. Missing usage is unknown. Running both workers adds cost. Use the [session experiment](context-offload.md) to assess savings.

## Failure labels

| Signal | Interpretation |
| --- | --- |
| `output_limit` or `incomplete` | The service stopped before a usable completion. Check the requested budget and service limits. |
| `invalid` | The response could not be parsed. Inspect `A Format error` or `B Format error` for `non_json`, `invalid_json` or `wrong_type` when available. |
| `invalid_action` | The proposed action failed validation, for example a write outside the snapshot. |
| `read_only_text` in a recovered format column | An explicitly read-only task returned ordinary prose. Only advice was recovered. |
| `http_…` or a timeout | Check the endpoint, credentials, availability and time budget. |

To retry a retained, eligible unit, replace `FULL_ID` in `python -I ShadowGauge.pyz replay vscode ../my-project FULL_ID`. This sends another request using the current installation, consumes tokens and leaves project files untouched. Inputs expire after 24 hours. Replay results do not change the original evaluation.

## Explicit pairs and artifacts

For `--paired`, inspect `pairs.csv` for input equivalence, decision and confirmation. Keep unverified edits separate. For generated files, the parent reviews generator code, renders both proposals only when safe and authorized, inspects the actual outputs and confirms the chosen files. A generator that looks plausible is insufficient evidence of a successful render.
