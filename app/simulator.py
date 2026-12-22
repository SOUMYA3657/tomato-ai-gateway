"""Deterministic offline provider for contract tests. Never selected in live mode."""

import asyncio
import json
import secrets
import time


def answer(p, body):
    msgs = body["messages"]
    text = msgs[-1]["content"] or ""
    tools = body.get("tools") or []
    msg = {
        "role": "assistant",
        "content": "Offline response from " + p + ". " + text[:240],
    }
    if tools and body.get("tool_choice") != "none":
        choice = body.get("tool_choice")
        if isinstance(choice, dict):
            name = choice["function"]["name"]
            tool = {t["function"]["name"]: t["function"] for t in tools}[name]
        else:
            tool = tools[0]["function"]
        args = (
            {
                "order_id": next(
                    m["content"] for m in msgs if m["role"] == "user"
                ).split()[-1]
            }
            if "order_id" in tool.get("parameters", {}).get("properties", {})
            else {}
        )
        msg = {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_" + secrets.token_hex(5),
                    "type": "function",
                    "function": {"name": tool["name"], "arguments": json.dumps(args)},
                }
            ],
        }
    elif msgs[-1]["role"] == "tool":
        msg["content"] = "Order resolution: " + text
    elif text.startswith("Repair the previous"):
        msg["content"] = '{"ok":true}'
    elif "Issue: " in text:
        issue = text.split("Issue: ")[-1].lower()
        msg["content"] = (
            "REFUND"
            if "money" in issue or ("missing" in issue and "reimbursement" in text)
            else "TRACK"
        )
    elif "capital of france" in text.lower():
        msg["content"] = "Paris"
    usage = {"prompt_tokens": 17, "completion_tokens": 7, "total_tokens": 24}
    return dict(
        id="chatcmpl-" + secrets.token_hex(8),
        object="chat.completion",
        created=int(time.time()),
        model=body["model"],
        choices=[
            dict(
                index=0,
                message=msg,
                finish_reason="tool_calls" if msg.get("tool_calls") else "stop",
            )
        ],
        usage=usage,
    )


async def chunks(reply, delay=0):
    base = {k: v for k, v in reply.items() if k not in ("choices", "usage")}
    base["object"] = "chat.completion.chunk"
    choice = reply["choices"][0]
    msg = choice["message"]

    def delta(d, finish=None):
        return dict(**base, choices=[dict(index=0, delta=d, finish_reason=finish)])

    yield delta({"role": "assistant"})
    if msg.get("tool_calls"):
        for i, call in enumerate(msg["tool_calls"]):
            yield delta({"tool_calls": [dict(call, index=i)]})
    else:
        text = msg.get("content") or ""
        for i in range(0, len(text), 24):
            if delay:
                await asyncio.sleep(delay)
            yield delta({"content": text[i : i + 24]})
    yield delta({}, choice["finish_reason"])
    yield dict(**base, choices=[], usage=reply["usage"])
