"""The model requests tools. The application enforces every order transition."""

import json

import httpx
from fastapi import HTTPException

from . import config as cfg
from . import store as s


def tool(name, desc):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": desc,
            "parameters": {
                "type": "object",
                "properties": {"order_id": {"type": "string"}},
                "required": ["order_id"],
                "additionalProperties": False,
            },
        },
    }


def execute(name, oid):
    with s.write():
        order = s.rows("select * from orders where id=?", oid)[0]
        if name == "refund_order":
            changed = s.db.execute(
                "update orders set refunded=1 where id=? and status='delivered' and days<=7 and refunded=0",
                (oid,),
            ).rowcount
            order["decision"] = (
                "refunded"
                if changed
                else ("already_refunded" if order["refunded"] else "ineligible")
            )
            order["refunded"] = bool(changed or order["refunded"])
        return order


async def resolve(oid):
    if not s.rows("select 1 from orders where id=?", oid):
        raise HTTPException(404, "Unknown mock order")
    history = [
        {
            "role": "system",
            "content": "You resolve mock refunds. Use the supplied tool exactly once per turn. The database decision is binding. Never invent amounts. When no tool is offered, explain the last decision briefly in INR.",
        },
        {"role": "user", "content": "Please check and refund order " + oid},
    ]
    steps = []
    ids = []
    async with httpx.AsyncClient(timeout=100, trust_env=False) as client:
        for spec in [
            tool("lookup_order", "Read an order by ID"),
            tool(
                "refund_order",
                "Request a refund. Only delivered orders within seven days are eligible.",
            ),
            None,
        ]:
            payload = dict(
                model="auto",
                messages=history,
                route="refund",
                max_completion_tokens=1024,
            )
            if spec:
                payload.update(tools=[spec], tool_choice="required")
            try:
                res = await client.post(
                    cfg.BASE + "/v1/chat/completions",
                    headers={
                        "Authorization": "Bearer " + cfg.internal("Refund desk"),
                        "Cache-Control": "no-cache",
                    },
                    json=payload,
                )
            except httpx.HTTPError:
                raise HTTPException(503, "Gateway unavailable")
            if res.status_code != 200:
                raise HTTPException(
                    res.status_code, "Gateway rejected the agent turn. Check traces."
                )
            ids.append(res.headers["x-request-id"])
            msg = res.json()["choices"][0]["message"]
            if not spec:
                if not msg.get("content"):
                    raise HTTPException(502, "Empty agent summary")
                return {"steps": steps, "answer": msg["content"], "traces": ids}
            calls = msg.get("tool_calls", [])
            name = spec["function"]["name"]
            try:
                if (
                    len(calls) != 1
                    or calls[0]["function"]["name"] != name
                    or json.loads(calls[0]["function"]["arguments"])
                    != {"order_id": oid}
                ):
                    raise ValueError()
            except (ValueError, KeyError, TypeError):
                raise HTTPException(502, "Tool request did not match authorized order")
            result = execute(name, oid)
            steps.append({"tool": name, "result": result})
            history.extend(
                [
                    {"role": "assistant", "content": None, "tool_calls": calls},
                    {
                        "role": "tool",
                        "tool_call_id": calls[0]["id"],
                        "content": json.dumps(result),
                    },
                ]
            )
