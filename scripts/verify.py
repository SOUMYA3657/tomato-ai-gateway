"""Black-box acceptance checks. Supply the origin, without /v1. No credentials printed."""

import argparse
import json
import time

import httpx


def verify(c, mode):
    health = c.get("/healthz").raise_for_status().json()
    assert health["ready"] and health["mode"] == mode, f"Expected {mode} deployment"
    assert health["hooks"], "Turn on ENABLE_EVAL_HOOKS"
    print("Mode:", mode)
    providers = c.get("/api/eval/providers").raise_for_status().json()["providers"]
    assert len(providers) >= 2

    def issue(**options):
        return (
            c.post("/api/eval/team", json=options).raise_for_status().json()["api_key"]
        )

    key = issue(blocked_topics=["forbidden_topic"])

    def chat(
        text="What is the capital of France?",
        model="auto",
        token=key,
        chaos=None,
        **kwargs,
    ):
        headers = {"Authorization": "Bearer " + token}
        if chaos:
            headers["X-Tomato-Chaos"] = "fail-provider=" + chaos
        return c.post(
            "/v1/chat/completions",
            headers=headers,
            json={
                "model": model,
                "messages": [{"role": "user", "content": text}],
                **kwargs,
            },
        )

    assert chat(token="invalid").status_code == 401
    assert chat("forbidden_topic").status_code == 403
    assert chat(token=issue(budget_inr=0)).status_code == 429
    assert chat(token=issue(rpm=0)).status_code == 429
    print("Auth, blocked topic and limits passed")
    tool = {
        "type": "function",
        "function": {
            "name": "lookup_order",
            "description": "Look up a mock order",
            "parameters": {
                "type": "object",
                "properties": {"order_id": {"type": "string"}},
                "required": ["order_id"],
                "additionalProperties": False,
            },
        },
    }
    for p in providers:
        model = health["models"][p]
        res = chat(
            "Use lookup_order for order T101",
            model=model,
            tools=[tool],
            tool_choice="required",
        ).raise_for_status()
        assert (
            res.headers["x-tomato-provider"] == p
            and res.headers["x-tomato-fallback"] == "false"
        ), f"{p} silently failed over"
        msg = res.json()
        assert (
            msg["usage"]["total_tokens"] > 0
            and msg["choices"][0]["message"]["tool_calls"][0]["function"]["name"]
            == "lookup_order"
        )
        res = chat(
            "Reply with OK.",
            model=model,
            stream=True,
            stream_options={"include_usage": True},
        ).raise_for_status()
        assert res.headers["x-tomato-provider"] == p and res.text.strip().endswith(
            "data: [DONE]"
        )
        events = [
            json.loads(x[6:]) for x in res.text.splitlines() if x.startswith("data: {")
        ]
        assert not any("error" in e for e in events) and any(
            (e.get("usage") or {}).get("total_tokens", 0) > 0 for e in events
        )
        res = chat("Say OK", model=model, chaos=p).raise_for_status()
        assert (
            res.headers["x-tomato-provider"] != p
            and res.headers["x-tomato-fallback"] == "true"
        )
        print(p, model, "tool, SSE usage and forced fallback passed")
    first = chat(model="unknown-test-model").raise_for_status()
    assert first.headers["x-tomato-cache"] == "miss"
    assert (
        chat("Please what is the capital of France?").headers["x-tomato-cache"] == "hit"
    )
    assert chat(token=issue()).headers["x-tomato-cache"] == "miss"
    schema = {
        "type": "object",
        "properties": {"ok": {"type": "boolean"}},
        "required": ["ok"],
        "additionalProperties": False,
    }
    r = chat(
        "Return a JSON object with ok set to true.",
        response_format={
            "type": "json_schema",
            "json_schema": {"name": "flag", "schema": schema},
        },
    ).raise_for_status()
    assert json.loads(r.json()["choices"][0]["message"]["content"]) == {"ok": True}
    print("Semantic cache, isolation, schema passed")
    agent = c.post("/api/refund/T102").raise_for_status().json()
    assert agent["steps"][-1]["result"]["decision"] == "ineligible"
    for _ in range(20):
        ids = {r["id"] for r in c.get("/api/metrics").json()["recent"]}
        if set(agent["traces"]) <= ids:
            break
        time.sleep(0.25)
    else:
        raise AssertionError("Missing agent traces")
    print("Refund, tools and trace visibility passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("url")
    parser.add_argument(
        "--live",
        action="store_true",
        help="Expect real providers. Makes billable calls.",
    )
    args = parser.parse_args()
    with httpx.Client(base_url=args.url.rstrip("/"), trust_env=False, timeout=180) as c:
        verify(c, "live" if args.live else "mock")
