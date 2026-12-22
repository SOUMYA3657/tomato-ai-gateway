import time
import unittest

from app.guards import Reject, redact, schema_for
from app.upstream import Circuit, Retry, Router, event_lines


class Resilience(unittest.IsolatedAsyncioTestCase):
    async def test_fragmented_and_coalesced_events(self):
        class Content:
            async def iter_any(self):
                yield b": heartbeat\r\n\r\nda"
                yield b'ta: {"choices":[{"delta":{"content":"\xe2'
                yield b'\x82\xac"}}]}\r\n\r\ndata: {"x_groq":{"usage":{"total_tokens":3}}}\n\n'
                yield b"data: [DONE]"

        class Response:
            content = Content()
            closed = False

            def close(self):
                self.closed = True

        response = Response()
        parts = [part async for part in Router(None).events(response)]
        self.assertEqual(parts[0]["choices"][0]["delta"]["content"], "€")
        self.assertEqual(parts[1], {"usage": {"total_tokens": 3}})
        self.assertTrue(response.closed)

    async def test_bounded_event_buffer(self):
        class Content:
            async def iter_any(self):
                yield b"data: "
                yield b"x" * (128 * 1024)

        with self.assertRaises(Retry):
            await anext(event_lines(Content()))

    async def test_outages(self):
        for failure in (Retry("429"), Retry("503"), TimeoutError()):
            router = Router(None)
            calls = []

            async def attempt(p, body, stream):
                calls.append(p)
                if p == "groq":
                    raise failure
                return {"usage": {}}

            router.attempt = attempt
            for _ in range(3):
                t = {"attempts": []}
                p, _ = await router.dispatch(["groq", "openai"], {}, False, None, t)
                self.assertEqual(p, "openai")
                self.assertTrue(t["fallback"])
            self.assertEqual(calls.count("groq"), 6)
            self.assertEqual(router.breakers["groq"].state(), "open")
            await router.dispatch(["groq", "openai"], {}, False, None, {"attempts": []})
            self.assertEqual(calls.count("groq"), 6)

    async def test_single_probe(self):
        b = Circuit()
        for _ in range(3):
            b.fail()
        self.assertFalse(b.allow())
        b.until = time.monotonic() - 1
        self.assertTrue(b.allow())
        self.assertFalse(b.allow())
        b.success()
        self.assertEqual(b.state(), "closed")
        self.assertTrue(b.allow())

    async def test_chaos_scoped(self):
        r = Router(None)
        with self.assertRaises(Reject):
            await r.dispatch(["groq"], {}, False, "groq", {"attempts": []})
        self.assertEqual(r.breakers["groq"].failures, 0)

    async def test_private(self):
        self.assertEqual(redact("कॉल करें ९८७६५४३२१०"), "कॉल करें [PHONE]")
        with self.assertRaises(Reject):
            schema_for(
                {
                    "response_format": {
                        "type": "json_schema",
                        "json_schema": {"schema": {"$ref": "https://invalid.example"}},
                    }
                }
            )

    async def test_policy(self):
        r = Router(None)
        r.speed["openai"] = 22
        self.assertEqual(r.order("auto", "fastest", 100, 100)[0], "openai")
        self.assertEqual(r.order("auto", "quality", 100, 100)[0], "openai")
        self.assertEqual(r.order("auto", "cheapest", 100, 100)[0], "groq")
