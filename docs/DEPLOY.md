# Live deployment runbook

## Before deployment

1. Use two independent provider accounts with working API access and available credit. Create separate project credentials at [OpenAI](https://platform.openai.com/api-keys) and [Groq](https://console.groq.com/keys). Never paste either into a chat, Git, browser form on the demo, terminal transcript or screen recording.
2. Confirm model access and check [OpenAI rates](https://developers.openai.com/api/docs/models/gpt-5.4-mini) and [Groq rates](https://console.groq.com/docs/models). The adapters default to `gpt-5.4-mini` and `openai/gpt-oss-120b`. Prices use comma-separated input, output and cached-input USD per million tokens. If your account has another model, update both its ID and its rates. Verify chat, tools, streamed usage and model-specific options again.
3. Set reasonable provider-side spend limits where available, monitoring and billing alerts. The gateway's example `GLOBAL_BUDGET_INR=200` is a lifetime application cap, shared by every team. It is not a provider invoice guarantee. Change it based on your budget and projected use. Check balances through the end of evaluation. Public hooks can consume credits. The seeded service teams each start with ₹40 and 500,000 tokens. Increase their total budget in the admin screen if needed.
4. Review the repo for secrets and confirm the tests work from a clean clone. The model download needs outbound HTTPS to Hugging Face during setup or image build. The model need not be committed.

## One public URL using Render

The included [Blueprint](https://render.com/docs/blueprint-spec) requests a **paid** Standard Docker web service with one [persistent disk](https://render.com/docs/disks). Review current prices before accepting. No cloud resources are created by cloning. Use one always-on instance. Free or sleeping hosting can miss automated tests.

1. In the Render dashboard create a Blueprint from the new public repository. Use the repository root with `render.yaml`. Check the service name is available. Review the billable resources before applying.
2. Fill in `OPENAI_API_KEY` and `GROQ_API_KEY` in the host's secret prompts. `ADMIN_TOKEN` is generated on the host. Store it privately. Confirm `MODE=live`, `ENABLE_EVAL_HOOKS=true` and your FX, caps and model prices. The bundled FX of 85 is an example. Set the correct accounting rate for your deployment.
3. Confirm a single disk at `/app/storage`, health path `/healthz` and only the host-assigned HTTP port exposed. The entry script gives UID 10001 ownership of the mount directory before dropping root privileges. The control service binds to loopback port 8765. Keep it private. The image is CPU-only.
4. Build and deploy. Watch logs for model verification and process readiness. Use the exact HTTPS origin from your dashboard. Automatic deploys are disabled in the Blueprint. Trigger a tested deployment manually after changes.
5. From a second network or private browser, open the origin, run **Run demo**, check the refund tool and inspect traces. Sign in privately as admin and queue the seeded comparison. Wait for four result rows and check errors. Promote the preferred version, observe a new request and roll back if needed. Lock the admin screen.
6. From your local project, run the acceptance check. It spends real credits on both providers and creates trial teams. It fails if mode is simulated or a pinned provider silently falls back.

```powershell
$base = "https://YOUR-HOST"
Invoke-RestMethod "$base/healthz"
Invoke-RestMethod "$base/api/eval/providers"
.\.venv\Scripts\python.exe -m scripts.verify $base --live
```

7. Record the verified origin, date, request IDs, eval results, commit SHA and load command separately. Check a normal restart preserves the admin settings and eval history. Keep the service funded and running until the judging period is over. Avoid unnecessary deploys. Disk-attached single instances can have downtime during restarts.

### Other Docker hosts

Use the same Dockerfile, one process group and a persistent writable mount at `/app/storage`. Set `HOST=0.0.0.0` and a valid `PORT`. Terminate TLS at the host, disable reverse-proxy buffering for SSE, allow long requests and expose only the gateway. Restrict public traffic at the edge without changing the test paths or requiring login for judge hooks. The Compose configuration is for local use. Do not submit a localhost, temporary tunnel, Swagger or private URL.

## Monitoring and recovery

| Symptom | First check |
|---|---|
| 503 from health | Check disk permissions, model checksums, child processes and heartbeats. Confirm ports do not collide |
| Chat works, one provider test fails | Inspect `attempts`, model access, token credit, account limits and supported parameters. Verify both models independently |
| 400 on live tools | Confirm provider model supports function calling, tool choice, max completion tokens and model-specific reasoning settings |
| 429 | Read the gateway error code. Inspect team lifetime balance, platform cap, RPM and outstanding holds. A provider 429 appears in attempts |
| SSE arrives at once | Turn off proxy buffering. Use a plain text request without JSON Schema |
| Empty eval report | Wait for the worker, refresh, inspect its heartbeat and Evaluation lab budget. Requeue interrupted jobs after review |
| No cache hit | Compare team, model order, route, live prompt version, text signature, TTL, threshold and eligibility |
| Missing traces | Check dropped count, free disk space and queue depth. Use the ledger for accounting |

Back up both SQLite databases with their online backup API or a stopped consistent snapshot. Never copy a lone database file while WAL writes are active. Restore to a separate location and check balances before cutting over. Rotate leaked keys immediately. After judging, disable `ENABLE_EVAL_HOOKS` and restrict public demo access or shut the deployment down. A real internal rollout needs private authentication, strict egress controls, tenant-specific report permissions, retention settings and a distributed quota store.
