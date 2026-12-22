"""Exercise settlement and model identity with a disposable ledger and no network."""

import asyncio
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from app import config as cfg
from app.guards import Reject
from app.upstream import Router


class Safety(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        data = patch.object(cfg, "DATA", Path(folder.name))
        data.start()
        cls.addClassCleanup(data.stop)
        from app import store

        # Never initialize a connection another import opened on the user's files.
        db_path = store.db.execute("pragma database_list").fetchone()["file"]
        if not Path(db_path).parent.samefile(folder.name):
            raise RuntimeError("The test requires an isolated store")
        cls.addClassCleanup(store.db.close)
        store.init()
        from app import gateway

        cls.gateway = gateway
        cls.team = store.create("Unit tests")
        cls.store = store
        cls.seed = sqlite3.connect(":memory:")
        cls.addClassCleanup(cls.seed.close)
        store.db.backup(cls.seed)

    def setUp(self):
        # Restore only this class's disposable database. The platform cap sums
        # every team's usage, including charges written by earlier test cases.
        self.seed.backup(self.store.db)

    def test_live_credentials(self):
        with (
            patch.object(cfg, "MOCK", False),
            patch.object(cfg, "ADMIN", "a" * 36),
            patch("app.config.secret", return_value="same"),
        ):
            with self.assertRaises(SystemExit):
                cfg.check()

    def test_refund_boundary(self):
        from app.agent import execute

        for days, expected in [(7, "refunded"), (8, "ineligible")]:
            oid = f"boundary-{days}"
            self.store.db.execute(
                "insert into orders values(?,123,'delivered',?,0)", (oid, days)
            )
            result = execute("refund_order", oid)
            self.assertEqual(result["decision"], expected)
            self.assertEqual(result["amount"], 123)
        self.assertEqual(execute("refund_order", "boundary-7")["decision"], "already_refunded")

    async def test_platform_holds(self):
        with patch.object(cfg, "CAP", 100):
            self.assertIsNone(await self.store.reserve("one", self.team, 10, 80))
            other = self.store.create("Another team")
            self.assertEqual(
                await self.store.reserve("two", other, 10, 21), "platform_budget_exceeded"
            )
            await self.store.settle("one", self.team, 0, 0)
            self.assertIsNone(await self.store.reserve("two", other, 10, 21))
            await self.store.settle("two", other, 0, 0)

    async def test_batched_cap_and_exactly_once_settlement(self):
        s = self.store
        team = s.create("Batch", token_budget=650)
        decisions = await asyncio.gather(
            *(s.reserve(str(i), team, 10, 20) for i in range(100))
        )
        self.assertEqual(decisions.count(None), 65)
        self.assertEqual(decisions.count("token_budget_exceeded"), 35)
        await asyncio.gather(*(
            s.settle(str(i), team, 5, 3)
            for i, reason in enumerate(decisions) if reason is None
            for _ in range(2)
        ))
        self.assertEqual(
            s.rows("select used,spent from teams where id=?", team),
            [{"used": 325, "spent": 195}],
        )
        self.assertFalse(s.db.in_transaction)
        self.assertEqual(s.rows("select * from reservations"), [])

    async def test_mixed_batch_rechecks_limits_after_settlement(self):
        s = self.store
        first = s.create("First", token_budget=10)
        other = s.create("Other")
        with patch.object(cfg, "CAP", 100):
            outcomes = await asyncio.gather(
                s.reserve("first", first, 10, 70),
                s.reserve("over_tokens", first, 1, 1),
                s.reserve("over_cap", other, 1, 31),
                s.settle("first", first, 4, 15),
                s.reserve("second", first, 6, 20),
                s.reserve("third", other, 1, 65),
                s.reserve("over_again", other, 1, 1),
            )
        self.assertEqual(outcomes, [
            None, "token_budget_exceeded", "platform_budget_exceeded",
            None, None, None, "platform_budget_exceeded",
        ])
        self.assertEqual(
            s.rows("select id from reservations order by id"),
            [{"id": "second"}, {"id": "third"}],
        )

    async def test_failed_group_rolls_back_before_dispatch(self):
        s = self.store
        outcomes = await asyncio.gather(
            s.reserve("duplicate", self.team, 1, 1),
            s.reserve("duplicate", self.team, 1, 1),
            return_exceptions=True,
        )
        self.assertTrue(all(isinstance(x, sqlite3.IntegrityError) for x in outcomes))
        self.assertEqual(s.rows("select * from reservations"), [])
        self.assertFalse(s.db.in_transaction)

    async def test_cancel_after_commit_releases_hold(self):
        s = self.store
        task = asyncio.create_task(s.reserve("cancel", self.team, 1, 1))
        await asyncio.sleep(0)
        # The flush is already queued. Cancel before the waiter gets control.
        asyncio.get_running_loop().call_soon(task.cancel)
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(s.rows("select * from reservations"), [])

    async def test_cancel_pending_receipt_still_charges(self):
        s = self.store
        team = s.create("Cancelled")
        await s.reserve("receipt", team, 10, 8)
        task = asyncio.create_task(s.settle("receipt", team, 7, 5))
        await asyncio.sleep(0)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(s.rows("select * from reservations"), [])
        self.assertEqual(s.rows("select used,spent from teams where id=?", team),
                         [{"used": 7, "spent": 5}])

    async def test_wrong_provider_cannot_score(self):
        from app.worker import evaluate

        def substitute(request):
            return httpx.Response(
                200,
                headers={"x-tomato-provider": "groq", "x-tomato-fallback": "false"},
                json={"choices": [{"message": {"content": "TRACK"}}]},
            )

        spec = {
            "versions": [{"version": 1, "template": "{{issue}}"}],
            "models": {"openai": cfg.MODELS["openai"]},
            "cases": [{"variables": {"issue": "Where?"}, "expected": "TRACK"}],
        }
        job = {"id": "pin", "spec": json.dumps(spec)}
        self.store.db.execute("insert into jobs(id) values('pin')")
        async with httpx.AsyncClient(transport=httpx.MockTransport(substitute)) as client:
            await evaluate(job, client)
        row = self.store.rows("select result from jobs where id='pin'")[0]
        score = json.loads(row["result"])[0]
        self.assertEqual((score["errors"], score["accuracy"]), (1, 0))

    async def call(self):
        c = self.gateway.Call()
        c.t.update(team=self.team, attempts=[["groq", "ok"]])
        await c.hold({"messages": [], "max_completion_tokens": 100}, ["groq"])
        return c

    async def test_stream_delivers_before_usage_and_settles_after_disconnect(self):
        gateway = self.gateway
        c = await self.call()
        q = asyncio.Queue()
        disconnected = asyncio.Event()

        async def events():
            yield {"choices": [{"delta": {"content": "early text"}}]}
            await disconnected.wait()
            yield {"choices": [], "usage": {
                "prompt_tokens": 12, "completion_tokens": 2, "total_tokens": 14,
            }}

        async def send(event):
            if event["type"] == "http.response.body":
                self.assertIn(b"early text", event["body"])
                self.assertTrue(event["more_body"])
                self.assertTrue(c.held)
                disconnected.set()
                raise BrokenPipeError()

        it = events()
        response = gateway.EventStream(gateway.read_queue(q))
        with (
            patch.object(gateway, "router", Router(None), create=True),
            patch.object(gateway, "sink", create=True) as sink,
        ):
            async with asyncio.timeout(2):
                await asyncio.gather(
                    gateway.pump(c, "groq", (await anext(it), it), q, True, True),
                    response({"type": "http"}, None, send),
                )
            sink.emit.assert_called_once()
        self.assertFalse(c.held)
        self.assertEqual(c.t["tokens"], 14)
        self.assertEqual(self.store.rows("select * from reservations"), [])

    async def test_interruption_after_output(self):
        gateway = self.gateway
        async def interrupted():
            yield {"choices": [{"delta": {"content": "partial"}}]}
            raise TimeoutError()

        c = await self.call()
        events = interrupted()
        q = asyncio.Queue()
        with (
            patch.object(gateway, "router", Router(None), create=True),
            patch.object(gateway, "sink", create=True) as sink,
        ):
            await gateway.pump(c, "groq", (await anext(events), events), q, True, True)
            sink.emit.assert_called_once()
        output = b"".join([chunk async for chunk in gateway.read_queue(q)])
        self.assertEqual(output.count(b"partial"), 1)
        self.assertIn(b"upstream_stream_incomplete", output)
        self.assertTrue(output.endswith(b"data: [DONE]\n\n"))
        self.assertEqual((c.t["status"], c.t["tokens"]), (502, 0))
        self.assertEqual(self.store.rows("select * from reservations"), [])

    async def test_usage_without_choice(self):
        c = await self.call()
        usage = {"prompt_tokens": 12, "completion_tokens": 2, "total_tokens": 14}
        with self.assertRaises(Reject) as caught:
            await c.settle_reply("groq", {"usage": usage, "choices": []})
        self.assertEqual(caught.exception.status, 502)
        self.assertEqual(c.t["tokens"], 14)
        self.assertEqual(self.store.rows("select * from reservations"), [])
