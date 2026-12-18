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

## Questions for the ExampleAPI team

Is the observed 4,096-token default intentional for this route? Which layer sets the effective budget when the client omits the field? Please confirm the recommended output budget for multi-file code generation. The results above apply to the tested route and model. Server-side traces are needed to locate the default.

In ShadowGauge, `--max-output-tokens 0` omits the field. An explicit budget can help with long proposals and may increase cost or latency. See the [user guide](user-guide.md#排查候选输出截断).
