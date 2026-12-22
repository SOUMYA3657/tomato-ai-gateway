# Loopback streaming measurements

Run `python -m scripts.load` from the project root in a Python 3.12 environment with the pinned requirements and verified model assets. The test launches two loopback processes. The HTTP adapter uses fake keys, a temporary ledger and URLs pointing only at the local fixture. The fixture returns OpenAI usage or Groq's nested usage. Each batch splits 25 requests per adapter. A provider mismatch, bad status, missing usage, SSE error or missing DONE fails the run.

One warm-up batch of 50 is excluded. Five batches of 50 give 250 measurements. Time starts immediately before client POST and ends after reading the last response byte. Sort all observations and take item 238 for nearest-rank p95. Subtract only the fixture's fixed 150 ms sleep. The remaining time includes fixture scheduling and encoding, HTTP on both sides, client scheduling, SQLite, guards, routing, stream delivery and queueing. It does not measure paid inference, TLS, the public network or a reverse proxy.

## Windows consistency check on 22 December 2026

Run `python -m scripts.load --trials 5 --check` to repeat the test. Every trial starts fresh gateway and fixture processes, a new HTTP client and a disposable database. The command checks every p95 individually and returns a nonzero exit status if any reaches 50 ms. The default command still prints a single run. No trial is retried or excluded.

| Windows 3.12.10 | Full p95 (ms) | Overhead p50 (ms) | Overhead p95 (ms) | Errors |
|---|---:|---:|---:|---:|
| 1 | 183.31 | 22.69 | 33.31 | 0 |
| 2 | 182.85 | 21.44 | 32.85 | 0 |
| 3 | 185.12 | 22.95 | 35.12 | 0 |
| 4 | 182.95 | 20.64 | 32.95 | 0 |
| 5 | 178.99 | 20.13 | 28.99 | 0 |

[Five-trial results](benchmark-windows.json) cover 1,250 measured streams and 250 separate warm-ups. The worst p95 was 14.88 ms below the target. The runs used normal Windows scheduling outside the workspace sandbox. They do not guarantee performance under different host loads.

### Why the Windows numbers changed

The gateway now reuses available balances only within a locked SQLite transaction. The Windows gateway, load client and HTTP fixture now share the same selector loop implementation with high-resolution deadlines and a temporary 1 ms timer request on supported systems. This affects scheduling on both sides of the loopback test. The fixed sleep, SSE payload, concurrency, stopwatch boundaries and percentile calculation stayed the same. In a separate timing probe, twelve 150 ms waits took 150.23–151.53 ms after the change. The benchmark still subtracts exactly 150 ms.

The pre-change Windows p95 overheads were 34.68, 54.90 and 52.60 ms. Changing only the gateway loop clock and balance lookups gave 56.66, 48.78 and 73.41 ms. Matching the client and fixture clocks gave 40.77, 49.92 and 41.58 ms. Adding the scoped timer request gave 33.80, 30.21 and 33.77 ms before the five-trial check above. These experiments include scheduling noise and cannot isolate the effect of each change.

A separate Docker Linux 3.12.16 compatibility run of the updated driver completed 250 measured streams with zero errors. It measured 209.75 ms full p95, 28.58 ms median overhead and 59.75 ms p95 overhead, above the target. The Windows timer change is platform-specific.

## Previous cross-platform results on 22 December 2026

Three consecutive trials per platform used the original load client, fixture, workload and percentile calculation. Each row represents 250 measured streams after 50 warm-ups. There were no errors. The target is strictly below 50 ms per trial.

| Platform and trial | Full p95 (ms) | Overhead p50 (ms) | Overhead p95 (ms) | Target |
|---|---:|---:|---:|---|
| Windows 3.12.10 · 1 | 198.49 | 38.45 | 48.49 | Pass |
| Windows 3.12.10 · 2 | 200.97 | 38.26 | 50.97 | Miss |
| Windows 3.12.10 · 3 | 196.88 | 31.38 | 46.88 | Pass |
| Docker Linux 3.12.16 · 1 | 197.59 | 28.96 | 47.59 | Pass |
| Docker Linux 3.12.16 · 2 | 196.51 | 30.55 | 46.51 | Pass |
| Docker Linux 3.12.16 · 3 | 179.37 | 23.93 | 29.37 | Pass |

