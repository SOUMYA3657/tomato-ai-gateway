# API field guide

Use the site origin as the submission URL. Point an OpenAI chat client at the origin plus `/v1`. This implementation supports text messages, a single choice, native function calls, SSE and selected generation controls. Image input, audio, multiple choices, arbitrary extensions and the Responses API are outside scope. Unsupported top-level extras may be ignored. Input size is limited to 64 KiB, 64 messages and up to 4,096 completion tokens per generation.

## Exact judge hooks

With `ENABLE_EVAL_HOOKS=true` the following requests need no admin credentials.

| Request | Result |
|---|---|
| `POST /api/eval/team` with no body, `{}` or `{"rpm":30,"budget_inr":10,"blocked_topics":["gambling"]}` | `{"api_key":"tm_..."}` |
| `GET /api/eval/providers` | `{"providers":["groq","openai"]}` |
| `POST /v1/chat/completions` with `Authorization: Bearer tm_...` and `X-Tomato-Chaos: fail-provider=groq` | A healthy alternative handles the request |

The default trial has 60 RPM, ₹10 and 100,000 tokens. Optional `token_budget` is supported. When hooks are off both judge paths return 404 and chaos is ignored. Any unknown `model` including `auto` uses the team's policy.

## Try it in PowerShell

```powershell
$base = "http://127.0.0.1:8000"
Invoke-RestMethod "$base/api/eval/providers"
$trial = Invoke-RestMethod -Method Post -Uri "$base/api/eval/team" -ContentType "application/json" -Body '{"rpm":10,"budget_inr":10,"blocked_topics":["gambling"]}'
$headers = @{Authorization="Bearer $($trial.api_key)"}
$body = '{"model":"auto","messages":[{"role":"user","content":"What is the capital of France?"}]}'
$response = Invoke-WebRequest -UseBasicParsing -Uri "$base/v1/chat/completions" -Method Post -Headers $headers -ContentType "application/json" -Body $body
$response.Content
$response.Headers
$headers["X-Tomato-Chaos"] = "fail-provider=groq"
Invoke-RestMethod "$base/v1/chat/completions" -Method Post -Headers $headers -ContentType "application/json" -Body $body
```

## Streaming through the OpenAI Python SDK

Install the optional `openai` package in an isolated environment. Run the example with a running server. Trial keys are sensitive. Don't commit the key.

```python
import httpx
from openai import OpenAI
origin = "http://127.0.0.1:8000"
key = httpx.post(origin + "/api/eval/team", json={}).raise_for_status().json()["api_key"]
client = OpenAI(base_url=origin + "/v1", api_key=key, max_retries=0)
stream = client.chat.completions.create(
    model="auto",
    messages=[{"role":"user","content":"What is semantic caching?"}],
    stream=True, stream_options={"include_usage":True},
)
for chunk in stream:
    if chunk.choices:
        print(chunk.choices[0].delta.content or "", end="", flush=True)
    if chunk.usage:
        print(chunk.usage.total_tokens)
```

`data: [DONE]` terminates a stream. Request usage explicitly. An SSE error after HTTP 200 signals an incomplete generation. Discard partial tool arguments. A trace can have HTTP-equivalent status 502 even after an initial SSE 200.

## Additional chat bodies

Submit each JSON body to `POST /v1/chat/completions` with the team bearer header.

Use a function tool. The caller validates and executes the returned tool, appends the assistant message and a tool message with matching `tool_call_id`, then calls chat again. See `app/agent.py`.

```json
{"model":"auto","route":"refund","messages":[{"role":"user","content":"Look up order T101"}],"tools":[{"type":"function","function":{"name":"lookup_order","description":"Look up a mock order","parameters":{"type":"object","properties":{"order_id":{"type":"string"}},"required":["order_id"],"additionalProperties":false}}}],"tool_choice":"required"}
```

Use a schema. The simulator deliberately produces a malformed first reply here, followed by a valid correction. A live provider may succeed immediately.

