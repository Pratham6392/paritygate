# Messages API contract

Both `v1_python` and `v2_rust` implement exactly this. Constants live in
`v1_python/contract.py` and `v2_rust/src/contract.rs` and must stay identical.

## `POST /v1/messages`

```json
{
  "model": "pg-small | pg-large",          // optional, default pg-small
  "system": "string",                      // optional
  "messages": [{"role": "user|assistant", "content": "string"}],   // required, 1..64, last is user
  "max_tokens": 1..4096,                   // optional integer, default 512
  "temperature": 0.0..2.0,                 // optional number, default 1.0 (always a float)
  "thinking_mode": false,                  // optional boolean
  "prompt_caching": false,                 // optional boolean
  "tools": ["web_search", "calculator"],   // optional, unique, known names
  "metadata": {"user_id": "1..128 chars"}  // optional
}
```

### Stage 1 — validate (first failure wins, in this order)

| # | Check | code | field |
|---|---|---|---|
| 1 | body > 262144 bytes | `payload_too_large` (HTTP 413) | `$` |
| 2 | not strict UTF-8 JSON (NaN/Infinity, overflow, lone surrogate, depth > 64) | `invalid_json` | `$` |
| 3 | not an object | `invalid_type` | `$` |
| 4 | unknown top-level field (alphabetically first) | `unknown_field` | name |
| 5 | `model` not a string / unknown | `invalid_type` / `unknown_model` | `model` |
| 6 | `system` not a string | `invalid_type` | `system` |
| 7 | `messages`: missing, not array, empty, > 64 | `missing_field`, `invalid_type`, `empty_messages`, `too_many_messages` | `messages` |
| 8 | each message: not object, unknown field, missing/invalid role, missing/non-string/blank/too-long content | `invalid_type`, `unknown_field`, `missing_field`, `invalid_role`, `empty_content`, `content_too_long` | `messages[i].…` |
| 9 | last message not `user` | `last_message_not_user` | `messages` |
| 10 | `max_tokens` not integer (booleans are not integers) / out of range | `invalid_type` / `out_of_range` | `max_tokens` |
| 11 | `temperature` not number / out of range | `invalid_type` / `out_of_range` | `temperature` |
| 12 | `thinking_mode`, `prompt_caching` not boolean | `invalid_type` | name |
| 13 | `tools` not array, item not string, unknown, duplicate | `invalid_type`, `unknown_tool`, `duplicate_tool` | `tools[i]` |
| 14 | `metadata` not object, unknown field, `user_id` not string / wrong length | `invalid_type`, `unknown_field`, `out_of_range` | `metadata.…` |

"Blank" uses Python's `str.strip()` whitespace (includes U+001C–U+001F). Lengths
are code points. Error body:
`{"type":"error","error":{"type":"invalid_request_error","code","field","message"}}`.
Message texts are part of the contract (compared in the `response` stage).

### Stage 2 — settings

- Defaults: model `pg-small`, max_tokens 512, temperature 1.0, user_id `anonymous`.
- **Quirk:** `thinking_mode && max_tokens < 100` → `max_tokens = 150`, silently.
- Tools keep request order. `calculator` has a static description. **`web_search` is
  fetched from `GET /internal/tool-config` on every request** (only when requested).
  Fetch failure → 502 `tool_config_unavailable`; missing description → 502 `tool_config_invalid`.

### Stage 3 — prompt_build

Lines joined with `\n`:

```
<system>{system}</system>                 if system present; **quirk:** rstrip() only when prompt_caching
<tools>                                   if any tools
- {name}: {description}
</tools>
<instructions>Think step by step inside <thinking> tags before answering.</instructions>   if thinking_mode
<turn role="{role}">{content}</turn>      per message
<turn role="assistant">
```

`input_tokens = ceil(code_points(prompt) / 4)`.

### LLM call

`POST {upstream}/v1/complete {"model","prompt","max_tokens","thinking","tools":[names]}` →
`{"chunks": [str]}`, joined with no separator. Failures → 502 `llm_unavailable` / `llm_bad_response`.

### Stage 4 — output_parse

- `thinking`: first `<thinking>(.*?)</thinking>` (dot matches newline), stripped. An open tag
  without a close → `null` + warning `unclosed_thinking`.
- `tool_calls`: every `<tool_call>(.*?)</tool_call>` body, parsed as strict JSON object with
  string `name` and object `arguments`; otherwise warning `malformed_tool_call`. Names not in
  the request's tools → warning `unrequested_tool_call`. Warnings are in encounter order.
- **Quirk:** `arguments` is re-serialized as `json.dumps(arguments, separators=(",", ":"))`:
  ASCII-only (`\uXXXX`, surrogate pairs above U+FFFF, DEL escaped), Python float `repr`,
  insertion key order.
- `text`: reply with thinking and tool_call blocks removed, then stripped.
- `output_tokens = ceil(code_points(reply) / 4)`.
- **Quirk:** `cost_microdollars = round_half_even(input × in_price + output × out_price)`.
  Prices per token: pg-small 1.5 / 7.5, pg-large 4.5 / 22.5.

### Response (200)

```json
{"id": "msg_{request_id}", "type": "message", "model": "...",
 "content": [{"type": "text", "text": "..."}], "thinking": "...|null",
 "tool_calls": [{"name": "...", "arguments": "<json text>"}], "warnings": ["..."],
 "usage": {"input_tokens": 0, "output_tokens": 0, "cost_microdollars": 0}}
```

## Internal protocol (proxy ↔ services)

- `x-request-id`: `^[A-Za-z0-9_-]{1,64}$`, otherwise a random id is minted.
- `x-paritygate-debug: 1`: the response gains `"paritygate": {"checkpoints": {...}, "llm_reply": "..."}`.
  The proxy always sets it and strips it before replying; client-sent values are never forwarded.
- `POST /internal/replay` body `{"request_id", "raw_request_b64", "llm_reply": str|null}` →
  `{"status", "body", "checkpoints"}`. Never calls the LLM, never bills. Bad envelope → 422.
- Checkpoints: `validate` `{ok, message_count, tool_count}` or `{ok:false, code, field}`;
  `settings` (all resolved settings); `prompt_build` `{prompt, input_tokens}`;
  `output_parse` `{text, thinking, tool_calls, warnings, output_tokens, cost_microdollars}`.
