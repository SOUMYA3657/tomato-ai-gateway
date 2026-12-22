import asyncio
import random
import time

import aiohttp
from pydantic_core import from_json, to_json

from . import config as cfg
from . import simulator
from .guards import Reject


class Circuit:
    def __init__(self):
        self.failures = 0
        self.until = 0
        self.probing = False

    def allow(self):
        if self.until > time.monotonic() or self.probing:
            return False
        if self.until:
            self.probing = True
        return True

    def success(self):
        self.__init__()

    def fail(self):
        self.failures += 1
        self.probing = False
        if self.failures >= 3:
            self.until = time.monotonic() + 20

    def state(self):
        if self.until > time.monotonic():
            return "open"
        return "half-open" if self.until else "closed"


class Retry(Exception):
    pass


async def event_lines(content):
    """Split available bytes without waiting for the next HTTP chunk."""
    pending = bytearray()
    limit = 128 * 1024
    async for block in content.iter_any():
        lines = block.split(b"\n")
        tail = lines.pop()
        for raw in lines:
            if pending:
                pending.extend(raw)
                raw = bytes(pending)
                pending.clear()
            if len(raw) > limit:
                raise Retry("oversize_event")
            if raw.startswith(b"data:"):
                yield raw[5:].strip()
        pending.extend(tail)
        if len(pending) > limit:
            raise Retry("oversize_event")
    if pending.startswith(b"data:"):
        yield bytes(pending[5:]).strip()


class Router:
    def __init__(self, client):
        self.client = client
        self.breakers = {p: Circuit() for p in cfg.MODELS}
        self.speed = {"groq": 400, "openai": 900}

    def order(self, model, policy, inputs, outputs):
        lead = next((p for p, m in cfg.MODELS.items() if model in (p, m)), None)
        if not lead:
            if policy == "fastest":
                lead = min(self.speed, key=self.speed.get)
            elif policy == "quality":
                lead = "openai"
            else:
                lead = min(
                    cfg.MODELS,
                    key=lambda p: cfg.cost(
                        p, dict(prompt_tokens=inputs, completion_tokens=outputs)
                    ),
                )
        return [lead] + [p for p in cfg.MODELS if p != lead]

    async def events(self, response):
        try:
            async for data in event_lines(response.content):
                if data == b"[DONE]":
                    return
                part = from_json(data, allow_inf_nan=False)
                if not isinstance(part, dict) or "error" in part:
                    raise Retry("upstream_stream")
                groq = part.pop("x_groq", None)
                if not part.get("usage") and isinstance(groq, dict) and groq.get("usage"):
                    part["usage"] = groq["usage"]
                if not part.get("choices") and not part.get("usage"):
                    continue
                if part.get("choices"):
                    choices = part["choices"]
                    if (
                        not isinstance(choices, list)
                        or not isinstance(choices[0], dict)
                        or not isinstance(choices[0].get("delta"), dict)
                    ):
                        raise Retry("malformed_stream")
                yield part
            raise Retry("truncated_stream")
        finally:
            response.close()

    async def attempt(self, p, body, stream):
        payload = dict(body, model=cfg.MODELS[p], stream=stream)
        if p == "groq" and payload["model"].startswith("openai/gpt-oss"):
            payload.update(include_reasoning=False, reasoning_effort="low")
        if p == "openai" and stream:
            payload["stream_options"] = {"include_usage": True}
        if cfg.MOCK:
            await asyncio.sleep(0.04)
            reply = simulator.answer(p, payload)
            if not stream:
                return reply
            iterator = simulator.chunks(reply, 0.006)
        else:
            response = await self.client.post(
                cfg.URL[p],
                headers={
                    "Authorization": "Bearer " + cfg.secret(p),
                    "Content-Type": "application/json",
                },
                data=to_json(payload),
                allow_redirects=False,
            )
            code = response.status
            if code >= 300:
                response.close()
                if code in (408, 429) or code >= 500:
                    raise Retry(str(code))
                if code in (401, 403, 404):
                    raise Retry("configuration")
                raise Reject("provider_rejected_request", 400)
            if not stream:
                reply = await response.json(content_type=None)
                if not isinstance(reply, dict) or not reply.get("usage"):
                    raise Retry("missing_usage_or_choices")
                return reply
            iterator = self.events(response)
        # Wait for a usable first event before committing the HTTP response.
        first = await anext(iterator)
        return first, iterator

    async def dispatch(self, order, body, stream, chaos, trace):
        for index, p in enumerate(order):
            if index:
                trace["fallback"] = True
            br = self.breakers[p]
            if p == chaos:
                trace["attempts"].append([p, "chaos"])
                continue
            if not br.allow():
                trace["attempts"].append([p, "open"])
                continue
            for attempt in range(2):
                start = time.perf_counter()
                try:
                    async with asyncio.timeout(cfg.TIMEOUT):
                        result = await self.attempt(p, body, stream)
                except (
                    aiohttp.ClientError,
                    TimeoutError,
                    Retry,
                    ValueError,
                    StopAsyncIteration,
                ) as e:
                    reason = str(e) if isinstance(e, Retry) else type(e).__name__
                    trace["attempts"].append([p, reason])
                    if attempt == 0 and reason != "configuration" and not br.probing:
                        await asyncio.sleep(0.08 + random.random() * 0.06)
                        continue
                    br.fail()
                    break
                except Reject as exc:
                    trace["attempts"].append([p, exc.code])
                    br.probing = False
                    raise
                except BaseException:
                    br.probing = False
                    raise
                else:
                    self.speed[p] = (
                        0.8 * self.speed[p] + 0.2 * (time.perf_counter() - start) * 1000
                    )
                    trace["attempts"].append([p, "ok"])
                    trace["provider"] = p
                    trace["model"] = cfg.MODELS[p]
                    if not stream:
                        br.success()
                    return p, result
        raise Reject("providers_unavailable", 503)