```json
{"model":"auto","messages":[{"role":"user","content":"Return JSON with ok set to true."}],"response_format":{"type":"json_schema","json_schema":{"name":"check","schema":{"type":"object","properties":{"ok":{"type":"boolean"}},"required":["ok"],"additionalProperties":false}}}}
```

Resolve the currently promoted prompt. The prompt extension replaces `messages`.

```json
{"model":"auto","prompt":{"name":"triage","variables":{"issue":"Half the items were missing."}}}
```

Inspect `X-Request-Id`, `X-Tomato-Provider`, `X-Tomato-Cache`, `X-Tomato-Fallback` and `X-Tomato-Repair`. Nonstreamed calls also report `X-Tomato-Cost-INR`. During schema repair the final completion contains final-generation usage. The trace and cost header account for both generations.

| Code | Interpretation |
|---|---|
| 400, 413 | Invalid request or oversized input |
| 401 | Missing, unknown or revoked key |
| 403 | Topic policy |
| 422 | Invalid configuration or output failed a second validation |
| 429 | `rpm_exceeded`, `token_budget_exceeded`, `budget_inr_exceeded` or `platform_budget_exceeded` |
| 503 | No eligible provider returned a usable start, or the control service is unavailable |

## Control operations

Use `Authorization: Bearer <ADMIN_TOKEN>` on `/api/admin` endpoints. Never put this token in a URL. Settings updates are full replacements.

| Operation | Body or result |
|---|---|
| `GET /api/admin` | Teams, redacted key suffixes, templates, cases, jobs, global cap |
| `POST /api/admin/teams` or `PUT /api/admin/teams/{id}` | Team settings below. POST also returns one key |
| `POST /api/admin/keys/{id}` and `DELETE /api/admin/keys/{id}/{suffix}` | Issue or revoke a team key |
| `POST /api/admin/prompts` | `{"name":"triage","template":"Classify {{issue}} as TRACK or REFUND."}` |
| `POST /api/admin/prompts/triage/2` | Promote version 2. Repeat with 1 for rollback |
| `POST /api/admin/datasets` | `{"name":"tiny","cases":[{"variables":{"issue":"Where is it?"},"expected":"TRACK"}]}` |
| `POST /api/admin/runs` | `{"name":"triage","a":1,"b":2,"dataset":"support"}` |
| `POST /api/admin/reset` | Reset all synthetic refund flags |

```json
{"name":"Support","rpm":60,"budget_inr":25,"token_budget":100000,"blocked_topics":["gambling"],"policy":"cheapest","routes":{"refund":"quality","chat":"fastest"},"threshold":0.91,"ttl":600,"ab":0,"shadow":0}
```

Names of prompts, datasets and routes use letters, hyphen or underscore. `ab` and `shadow` each accept 0–100 percent, with only one active. Admin controls need a trusted operator. Never hand a judge unrestricted administrator credentials.

## Public reports and MCP

- `GET /healthz` exposes process readiness, configured models, mode, breaker state and trace queue counters. It performs no paid probe.
- `GET /api/metrics` returns 24-hour totals, groups and the latest 80 trace events. `?period=yesterday` selects the previous IST day. `GET /api/runs` exposes recent score rows. Open a refund or evaluation request ID to inspect its metadata through `GET /api/traces/{rid}`. A trace can briefly return 404 while the writer processes the queue.
- `GET /api/orders` and `POST /api/refund/T101` use synthetic records and the internal refund team's limits.
- `POST /mcp` supports stateless MCP JSON responses using protocol 2025-06-18. Connect a non-browser Streamable HTTP client to `https://YOUR-HOST/mcp`. Methods include `initialize`, `ping`, `tools/list` and `tools/call`. Call `top_spender_yesterday` with empty arguments. The tool returns a masked team label and spend or a null team for an empty day. It rejects requests with browser Origin headers. Verify with `python -m scripts.mcp_check https://YOUR-HOST/mcp` after installing the optional MCP SDK.
