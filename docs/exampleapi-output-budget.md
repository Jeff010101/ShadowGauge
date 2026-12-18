# ExampleAPI output budget and incomplete code proposals

On December 18, 2026, two multi-file coding requests to `exampleapi/code` ended at exactly 4,096 completion tokens with `finish_reason=length`. Both reported `claude-sonnet-5-5`. ShadowGauge excluded the incomplete candidates from scoring. The main agent adopted the native implementations.

For the three-file request we verified the frozen brief and source snapshot by SHA-256 and replayed the same messages with `max_tokens=8192`. The response contained all three files as valid JSON with syntactically valid Python. The replay did not change the original evaluation.

| Request | Input tokens | Output when omitted | Output with 8,192 requested |
|---|---:|---:|---:|
| Two-file code change | 2,393 | 4,096 · length | No replay |
| Three-file code change | 2,812 | 4,096 · length | 4,513 · stop |
| Synthetic 650-line fixture | 127 | 4,096 · length | 5,938 · stop |
| Synthetic 560-line fixture | 127 | 4,096 · length | 5,154 · stop |

## Reproduce with synthetic data

Send this JSON to the configured ExampleAPI `POST /v1/chat/completions` endpoint. Repeat with the top-level field `"max_tokens": 8192`. For the second pair, replace both occurrences of `650` with `560`. Each pair should use identical messages. Record the resolved model, finish reason, output token count and last line. All four synthetic requests returned HTTP 200 and reported the same model as the coding requests.

```json
{
  "model": "exampleapi/code",
  "stream": false,
  "messages": [
    {"role": "system", "content": "Output the requested test data verbatim."},
    {"role": "user", "content": "Generate a deterministic plain-text Python test fixture. Write exactly 650 lines. Each line must use this pattern: item_0001 = 1. Continue with item_0002 = 2 and so on through item_0650 = 650. Write every line explicitly. No loops, abbreviations, markdown, comments, or extra text."}
  ]
}
```

## Checking the route limit

On the same day, the authenticated `GET /v1/models` entry for `exampleapi/code` listed `max_output_tokens=65536` and `context_window=1000000`. The first value applies to generated output. We sent it as `max_tokens`. The 8-line and 1,130-line variants of the synthetic prompt above finished with `stop` at 73 and 10,398 tokens respectively. The longer one took 49.1 seconds.

We also tested automatic lookup through the ShadowGauge request and collection code, outside the IDE. The input was a 2,200-line Python fixture using the same numbering pattern, with a final newline. We asked the worker to return the entire file verbatim in the usual JSON envelope. The resolved model was `claude-sonnet-5-5`. The decoded file matched byte for byte. The call used 25,591 input tokens and 25,546 output tokens in 119.4 seconds, beyond the former 90-second local timeout ceiling.

These observations show that 4,096 was not a hard route limit. They do not establish which service layer selects the default or whether it is intentional. A route's advertised output limit can also exceed what a particular request can use.

## Questions for the ExampleAPI team

Is the observed 4,096-token default intentional for this route? Which layer sets the effective budget when the client omits the field? Please confirm the recommended output budget for multi-file code generation. The results above apply to the tested route and model. Server-side traces are needed to locate the default.

In ShadowGauge, `--max-output-tokens auto` requests the selected ExampleAPI route's advertised limit. If discovery fails, the request omits the field and records `catalog_unavailable`. The existing `--max-output-tokens 0` option always omits it. See the [user guide](user-guide.md#排查候选输出截断).
