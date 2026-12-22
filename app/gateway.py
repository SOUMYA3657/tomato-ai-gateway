"""Public data plane. Owns the only outbound LLM client."""

import asyncio
import json
import re
import secrets
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager

import aiohttp
import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic_core import to_json

from . import config as cfg
from . import simulator
from . import store as s
from .cache import Semantic
from .guards import Reject, clean, policy, redact, render, schema_for, valid, validate_tools
from .telemetry import Sink
from .upstream import Router

pending = set()


def background(coro):
    task = asyncio.create_task(coro)
    pending.add(task)
    task.add_done_callback(pending.discard)


@asynccontextmanager
async def life(app):
    global client, router, cache, sink
    cfg.check()
    cache = Semantic()
    sink = Sink()
    async with (
        httpx.AsyncClient(
            timeout=cfg.TIMEOUT,
            trust_env=False,
            limits=httpx.Limits(max_connections=200, max_keepalive_connections=80),
        ) as client,
        aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=None, sock_read=cfg.TIMEOUT),
            connector=aiohttp.TCPConnector(limit=200),
            cookie_jar=aiohttp.DummyCookieJar(),
        ) as upstream,
    ):
        router = Router(upstream)
        yield
        if pending:
            await asyncio.wait(list(pending), timeout=8)
        sink.stop()


app = FastAPI(lifespan=life, docs_url=None, redoc_url=None, openapi_url=None)
windows = defaultdict(deque)


def rate(key, rpm):
    now = time.monotonic()
    q = windows[s.digest(key)]
    while q and q[0] <= now - 60:
        q.popleft()
    if len(q) >= rpm:
        raise Reject("rpm_exceeded", 429)
    q.append(now)


def metrics():
    return {
        "breakers": {p: b.state() for p, b in router.breakers.items()},
        "queue": sink.q.qsize(),
        "dropped": sink.dropped,
        "mode": cfg.MODE,
        "models": cfg.MODELS,
        "hooks": cfg.HOOKS,
    }


@app.get("/healthz")
async def health():
    heart = {r["name"]: r["ts"] for r in s.rows("select * from heartbeat")}
    ok = (
        all(time.time() - heart.get(k, 0) < 18 for k in ("control", "eval"))
        and sink.thread.is_alive()
    )
    return JSONResponse(dict(ready=ok, **metrics()), status_code=200 if ok else 503)


@app.get("/v1/models")
async def models(request: Request):
    if not s.authenticate(bearer(request)):
        return error(Reject("invalid_api_key", 401), {})
    return {
        "object": "list",
        "data": [
            {"id": m, "object": "model", "created": 0, "owned_by": p}
            for p, m in cfg.MODELS.items()
        ],
    }


def bearer(req):
    scheme, _, key = req.headers.get("authorization", "").partition(" ")
    return key if scheme.lower() == "bearer" else ""


def error(exc, headers):
    if exc.code == "rpm_exceeded":
        headers["Retry-After"] = "60"
    kind = {
        429: "rate_limit_error",
        401: "authentication_error",
        503: "server_error",
        502: "server_error",
    }.get(exc.status, "invalid_request_error")
    return JSONResponse(
        {
            "error": {
                "message": exc.code.replace("_", " "),
                "type": kind,
                "code": exc.code,
                "param": None,
            }
        },
        status_code=exc.status,
        headers=headers,
    )


async def bounded(request):
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > 65536:
            raise Reject("request_too_large", 413)
    return bytes(data)


