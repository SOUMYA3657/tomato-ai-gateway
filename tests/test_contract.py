import concurrent.futures
import json
import time
import unittest

from .harness import server


def auth(k):
    return {"Authorization": "Bearer " + k}


class Contracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ctx = server()
        cls.c, key = cls.ctx.__enter__()
        cls.a = auth(key)

    @classmethod
    def tearDownClass(cls):
        cls.ctx.__exit__(None, None, None)

    def team(self, **options):
        r = self.c.post("/api/eval/team", json=options)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["api_key"]

    def chat(self, k, text="What is the capital of France?", chaos=None, **extra):
        headers = auth(k)
        if chaos:
            headers["X-Tomato-Chaos"] = "fail-provider=" + chaos
        return self.c.post(
            "/v1/chat/completions",
            json={
                "messages": [{"role": "user", "content": text}],
                "model": "auto",
                **extra,
            },
            headers=headers,
        )

    def test_mcp(self):
        for method in ("initialize", "tools/list", "tools/call"):
            body = {
                "jsonrpc": "2.0",
                "method": method,
                "id": 1,
                "params": {"name": "top_spender_yesterday"},
            }
            res = self.c.post("/mcp", json=body)
            self.assertIn("result", res.json())
        self.assertIn("Asia/Kolkata", res.text)
        self.assertEqual(
            self.c.post(
                "/mcp", json=body, headers={"Origin": "https://example.org"}
            ).status_code,
            403,
        )

    def test_hooks_auth(self):
        self.assertEqual(
            self.c.get("/api/eval/providers").json(), {"providers": ["groq", "openai"]}
        )
        self.assertIn("api_key", self.c.post("/api/eval/team").json())
        self.assertEqual(self.chat("bad").status_code, 401)
        self.assertEqual(self.c.get("/api/admin").status_code, 401)

    def test_fallback(self):
        k = self.team()
        self.assertEqual(
            self.chat(k, model="unknown").headers["x-tomato-provider"], "groq"
        )
        for p, alt in [("groq", "openai"), ("openai", "groq")]:
            r = self.chat(k, model=p, chaos=p)
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(r.headers["x-tomato-provider"], alt)
            self.assertEqual(r.headers["x-tomato-fallback"], "true")

    def test_stream_tools(self):
        k = self.team()
        tools = [
            {
                "type": "function",
                "function": {
                    "name": "ping",
                    "parameters": {"type": "object", "properties": {}},
                },
            }
        ]
        for p in ("groq", "openai"):
            r = self.chat(k, tools=tools, model=p)
            self.assertEqual(
                r.json()["choices"][0]["message"]["tool_calls"][0]["function"]["name"],
                "ping",
            )
            r = self.chat(
                k,
                tools=tools,
                model=p,
                stream=True,
                stream_options={"include_usage": True},
            )
            self.assertTrue(r.text.endswith("data: [DONE]\n\n"), r.text)
            events = [
                json.loads(l[6:])
                for l in r.text.splitlines()
                if l.startswith("data: {")
            ]
            self.assertEqual(events[-1]["usage"]["total_tokens"], 24)
            self.assertIn("tool_calls", events[1]["choices"][0]["delta"])

    def test_limits(self):
        k = self.team(rpm=1)
        self.assertEqual(self.chat(k).status_code, 200)
        self.assertEqual(self.chat(k).status_code, 429)
        for options in (dict(budget_inr=0), dict(token_budget=5)):
            self.assertEqual(self.chat(self.team(**options)).status_code, 429)

    def test_tool_history_and_encoded_pii(self):
        k = self.team(blocked_topics=["gambling"])
        data = json.dumps({"customer": {"phone": "९८७६५४३२१०", "email": "a@x.org"}})
        history = [
            {"role": "user", "content": "Check my order"},
            {"role": "assistant", "content": None, "tool_calls": [{
                "id": "demo", "type": "function",
                "function": {"name": "lookup", "arguments": data},
            }]},
            {"role": "tool", "tool_call_id": "demo", "content": data},
        ]
        reply = self.chat(k, messages=history).raise_for_status().json()
        text = reply["choices"][0]["message"]["content"]
        self.assertIn("[PHONE]", text)
        self.assertIn("[EMAIL]", text)
        history[-1]["content"] = '{"topic":"gambl\\u0069ng"}'
        self.assertEqual(self.chat(k, messages=history).status_code, 403)
        history[-1]["tool_call_id"] = "different"
        self.assertEqual(self.chat(k, messages=history).status_code, 400)
        self.assertEqual(self.chat(k, messages=history[:-1]).status_code, 400)

    def test_cache_context(self):
        k = self.team()
        question = {"role": "user", "content": "What is the capital of France?"}
        self.assertEqual(self.chat(k).headers["x-tomato-cache"], "miss")
        for messages in (
            [{"role": "system", "content": "In Hindi"}, question],
            [dict(question, name="customer")],
        ):
            self.assertEqual(self.chat(k, messages=messages).headers["x-tomato-cache"], "bypass")
        self.assertEqual(self.chat(k, max_tokens=50).headers["x-tomato-cache"], "miss")
        self.assertEqual(self.chat(k, chaos="openai").headers["x-tomato-cache"], "bypass")

    def test_accounting(self):
        r = self.c.post(
            "/api/admin/teams",
            headers=self.a,
            json={
                "name": "finance",
                "token_budget": 3000,
                "routes": {"code": "quality"},
            },
        ).json()
        k = r["api_key"]
        reply = self.chat(k, route="code")
        self.assertEqual(reply.headers["x-tomato-provider"], "openai")
        data = next(
            t
            for t in self.c.get("/api/admin", headers=self.a).json()["teams"]
            if t["id"] == r["id"]
        )
        self.assertEqual(data["used"], 24)
        self.assertAlmostEqual(data["spent"], 85 * (17 * 0.75 + 7 * 4.5) / 1e6)
        self.c.delete("/api/admin/keys/" + r["id"] + "/" + k[-6:], headers=self.a)
        self.assertEqual(self.chat(k).status_code, 401)

    def test_default_route_override_does_not_affect_other_routes(self):
        team = self.c.post(
            "/api/admin/teams",
            headers=self.a,
            json={"name": "Routing", "policy": "cheapest", "routes": {"default": "quality"}},
        ).raise_for_status().json()
        k = team["api_key"]
        self.assertEqual(self.chat(k).headers["x-tomato-provider"], "openai")
        self.assertEqual(self.chat(k, route="other").headers["x-tomato-provider"], "groq")

    def test_concurrent_reservations(self):
        k = self.team(token_budget=1400)
        with concurrent.futures.ThreadPoolExecutor(10) as pool:
            statuses = list(
                pool.map(
                    lambda i: self.chat(k, "Check order " + str(i)).status_code,
                    range(10),
                )
            )
        self.assertIn(200, statuses)
        self.assertIn(429, statuses)
        self.assertEqual(self.chat(k, "After settle").status_code, 200)

    def test_guardrails(self):
        k = self.team(blocked_topics=["gambling"])
        r = self.chat(
            k,
            "+91 9876543210  a@x.org  1234-5678-9012  ABCDE1234F  मेरा नाम राम कुमार है। ९८७६५४३२१०",
        )
        text = r.json()["choices"][0]["message"]["content"]
        for value in ("[PHONE]", "[EMAIL]", "[AADHAAR]", "[PAN]", "[NAME]"):
            self.assertIn(value, text)
        self.assertNotIn("९८७", text)
        self.assertEqual(self.chat(k, "GAMBLING").status_code, 403)
        time.sleep(0.1)
        metrics = self.c.get("/api/metrics").text
        self.assertNotIn("9876543210", metrics)
        self.assertNotIn(k, metrics)

    def test_repair(self):
        k = self.team()
        schema = {
            "type": "json_schema",
            "json_schema": {
                "name": "check",
                "schema": {
                    "type": "object",
                    "required": ["ok"],
                    "properties": {"ok": {"type": "boolean"}},
                },
            },
        }
        r = self.chat(k, response_format=schema)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.headers["x-tomato-repair"], "true")
        self.assertEqual(
            json.loads(r.json()["choices"][0]["message"]["content"]), {"ok": True}
        )
        self.assertIn("[DONE]", self.chat(k, response_format=schema, stream=True).text)
        schema["json_schema"]["schema"]["required"] = ["missing"]
        self.assertEqual(self.chat(k, response_format=schema).status_code, 422)

    def test_expiry(self):
        k = self.c.post(
            "/api/admin/teams", headers=self.a, json={"name": "Short cache", "ttl": 1}
        ).json()["api_key"]
        self.assertEqual(self.chat(k).headers["x-tomato-cache"], "miss")
        self.assertEqual(self.chat(k).headers["x-tomato-cache"], "hit")
        time.sleep(1.1)
        self.assertEqual(self.chat(k).headers["x-tomato-cache"], "miss")

    def test_key_scope(self):
        team = self.c.post(
            "/api/admin/teams", headers=self.a, json={"name": "Support", "rpm": 1}
        ).json()
        first = team["api_key"]
        second = self.c.post("/api/admin/keys/" + team["id"], headers=self.a).json()[
            "api_key"
        ]
        self.assertEqual(self.chat(first).status_code, 200)
        self.assertEqual(self.chat(first).status_code, 429)
        self.assertEqual(self.chat(second).status_code, 200)

    def test_semantic_isolation(self):
        k = self.team()
        self.assertEqual(self.chat(k).headers["x-tomato-cache"], "miss")
        r = self.chat(k, "Please what is the capital of France?")
        self.assertEqual(r.headers["x-tomato-cache"], "hit")
        self.assertEqual(r.json()["usage"]["total_tokens"], 0)
        self.assertEqual(self.chat(self.team()).headers["x-tomato-cache"], "miss")
        for q in (
            "What is the capital of Spain?",
            "What is NOT the capital of France?",
            "Where is order 124?",
            "My email is a@b.org",
        ):
            self.assertNotEqual(self.chat(k, q).headers["x-tomato-cache"], "hit")

    def test_agent(self):
        for order, decision in [
            ("T101", "refunded"),
            ("T101", "already_refunded"),
            ("T102", "ineligible"),
            ("T103", "ineligible"),
        ]:
            r = self.c.post("/api/refund/" + order).json()
            self.assertEqual(r["steps"][-1]["result"]["decision"], decision)
            self.assertEqual(len(r["traces"]), 3)
            trace = self.c.get("/api/traces/" + r["traces"][0]).raise_for_status().json()
            self.assertEqual(trace["id"], r["traces"][0])
            self.assertEqual(trace["route"], "refund")
            self.assertNotIn(order, json.dumps(trace))

    def test_prompt_eval(self):
        k = self.team()

        def current():
            response = self.chat(
                k,
                prompt={
                    "name": "triage",
                    "variables": {"issue": "Half the items were missing."},
                },
            )
            return response.json()["choices"][0]["message"]["content"]

        self.assertEqual(current(), "TRACK")
        self.c.post("/api/admin/prompts/triage/2", headers=self.a).raise_for_status()
        self.assertEqual(current(), "REFUND")
        r = self.c.post(
            "/api/admin/runs",
            headers=self.a,
            json={"name": "triage", "dataset": "support"},
        ).json()
        for _ in range(80):
            jobs = self.c.get("/api/runs").json()
            if jobs[0]["status"] == "done":
                break
            time.sleep(0.1)
        self.assertEqual(jobs[0]["id"], r["id"])
        self.assertEqual(len(jobs[0]["result"]), 4)
        self.assertEqual([x["accuracy"] for x in jobs[0]["result"]], [0.75, 0.75, 1, 1])
        ids = [rid for row in jobs[0]["result"] for rid in row["traces"]]
        self.assertEqual(len(set(ids)), 16)
        self.c.post("/api/admin/prompts/triage/1", headers=self.a).raise_for_status()
        self.assertEqual(current(), "TRACK")

    def test_experiments(self):
        for prop, arm in [("ab", "B"), ("shadow", "shadow")]:
            k = self.c.post(
                "/api/admin/teams",
                headers=self.a,
                json={"name": "experiment", prop: 100},
            ).json()["api_key"]
            self.chat(k)
            time.sleep(0.2)
            self.assertIn(
                arm,
                [r["label"] for r in self.c.get("/api/metrics").json()["experiments"]],
            )


class Disabled(unittest.TestCase):
    def test_disabled(self):
        with server(False) as (c, admin):
            self.assertEqual(c.post("/api/eval/team").status_code, 404)
            self.assertEqual(c.get("/api/eval/providers").status_code, 404)
            key = c.post("/api/admin/teams", headers=auth(admin), json={"name": "Offline"}).json()["api_key"]
            r = c.post(
                "/v1/chat/completions",
                headers={**auth(key), "X-Tomato-Chaos": "fail-provider=groq"},
                json={"model": "groq", "messages": [{"role": "user", "content": "Ping"}]},
            )
            self.assertEqual(r.headers["x-tomato-provider"], "groq")