[Machine-readable trial data](benchmark-optimized.json) contains each p95 separately. Windows trials ran outside the workspace sandbox. Docker used a local Linux image with the current application, scripts and tests mounted read-only and external networking disabled. A separate Compose check rebuilt the image and verified restart persistence.

### What changed

The gateway now uses its raw request handler directly, looks up the default route alongside authentication, avoids redundant topic scans and uses Pydantic Core for stream JSON. The SSE reader handles split and coalesced frames. The response sends the terminating frame and HTTP end together. Quota and usage writes share commits across ready requests. The writer groups traces independently. The Windows gateway uses the built-in selector loop. Linux retains Uvicorn's automatic loop selection.

The new Windows baseline before edits measured 73.87 ms p95 overhead. Diagnostic runs varied from 48.88 to 85.62 ms while changing serialization, batching and event loops. A Windows libuv trial reached 43.90 and 52.86 ms. The built-in selector reached 45.01 and 49.20 ms in the initial comparison. After stream parsing changes and before the trace batching window, three Windows trials measured 44.85, 62.28 and 34.58 ms. Docker Linux measured 33.95, 101.27 and 29.45 ms. These observations cannot isolate the effect of any single optimization. Host scheduling and fixture wake-up delays still vary. No samples were removed from the final trials.

## Earlier measurements on 22 December 2026

All durations below are milliseconds. Every completed row had 250 measured streams and zero stream errors. The target is p95 overhead below 50 ms.

| Environment and run | Full p95 | Overhead p50 | Overhead p95 |
|---|---:|---:|---:|
| Windows x64, Python 3.12.10, first complete run | 238.41 | 37.80 | 88.41 |
| Windows after batching ready frames | 213.73 | 46.76 | 63.73 |
| Windows outside the workspace sandbox | 214.88 | 45.37 | 64.88 |
| Windows final regression run | 219.37 | 35.09 | 69.37 |
| Docker Desktop Linux, Python 3.12.16, after image build | 499.60 | 51.85 | 349.60 |
| Docker Linux repeat | 288.84 | 38.48 | 138.84 |
| Docker Linux with Uvicorn's configured loop factory | 377.03 | 33.33 | 227.03 |

These earlier local runs missed the target. The [supplied Linux run](benchmark.json) recorded 192.25 ms total p95 and 42.25 ms overhead. Its environment was different. A previous HTTPX setup also missed the target. Keep these results separate from any hosted service claim.

The first Windows attempt timed out during cold startup. Two early profiling attempts failed to start and left file handles open during temporary cleanup. A later instrumented run completed the requests but encountered a Windows cleanup error. It measured 366.84 ms full p95, 70.74 ms median overhead and 216.84 ms p95 overhead with cProfile active. The harness now bounds readiness probes and requests graceful gateway shutdown before deleting its test directory.

Profiling highlighted socket writes and SQLite transactions. The gateway now combines only immediately available SSE frames, without delaying a pending token, and skips topic normalization when the team has no blocked topics. The Linux container ran on a shared Docker Desktop host with 12 logical CPUs and about 3.5 GiB allocated to the engine. Host free physical memory was around 163 MiB at one check. The measurements do not isolate the effects of contention, memory pressure, file I/O or event loop choice. Repeat on a dedicated host and record per-batch event loop delay, transaction wait and actual fixture wake-up time before changing durability or concurrency.

## Reproduce the Linux check from PowerShell

```powershell
docker build -t tomato-bench .
docker run --rm --network none --mount "type=bind,source=$PWD\tests,target=/app/tests,readonly" --mount "type=bind,source=$PWD\scripts,target=/app/scripts,readonly" tomato-bench python -m scripts.load
```

The test files are mounted read-only since the normal deployment image excludes the test suite.