class Call:
    def __init__(self):
        self.start = time.perf_counter()
        self.rid = "req_" + secrets.token_hex(12)
        self.headers = {
            "X-Request-Id": self.rid,
            "Cache-Control": "no-store",
            "X-Accel-Buffering": "no",
        }
        self.t = dict(
            id=self.rid,
            ts=time.time(),
            team=None,
            route="default",
            policy=None,
            provider=None,
            model=None,
            tokens=0,
            input=0,
            output=0,
            inr=0,
            cache="bypass",
            fallback=False,
            attempts=[],
            status=500,
            repair=False,
            arm=None,
        )
        self.amount = 0
        self.held = False
        self.done = False

    async def hold(self, body, order):
        # Conservative byte bound for text plus chat framing. Upstream usage is authoritative.
        inputs = (
            len(json.dumps(body, ensure_ascii=False).encode())
            + 32 * len(body["messages"])
            + 128
        )
        outputs = body["max_completion_tokens"]
        amount = max(
            cfg.cost(p, dict(prompt_tokens=inputs, completion_tokens=outputs))
            for p in order
        )
        reason = await s.reserve(self.rid, self.t["team"], inputs + outputs, amount)
        if reason:
            raise Reject(reason, 429)
        self.held = True

    async def charge(self, p, u):
        if not self.held:
            return
        if not isinstance(u, dict) or any(
            type(u.get(k)) is not int or u[k] < 0
            for k in ("prompt_tokens", "completion_tokens", "total_tokens")
        ):
            raise Reject("invalid_upstream_usage", 502)
        amount = cfg.cost(p, u)
        tokens = u["total_tokens"]
        await s.settle(self.rid, self.t["team"], tokens, amount)
        self.held = False
        self.amount += amount
        self.t["inr"] = self.amount / cfg.UNIT
        self.t["tokens"] += tokens
        self.t["input"] += u["prompt_tokens"]
        self.t["output"] += u["completion_tokens"]

    async def settle_reply(self, p, reply):
        # A malformed choice can still be billable. Settle before validation.
        await self.charge(p, reply["usage"])
        choices = reply.get("choices")
        if not (
            isinstance(choices, list)
            and choices
            and isinstance(choices[0], dict)
            and isinstance(choices[0].get("message"), dict)
        ):
            self.t["attempts"][-1][1] = "invalid_upstream_reply"
            raise Reject("invalid_upstream_reply", 502)

    def finish(self, status):
        if self.done:
            return
        self.done = True
        if self.held:
            s.release(self.rid, self.t["team"])
        self.t.update(
            status=status, ms=round((time.perf_counter() - self.start) * 1000, 2)
        )
        sink.emit(self.t.copy())

    def meta(self):
        self.headers.update(
            {
                "X-Tomato-Provider": self.t["provider"] or "none",
                "X-Tomato-Cache": self.t["cache"],
                "X-Tomato-Fallback": str(self.t["fallback"]).lower(),
                "X-Tomato-Cost-INR": str(self.t["inr"]),
                "X-Tomato-Repair": str(self.t["repair"]).lower(),
            }
        )


def wire(obj):
    return b"data: " + to_json(obj) + b"\n\n"


DONE = b"data: [DONE]\n\n"


class EventStream(StreamingResponse):
    """The independent pump must drain for usage even after a disconnect."""

    async def __call__(self, scope, receive, send):
        # No background callback or extra disconnect listener is needed here.
        # Uvicorn ignores sends to closed peers, ASGI 2.4 servers may raise.
        try:
            await send({
                "type": "http.response.start",
                "status": self.status_code,
                "headers": self.raw_headers,
            })
            async for chunk in self.body_iterator:
                # The pump always appends DONE, including on upstream failure.
                # End HTTP delivery in that write instead of a second empty write.
                await send({
                    "type": "http.response.body",
                    "body": chunk,
                    "more_body": not chunk.endswith(DONE),
                })
        except OSError:
            return


async def pump(c, p, pair, queue, include, real):
    first, it = pair
    status = 200
    try:
        async with asyncio.timeout(max(60, cfg.TIMEOUT * 4)):
            item = first
            while item is not None:
                if item.get("usage") and real:
                    await c.charge(p, item["usage"])
                if not include:
                    item.pop("usage", None)
                if item.get("choices") or item.get("usage"):
                    queue.put_nowait(wire(item))
                item = await anext(it, None)
            if real:
                if c.held:
                    raise ValueError("missing usage")
                router.breakers[p].success()
    except Exception:
        status = 502
        c.t["error"] = "upstream_stream_incomplete"
        if real:
            c.t["attempts"][-1][1] = "stream_incomplete"
            router.breakers[p].fail()
        queue.put_nowait(
            wire(
                {
                    "error": {
                        "code": "upstream_stream_incomplete",
                        "message": "Stream interrupted or usage missing",
                    }
                }
            )
        )
    finally:
        try:
            await it.aclose()
        finally:
            c.finish(status)
            queue.put_nowait(DONE)
            queue.put_nowait(None)


async def read_queue(q):
    while (chunk := await q.get()) is not None:
        # Combine only frames already buffered by the provider. Never wait
        # for another token before forwarding a ready event.
        batch = [chunk]
        while len(batch) < 16 and not q.empty():
            part = q.get_nowait()
            if part is None:
                yield b"".join(batch)
                return
            batch.append(part)
        yield b"".join(batch)


