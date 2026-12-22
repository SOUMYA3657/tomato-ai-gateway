# How Tomato routes a request

Tomato runs three Python processes under one supervisor. One host and one public origin keep the deployment simple. A dedicated writer thread consumes trace events. The refund app runs inside the control service and has only a gateway client. The shared state database is local to the host.

```mermaid
flowchart TD
    User["Browser or SDK"] --> GW["Gateway"]
    GW -->|UI and control calls| CP["Control API"]
    CP --> A["Refund app"]
    A -->|Bearer key| GW
    CP --> Store[("State and jobs")]
    Store --> E["Eval worker"]
    E -->|Pinned model| GW
    GW --> Store
    GW --> G["Groq"]
    GW --> O["OpenAI"]
    GW -->|put_nowait| Q["Trace queue"]
    Q --> W["Batch writer"]
    W --> T[("Trace store")]
    CP --> T
```

## Ownership and code map

| Path | Responsibility |
|---|---|
| `run.py` | Validates configuration, initializes the database, starts and stops children. A failed child exits the service so its host can restart it |
| `app/config.py` | Reads environment, isolates mock and live state, calculates prices, derives internal keys |
| `app/gateway.py` | Public HTTP entry, limits, request lifecycle, SSE, shadowing and fixed loopback proxy |
| `app/upstream.py` | Provider payloads, stream parsing, route ordering, retry and breaker |
| `app/guards.py` | Redaction, blocked topics, template binding and schema validation |
| `app/cache.py` | ONNX encoding, eligibility, namespace and cosine matching |
| `app/store.py` | Schema, seed data, key hashes, transactions, reservations and heartbeat |
| `app/telemetry.py` | Queue, writer, percentiles and hourly grouping |
| `app/control.py` | Trial hooks, admin API, public reports, static assets, prompt promotion, job submission |
| `app/worker.py` | Background consumer, version × model evaluation and score storage |
| `app/agent.py` | Mock order tools, argument checks, idempotent decision and model summary |
| `app/mcp_api.py` | Read-only MCP tool over recorded spend |
| `app/simulator.py` | Deterministic test outputs and chunk formatting. Validated schema replies reuse its formatter only |
| `web/` | Accessible HTML controls, responsive CSS and browser-side API client |
| `scripts/` | Configuration, model download, disk check, container launch, acceptance, browser, MCP and load checks |
| `tests/` | Temporary servers, HTTP fixture, end-to-end and failure tests |
| `.github/workflows/ci.yml` | Clean setup, tests, JS syntax check, load run and image build |
| `Dockerfile`, `compose.yaml`, `render.yaml` | One image, local named volume, hosted persistent disk |

## Hot path

1. Create an opaque request ID. Resolve the bearer key by SHA-256 digest and check the active flag. Only a suffix is shown for manual key management.
2. Apply a rolling 60-second deque per key. Validate a bounded text request. Resolve the route override and live prompt, bind its variables, check topics and redact the outbound body. Only route labels consisting of letters, underscores and hyphens are accepted.
3. Rank providers. A known provider alias or model ID sets the first choice. Every unknown name follows policy. The optional B arm reverses the order for a sample of unpinned requests.
4. Search the team cache for eligible requests. A hit issues a fresh completion ID with zero new provider usage. RPM still applies. A miss proceeds to a short reservation transaction.
5. Try the selected provider. For a native stream, read the first upstream event before returning HTTP 200. A detached task drains the rest, forwards deltas and settles usage even if the downstream client disconnects. It is bounded by the configured time and output length. After any output is committed, interruption becomes an SSE error and a failed trace. Replaying a tool call at that point could duplicate an action.
6. For a nonstreamed call, settle actual usage and check the schema before sending the final reply. Structured streaming buffers, validates and then emits chunks. This trades time to first token for a valid result.
7. Hand metadata to `put_nowait`. The writer collects up to 128 traces with a 10 ms batching window before writing to its own database. The request does not wait for trace serialization, trace writes, optional shadow inference or evaluation jobs.

### Concurrent writes and stream delivery

The gateway schedules up to 64 ready ledger operations per event-loop turn. Each group uses one SQLite transaction with no network call or await inside it. Statements run in order, so a later hold sees earlier ones. Waiters resume only after commit. If a statement fails, the group rolls back and all waiters receive the error. A cancelled request releases any committed hold before dispatch. A reported usage receipt remains billable if its waiter is cancelled.

Within a transaction, the first reservation for a team reads its remaining budget and tokens. Later reservations subtract accepted holds from those balances. The platform balance is also computed once and reduced in order. A settlement invalidates the affected team and platform balances, so the next hold reads the updated ledger. No balance survives the transaction.

