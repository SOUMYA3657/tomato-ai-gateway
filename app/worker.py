"""Single durable evaluation consumer. Pin model, bypass cache and disallow fallback."""

import asyncio
import json
import time

import httpx

from . import config as cfg
from . import store as s
from .guards import render


async def evaluate(job, client):
    results = []
    spec = json.loads(job["spec"])
    for v in spec["versions"]:
        for p, m in spec.get("models", cfg.MODELS).items():
            correct = errors = 0
            cost = latency = 0
            ids = []
            for case in spec["cases"]:
                text = render(v["template"], case["variables"])
                start = time.perf_counter()
                try:
                    if cfg.MODELS.get(p) != m:
                        raise ValueError("Configured model changed since queueing")
                    res = await client.post(
                        cfg.BASE + "/v1/chat/completions",
                        json={
                            "route": "evaluation",
                            "messages": [{"role": "user", "content": text}],
                            "model": m,
                            "max_completion_tokens": 768,
                        },
                        headers={
                            "Authorization": "Bearer " + cfg.internal("Evaluation lab"),
                            "Cache-Control": "no-cache",
                        },
                    )
                    ids.append(res.headers.get("x-request-id"))
                    cost += float(res.headers.get("x-tomato-cost-inr", 0))
                    res.raise_for_status()
                    if (
                        res.headers.get("x-tomato-provider") != p
                        or res.headers.get("x-tomato-fallback") != "false"
                    ):
                        raise ValueError("Evaluation provider mismatch")
                    answer = res.json()["choices"][0]["message"]["content"] or ""
                    correct += (
                        answer.strip().casefold() == case["expected"].strip().casefold()
                    )
                except (httpx.HTTPError, KeyError, ValueError, IndexError, TypeError, AttributeError):
                    errors += 1
                latency += (time.perf_counter() - start) * 1000
            n = len(spec["cases"])
            results.append(
                dict(
                    provider=p,
                    model=m,
                    version=v["version"],
                    cases=n,
                    accuracy=correct / n,
                    errors=errors,
                    mean_ms=round(latency / n, 2),
                    inr=cost,
                    traces=ids,
                )
            )
            s.db.execute(
                "update jobs set result=? where id=?", (json.dumps(results), job["id"])
            )


async def pulse():
    while True:
        s.beat("eval")
        await asyncio.sleep(4)


async def main():
    _heartbeat = asyncio.create_task(pulse())
    async with httpx.AsyncClient(timeout=90, trust_env=False) as client:
        while True:
            jobs = s.rows(
                "select * from jobs where status='queued' order by ts limit 1"
            )
            if not jobs:
                await asyncio.sleep(0.5)
                continue
            job = jobs[0]
            s.db.execute("update jobs set status='running' where id=?", (job["id"],))
            try:
                await evaluate(job, client)
                status = "done"
            except Exception:
                status = "failed"
            s.db.execute("update jobs set status=? where id=?", (status, job["id"]))


if __name__ == "__main__":
    asyncio.run(main())