def prepare(data, team, c):
    if not isinstance(data, dict):
        raise Reject("invalid_body")
    route = data.pop("route", "default")
    if not isinstance(route, str) or not re.fullmatch("[a-zA-Z_-]{1,40}", route):
        raise Reject("invalid_route")
    if route == "default":
        team["policy"] = team["default_override"] or team["policy"]
    else:
        row = s.db.execute(
            "select policy from routes where team=? and route=?", (team["id"], route)
        ).fetchone()
        if row:
            team["policy"] = row[0]
    c.t.update(route=route, policy=team["policy"])
    version = ""
    if "prompt" in data:
        spec = data.pop("prompt")
        if not isinstance(spec, dict):
            raise Reject("invalid_prompt")
        name = spec["name"]
        row = s.db.execute(
            "select * from prompts where name=? and live=1", (name,)
        ).fetchone()
        if not row:
            raise Reject("prompt_not_found", 404)
        version = f"{name}@{row['version']}"
        c.t["prompt"] = version
        data["messages"] = [
            {
                "role": "user",
                "content": render(row["template"], spec.get("variables", {})),
            }
        ]
    stream = data.pop("stream", False)
    include = (data.pop("stream_options", None) or {}).get("include_usage", False)
    if not isinstance(stream, bool) or data.get("n", 1) != 1:
        raise Reject("single_choice_required")
    out = data.get("max_completion_tokens", data.get("max_tokens", 768))
    if type(out) != int or not 1 <= out <= 4096:
        raise Reject("max_tokens_1_to_4096")
    body = {
        k: data[k]
        for k in (
            "messages",
            "temperature",
            "top_p",
            "stop",
            "tools",
            "tool_choice",
            "response_format",
            "seed",
        )
        if k in data
    }
    body["max_completion_tokens"] = out
    if (
        not isinstance(body.get("messages"), list)
        or not 1 <= len(body["messages"]) <= 64
    ):
        raise Reject("invalid_messages")
    for m in body["messages"]:
        if m["role"] not in ("system", "developer", "user", "assistant", "tool"):
            raise Reject("invalid_role")
        if not isinstance(m.get("content"), str) and not m.get("tool_calls"):
            raise Reject("text_messages_only")
    validate_tools(body["messages"])
    for tool in body.get("tools", []):
        if tool["type"] != "function":
            raise Reject("function_tools_only")
    # Reject non-finite JSON before forwarding or serializing a request.
    json.dumps(body, allow_nan=False)
    safe = policy(body, team)
    c.t["redacted"] = safe != body
    validator = schema_for(safe)
    return safe, stream, include, validator, version


async def shadow(team, key, body, primary, reply):
    c = Call()
    c.t.update(
        team=team["id"],
        route=primary["route"],
        arm="shadow",
        parent=primary["id"],
        policy="candidate",
    )
    other = next(p for p in cfg.MODELS if p != primary["provider"])
    try:
        rate(key, team["rpm"])
        await c.hold(body, [other])
        p, res = await router.dispatch([other], body, False, None, c.t)
        await c.settle_reply(p, res)
        c.t["agrees"] = (
            res["choices"][0]["message"]["content"]
            == reply["choices"][0]["message"]["content"]
        )
        c.finish(200)
    except Reject as e:
        c.t["error"] = e.code
        c.finish(e.status)
    except Exception:
        c.finish(502)


