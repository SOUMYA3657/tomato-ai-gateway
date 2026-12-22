# Tomato AI Platform

One OpenAI-compatible text chat endpoint for product teams, with routing, INR spend controls, redaction and a refund agent. A browser console shows why each request took its route and how much it cost. The live adapter targets OpenAI and Groq. The local simulator is clearly labelled and cannot take over a failing live call.

[Architecture](ARCHITECTURE.md) · [API examples](docs/API.md) · [Deployment and recovery](docs/DEPLOY.md) · [Windows benchmark data](docs/benchmark-windows.json)

## Run locally

Use 64-bit Python 3.12. On Windows, double-click `start.cmd` or run the commands below in PowerShell in this folder. The first setup downloads dependencies and about 24 MB of pinned, checksum-verified MiniLM assets. Subsequent inference runs locally for embeddings.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m scripts.configure
.\.venv\Scripts\python.exe -m scripts.download
.\.venv\Scripts\python.exe run.py
```

On macOS or Linux use the following commands.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m scripts.configure
python -m scripts.download
python run.py
```

Open [the dashboard](http://127.0.0.1:8000). A green status means the processes are ready. Check the mode separately. Use the random `ADMIN_TOKEN` from your own `.env` for admin access. A team API key works only for gateway calls. The configure command preserves any existing file.

Docker users can run `python -m scripts.configure` followed by `docker compose up --build`. Docker downloads the embedding model at build time. Local Compose binds to loopback and uses a named volume.

### Two-minute tour

1. Click **Run demo** on Overview. Inspect the three rows for a first request, paraphrase and forced outage. A live run consumes provider credits.
2. In **Playground**, use the trial key loaded by the demo or generate one. Select a model, turn on SSE, send a short message and inspect the route. Disable streaming to test the cache.
3. In **Refund agent**, request T101 twice. The second attempt cannot refund it again. Try T102 (too old) and T103 (in transit). Follow the three IDs in **Traces**.
4. Unlock admin access. In **Prompts & evals**, run `triage` v1 versus v2 with `support`. Refresh after the job completes. Compare four rows, inspect errors, then promote a version. The seeded run makes 16 model requests.
5. In **Teams & keys**, create a team, set a route override, issue or revoke a key and adjust quotas. Try B traffic or shadow traffic separately. Check **Traces** for the comparison.

### Live mode

Set `MODE=live`, supply both `OPENAI_API_KEY` and `GROQ_API_KEY` through your host's secret settings, and check the current model IDs, rates and FX. Keep `ENABLE_EVAL_HOOKS=true` during authorized evaluation. A live startup fails if either key is missing. Test each provider individually because a working fallback can hide a bad key. See [deployment](docs/DEPLOY.md) before exposing the trial hooks.

## Evidence and scope

| Requirement | Implementation | How to verify |
|---|---|---|
| M1 | Bearer keys, text chat, streamed deltas, function tools, two provider adapters | `scripts/verify.py` checks both providers and rejects silent substitution |
| M2 | Named route overrides, price, speed, quality, one retry, fallback, circuit breaker | Force an outage, then inspect attempts. See `tests/test_resilience.py` |
| M3 | Per-key rolling RPM, atomic lifetime token and INR reservations, provider usage settlement | Zero-budget and concurrent reservation tests |
| M4 | Local MiniLM cosine search, tenant and intent checks, TTL, threshold, eligible hit rate | Cross-team, negation, paraphrase and expiry tests |
| M5 | Recursive PII filtering, topic rules, JSON Schema check and one repair | Guardrail and repair tests include invalid second output |
| M6 | Stored versions, variable binding, datasets, pinned 2×2 comparison, immediate promotion | Queue a comparison and call the registry through chat |
| M7 | Bounded trace queue, separate SQLite writer, dashboard and attempts | Select a row, inspect p50/p95, error rate, tokens and team spend |
| M8 | Two allowlisted tools, conditional order update, three gateway calls | Test T101, T102 and T103 |
| G1–G3 | Admin console, load driver, sampled shadow comparison | View the experiment table and rerun the benchmark |
| Extras | A/B, a read-only MCP spend tool, Hindi PII patterns | See [API examples](docs/API.md) |

### Verification

Run from the repository root using the activated virtual environment. On Windows, replace `python` with `.\.venv\Scripts\python.exe` when the environment is inactive.

```bash
python -m unittest discover -v
python -m scripts.load
# Requires a running simulator
python -m scripts.verify http://127.0.0.1:8000
# Requires a deployed live instance and incurs API usage
python -m scripts.verify https://YOUR-HOST --live
```

The 22 December 2026 checks passed all 40 automated tests on Windows and Docker Linux with Python 3.12. The Windows launcher, mock acceptance, Chrome at desktop and phone widths, OpenAI SDK and MCP SDK checks also passed. An isolated Compose restart retained the trial key and a refund decision. These tests used mock inference. Real provider accounts and a hosted HTTPS deployment remain unverified.

Optional checks run against disposable local instances. Install the clients with `python -m pip install -r requirements-checks.txt`. Use `python -m playwright install chromium` or point `CHROMIUM` to an installed executable.

```powershell
.\.venv\Scripts\python.exe -m scripts.sdk_check
.\.venv\Scripts\python.exe -m scripts.mcp_check
.\.venv\Scripts\python.exe -m scripts.browser_check
.\.venv\Scripts\python.exe -m scripts.docker_check
```

The Docker check requires a running Docker engine. It builds a separate Compose project using a temporary mock configuration, checks the API before and after restart, and removes its own containers and volume.

### 50 concurrent SSE streams

**All five consecutive Windows trials stayed below 50 ms p95 overhead.** The worst trial measured 35.12 ms. All 1,250 measured streams returned usage and DONE without errors.

Run the consistency check from PowerShell. The command exits with an error if even one trial reaches 50 ms.

```powershell
.\.venv\Scripts\python.exe -m scripts.load --trials 5 --check
```

Each trial measures five batches of 50 concurrent streams after a 50-stream warm-up. The driver times the full loopback HTTP response through the final byte, then subtracts the fixture's fixed 150 ms sleep from sorted observation 238 of 250. Both real HTTP adapters use local fixtures. Results include scheduling, serialization, policy checks, accounting and SSE forwarding. Hosted performance requires a separate measurement. See [method, earlier results and profiling notes](docs/LOAD.md).

## Operating assumptions

This is a one-host, one-replica design. It uses separate processes with local SQLite WAL files. The memory cache, breaker state, rate windows and pending trace queue reset on process restart. A 20,000-trace query cap bounds dashboard work. The trace queue can drop metadata under sustained pressure. The billing ledger is separate. Model prices and the example INR exchange rate are configurable estimates. Missing upstream usage after a disconnect requires invoice reconciliation.

The public interface is a synthetic demo. Use only mock data. Anyone can operate the demo agent, read anonymized metrics and, with hooks enabled, issue a trial key. Never send production customer records. No admin secret or provider key belongs in Git, a screenshot, the UI bundle or a submission form.

### Source and configuration references

- [OpenAI chat contract](https://developers.openai.com/api/reference/resources/chat) and [GPT-5.4 mini](https://developers.openai.com/api/docs/models/gpt-5.4-mini)
- [Groq models and prices](https://console.groq.com/docs/models), [tools](https://console.groq.com/docs/tool-use/overview) and [API reference](https://console.groq.com/docs/api-reference)
- [Xenova ONNX conversion](https://huggingface.co/Xenova/all-MiniLM-L6-v2) of [all-MiniLM-L6-v2](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2)
- [MCP Streamable HTTP](https://modelcontextprotocol.io/specification/2025-06-18/basic/transports)