The Windows gateway, load client and provider fixture use a selector event loop with high-resolution deadlines. On Windows build 19041 or later, the loop requests a 1 ms timer period while running and releases it on exit. This may increase power usage. Earlier Windows builds skip the request to avoid changing the global timer period. See [Microsoft's timer guidance](https://learn.microsoft.com/en-us/windows/win32/api/timeapi/nf-timeapi-timebeginperiod). The selector's 512-socket limit includes inbound, provider and control connections. Reassess that limit before increasing concurrency. Linux retains Uvicorn's automatic server loop selection.

Incoming SSE data is parsed from available byte blocks, retaining partial lines up to 128 KiB. A separate pump drains provider usage after the client disconnects. The response ends on the DONE frame.

## Routing, availability and accounting

- **Cheapest** compares estimated price using request length and the output allowance. **Fastest** uses an exponentially weighted moving average with 20% weight on each successful observation, seeded at 400 ms for Groq and 900 ms for OpenAI. It measures first event for streams and completion for ordinary calls. **Quality** explicitly prefers OpenAI. This is an operator choice, not a benchmark ranking.
- **Retry** handles 408, 429, 5xx, connection errors, timeouts and malformed first responses. One retry follows an 80–140 ms randomized backoff. Invalid credentials or unavailable models can fall back immediately. A 400 is surfaced to the caller. There are two attempts per provider at most. One configured timeout applies per attempt.
- **Circuit breaker** counts exhausted provider visits, not each attempt. Three failures open the circuit for 20 seconds. After that a single probe is admitted. Success resets the counter. Failure reopens the circuit. A request-scoped chaos skip bypasses the cache and does not poison global health.
- **Budget** uses integer billionths of a rupee in the ledger. A `BEGIN IMMEDIATE` transaction checks remaining team tokens, INR and platform INR after subtracting outstanding holds. Reserve a conservative serialized byte allowance plus framing and maximum completion tokens, at the more expensive candidate rate. Release and settle in one transaction per completed generation. Repair and shadow are separately authorized and charged. A small remaining balance can be rejected even when an eventual short answer would have fit.
- **Settlement** uses upstream prompt, completion and total counts, including cached input when reported. For rates per million tokens, cost in INR equals `FX × ((input − cached) × input_rate + cached × cached_rate + output × output_rate) / 1,000,000`. A ₹85/USD example with 17 input and 7 output tokens at $0.75/$4.50 costs ₹0.00376125. The application never substitutes an estimated provider token count for missing usage. An upstream failure after billing but before usage arrives can undercount. On restart outstanding holds are released, so reconcile provider invoices. Per-call prices exclude tax, negotiated discounts and special tiers.

## Cache correctness

MiniLM produces a token embedding matrix. Mean pooling over the unpadded sequence followed by L2 normalization gives one vector. The inner product of normalized vectors is cosine similarity. The model runs in a thread. The index scans at most 1,500 entries and evicts the least recently used entry.

Tenant ID, policy, route, provider order, live prompt version, TTL, output settings and a conservative question signature must agree. The signature permits a limited set of wording variations while retaining subjects and negation. Similarity must then clear the team's threshold. Default 0.91 and 600 seconds are starting values. Identifiers, digits, common personalized or time-sensitive phrases, redacted input, tools, conversation history, positive temperature, streams, evals, schema calls, A/B and chaos bypass reuse. A fallback result is never inserted. The cache favors misses and remains heuristic. Disable it with TTL zero or `Cache-Control: no-cache` for sensitive or changing facts. Test any threshold change on labeled safe and unsafe pairs.

## Privacy and correctness

PII patterns cover common Indian or grouped phone numbers, email, Aadhaar, PAN, Unicode digits and selected Hindi honorific/name constructions. The denylist uses normalized substring matching. Both are deterministic filters with false positives and blind spots. Original prompts, completions, credentials and provider error bodies stay out of trace events. The prompt registry and eval datasets deliberately persist sanitized admin content. Never put secrets there. A caller can see its own generated answer. Arbitrary output PII is not guaranteed to be removed.

Schema calls inject a system instruction and validate locally against a bounded subset of Draft 2020-12. Remote references, regex keywords and simultaneous tools are rejected. A single repair attempt receives the scrubbed invalid answer. Another failure returns 422. Invalid generations still incur cost.

## Jobs, experiments and refunds

Queued jobs snapshot cases, two templates and configured provider/model pairs. The worker pins each model and uses the same gateway with caching, fallback and shadow traffic disabled. A changed model configuration or a mismatched provider counts as an error. Provider-side changes behind an unchanged model alias remain possible. Accuracy is case-insensitive exact match after trimming. Errors count against accuracy. The report includes case counts, errors, mean latency, spend and clickable request IDs. A crash marks running jobs interrupted to avoid silent duplicate billing. Promotion changes the live flag atomically.

A/B is randomized per request. It reports latency, errors and cost by arm. Shadowing samples plain, unredacted, nonstreamed misses, copies them to the other model under the same quota, and records parent ID and exact-text agreement. Exact agreement measures consistency, not factual correctness. Use only one experiment at a time.

The refund app permits exactly one expected tool per tool turn. The database accepts a refund only when `status='delivered' AND days<=7 AND refunded=0`. The amount comes from the stored order. The third turn summarizes the authoritative tool result. A failed summary cannot roll back an already processed refund. Retrying is safe because the write is conditional.

## Settlement and delivery details

The request ledger rounds each generation to the nearest billionth of a rupee using Python round (ties to even). Trace and dashboard amounts use decimal rupees for display. A response with valid usage but missing choices is settled once and rejected with 502. Without usable counts the remaining hold is released, the failure is recorded and the invoice needs reconciliation. Streaming sends available events immediately and joins up to 16 already queued SSE frames per write. Each frame retains its delimiter.

## What breaks first at 10× traffic?

Start by measuring provider 429s and time to first token, SQLite write wait, embedding latency, queue depth, dropped traces and process memory. One busy writer can hold up the event loop. Rate windows and breakers are local. The dashboard scans up to 20,000 recent events. In-memory queues lose pending entries on a hard crash.

For sustained load, move durable state and atomic reservations to PostgreSQL, key windows and distributed breaker coordination to Redis, vector candidates to a filtered pgvector index, and telemetry to a durable stream with idempotent consumers. Bound stream buffers and use backpressure. Add a separate trace warehouse and hourly aggregates when measurements justify them. Scale the gateway only after moving shared policies and quotas out of process. Keep refunds conditional and add an outbox and provider idempotency keys before connecting a real payment system.