async def completions(request: Request):
    c = Call()
    t = c.t
    try:
        key = bearer(request)
        team = s.authenticate(key)
        if not team:
            raise Reject("invalid_api_key", 401)
        t["team"] = team["id"]
        rate(key, team["rpm"])
        data = json.loads(await bounded(request))
        body, stream, include, validator, version = prepare(data, team, c)
        chaos = None
        if cfg.HOOKS:
            raw = request.headers.get("x-tomato-chaos", "")
            if raw.startswith("fail-provider="):
                chaos = raw.split("=", 1)[1].strip()
        model = data.get("model", "auto")
        if not isinstance(model, str):
            raise Reject("invalid_model")
        auto = model not in (*cfg.MODELS, *cfg.MODELS.values())
        estimate = len(json.dumps(body)) if auto and team["policy"] == "cheapest" else 0
        order = router.order(model, team["policy"], estimate, body["max_completion_tokens"])
        if auto and team["ab"]:
            if secrets.randbelow(100) < team["ab"]:
                order.reverse()
                t["arm"] = "B"
            else:
                t["arm"] = "A"
        evaluation = key == cfg.internal("Evaluation lab")
        if evaluation:
            if model not in cfg.MODELS.values():
                raise Reject("unknown_evaluation_model")
            order = order[:1]
        candidate = hit = None
        if not (
            chaos
            or validator
            or t["redacted"]
            or t["arm"]
            or stream
            or evaluation
            or request.headers.get("cache-control") == "no-cache"
        ):
            candidate, hit = await cache.lookup(
                team, body, (t["route"], order), version
            )
            if candidate:
                t["cache"] = "hit" if hit else "miss"
        if hit:
            reply, p = hit
            reply = dict(
                reply,
                id="chatcmpl-" + secrets.token_hex(10),
                created=int(time.time()),
                usage=dict(prompt_tokens=0, completion_tokens=0, total_tokens=0),
            )
            t.update(provider=p, model=reply["model"])
        else:
            for attempt in range(2):
                await c.hold(body, order)
                native = stream and validator is None
                p, result = await router.dispatch(order, body, native, chaos, t)
                if native:
                    break
                reply = result
                await c.settle_reply(p, reply)
                if validator is None or valid(validator, reply):
                    break
                if attempt:
                    raise Reject("schema_validation_failed", 422)
                t["repair"] = True
                body["messages"].extend(
                    [
                        {
                            "role": "assistant",
                            "content": redact(
                                str(
                                    reply["choices"][0]["message"].get("content") or ""
                                )[:4000]
                            ),
                        },
                        {
                            "role": "user",
                            "content": "Repair the previous JSON to exactly match the schema. JSON only.",
                        },
                    ]
                )
            if not stream:
                if (
                    not t["fallback"]
                    and clean(reply["choices"][0]["message"])
                    == reply["choices"][0]["message"]
                ):
                    cache.put(candidate, team["ttl"], reply, p)
                if team["shadow"] > secrets.randbelow(100) and not (
                    evaluation or chaos or validator or body.get("tools") or t["redacted"]
                ):
                    t["arm"] = "primary"
                    background(shadow(team, key, body, t.copy(), reply))
        c.meta()
        if stream:
            if validator is not None:
                it = simulator.chunks(reply)
                result = await anext(it), it
            else:
                c.headers.pop("X-Tomato-Cost-INR", None)
            q = asyncio.Queue()
            background(pump(c, p, result, q, include, validator is None))
            return EventStream(
                read_queue(q), media_type="text/event-stream", headers=c.headers
            )
        response = JSONResponse(reply, headers=c.headers)
        c.finish(200)
        return response
    except Reject as e:
        exc = e
    except (
        KeyError,
        ValueError,
        TypeError,
        AttributeError,
        IndexError,
        RecursionError,
    ):
        exc = Reject("invalid_request")
    except asyncio.CancelledError:
        c.finish(499)
        raise
    except Exception:
        exc = Reject("internal_gateway_error", 500)
    t["error"] = exc.code
    c.finish(exc.status)
    c.meta()
    return error(exc, c.headers)


# This handler owns its bounded request parsing and returns a ready Response.
app.add_route("/v1/chat/completions", completions, methods=["POST"])


@app.api_route(
    "/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD"]
)
async def control(path: str, request: Request):
    # Fixed loopback destination. Do not forward arbitrary headers, cookies or proxy credentials.
    if not re.fullmatch(r"[A-Za-z0-9_./-]*", path):
        return Response(status_code=404)
    headers = {
        k: v
        for k, v in request.headers.items()
        if k
        in ("authorization", "content-type", "origin", "accept", "mcp-protocol-version")
    }
    try:
        r = await client.request(
            request.method,
            f"http://127.0.0.1:{cfg.CONTROL}/" + path,
            params=request.query_params,
            headers=headers,
            content=await bounded(request),
            timeout=160,
        )
        return Response(
            r.content,
            status_code=r.status_code,
            headers={
                "Content-Type": r.headers.get("content-type", "application/json"),
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'",
            },
        )
    except Reject as e:
        return error(e, {})
    except httpx.HTTPError:
        return Response(status_code=503)
