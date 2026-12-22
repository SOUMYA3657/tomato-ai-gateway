"""Stateless, JSON-response MCP endpoint. Only anonymized spend summaries are exposed."""

import json
import time

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from . import store, telemetry

router = APIRouter()
TOOL = dict(
    name="top_spender_yesterday",
    description="Return the highest-spending team for the previous calendar day in India, using recorded traces.",
    inputSchema={"type": "object", "properties": {}, "additionalProperties": False},
)


def top():
    end = (time.time() + 19800) // 86400 * 86400 - 19800
    con = telemetry.setup()
    try:
        totals = {}
        for row in con.execute(
            "select body from traces where ts>=? and ts<?", (end - 86400, end)
        ):
            t = json.loads(row[0])
            if t.get("team") and t["inr"] > 0:
                totals[t["team"]] = totals.get(t["team"], 0) + t["inr"]
    finally:
        con.close()
    if not totals:
        return {"team": None, "inr": 0, "timezone": "Asia/Kolkata"}
    k = max(totals, key=totals.get)
    service = store.rows("select name from services where team=?", k)
    return {
        "team": service[0]["name"] if service else "Team " + k[:6],
        "inr": round(totals[k], 9),
        "timezone": "Asia/Kolkata",
    }


@router.post("/mcp")
async def mcp(req: Request):
    if req.headers.get("origin"):
        return Response(status_code=403)
    try:
        body = await req.json()
    except ValueError:
        return JSONResponse(
            {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "Parse error"},
            },
            400,
        )
    if not isinstance(body, dict) or body.get("jsonrpc") != "2.0":
        return Response(status_code=400)
    if "id" not in body:
        return Response(status_code=202)
    base = {"jsonrpc": "2.0", "id": body["id"]}
    method = body.get("method")
    params = body.get("params", {})
    if not isinstance(params, dict):
        return Response(status_code=400)
    if method == "initialize":
        result = dict(
            protocolVersion="2025-06-18",
            capabilities={"tools": {"listChanged": False}},
            serverInfo={"name": "tomato-spend", "version": "1.0.0"},
        )
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": [TOOL]}
    elif (
        method == "tools/call"
        and params.get("name") == TOOL["name"]
        and not params.get("arguments")
    ):
        result = {
            "content": [{"type": "text", "text": json.dumps(top())}],
            "isError": False,
        }
    else:
        return dict(
            **base,
            error={
                "code": -32602 if method == "tools/call" else -32601,
                "message": "Unknown method or invalid arguments",
            },
        )
    return dict(**base, result=result)
