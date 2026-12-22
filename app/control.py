import asyncio
import hmac
import json
import re
import secrets
import time
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from . import agent, telemetry
from . import config as cfg
from . import store as s
from .guards import Reject, clean, redact, render
from .mcp_api import router as mcp_router


async def heart():
    while True:
        s.beat("control")
        await asyncio.sleep(4)


@asynccontextmanager
async def life(app):
    global traces
    traces = telemetry.setup()
    task = asyncio.create_task(heart())
    yield
    task.cancel()
    traces.close()


app = FastAPI(lifespan=life, openapi_url=None, docs_url=None, redoc_url=None)

app.include_router(mcp_router)


@app.exception_handler(RequestValidationError)
async def invalid(req, e):
    return JSONResponse(
        {"detail": "Invalid settings. Check field names, ranges and JSON types."}, 422
    )


def authorized(req):
    return hmac.compare_digest(
        req.headers.get("authorization", "").encode(), ("Bearer " + cfg.ADMIN).encode()
    )


async def admin(req: Request):
    if not authorized(req):
        raise HTTPException(401, "Admin token required")


async def hooks():
    if not cfg.HOOKS:
        raise HTTPException(404)


@app.get("/")
async def home():
    return FileResponse("web/index.html")


@app.get("/app.js")
async def js():
    return FileResponse("web/app.js", media_type="text/javascript")


@app.get("/style.css")
async def css():
    return FileResponse("web/style.css")


class Trial(BaseModel):
    rpm: int = Field(default=60, ge=0, le=10000)
    budget_inr: float = Field(default=10, ge=0, le=1000000)
    blocked_topics: list[str] = Field(default_factory=list, max_length=100)
    token_budget: int = Field(default=100000, ge=0, le=1000000000)


Policy = Literal["cheapest", "fastest", "quality"]


class Team(Trial):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=48)
    policy: Policy = "cheapest"
    threshold: float = Field(default=0.91, ge=0, le=1)
    ttl: int = Field(default=600, ge=0, le=86400)
    ab: int = Field(default=0, ge=0, le=100)
    shadow: int = Field(default=0, ge=0, le=100)
    routes: dict[str, Policy] = {}


def settings(t):
    if t.ab and t.shadow:
        raise HTTPException(400, "Choose one experiment at a time")
    if any(not re.fullmatch("[a-zA-Z_-]{1,40}", r) for r in t.routes):
        raise HTTPException(400, "Invalid route")
    return clean(t.model_dump(exclude={"routes"}))


def routes(team, t):
    s.db.execute("delete from routes where team=?", (team,))
    s.db.executemany(
        "insert into routes values(?,?,?)", [(team, k, p) for k, p in t.routes.items()]
    )


@app.post("/api/eval/team", dependencies=[Depends(hooks)])
async def trial(t: Trial = Trial()):
    with s.write():
        team = s.create("Trial " + secrets.token_hex(3), **clean(t.model_dump()))
        return {"api_key": s.issue(team)}


@app.get("/api/eval/providers", dependencies=[Depends(hooks)])
async def providers():
    return {"providers": list(cfg.MODELS)}


@app.get("/api/metrics")
async def stats(period: Literal["24h", "yesterday"] = "24h"):
    end = time.time()
    if period == "yesterday":
        end = (end + 19800) // 86400 * 86400 - 19800
    report = telemetry.report(traces, end - 86400, end)
    report["names"] = {
        r["id"]: (r["name"] if r["service"] else "Team " + r["id"][:6])
        for r in s.rows(
            "select t.*,s.name service from teams t left join services s on t.id=s.team"
        )
    }
    return report


@app.get("/api/traces/{rid}")
async def trace(rid: str):
    row = traces.execute("select body from traces where id=?", (rid,)).fetchone()
    if not row:
        raise HTTPException(404, "Trace unavailable. A recent trace may still be queued.")
    return json.loads(row[0])


@app.get("/api/orders")
async def orders():
    return s.rows("select * from orders order by id")


@app.post("/api/refund/{oid}")
async def refund(oid: str):
    return await agent.resolve(oid)


@app.post("/api/admin/reset", dependencies=[Depends(admin)])
async def reset():
    s.db.execute("update orders set refunded=0")
    return {"ok": True}


@app.get("/api/admin", dependencies=[Depends(admin)])
async def dashboard():
    teams = s.rows("select * from teams order by rowid desc")
    for r in teams:
        r["keys"] = s.rows("select suffix,active from keys where team=?", r["id"])
        r["routes"] = {
            x["route"]: x["policy"]
            for x in s.rows("select * from routes where team=?", r["id"])
        }
        r["service"] = bool(s.rows("select 1 from services where team=?", r["id"]))
        r["blocked_topics"] = json.loads(r.pop("blocked"))
        r["budget_inr"] = r.pop("budget") / cfg.UNIT
        r["spent"] /= cfg.UNIT
    return {
        "teams": teams,
        "cap": cfg.CAP / cfg.UNIT,
        "prompts": s.rows("select * from prompts order by name,version"),
        "datasets": s.rows("select * from datasets"),
        "jobs": jobs_list(),
    }


@app.post("/api/admin/teams", dependencies=[Depends(admin)])
async def create(t: Team):
    with s.write():
        team = s.create(**settings(t))
        routes(team, t)
        return {"id": team, "api_key": s.issue(team)}


@app.put("/api/admin/teams/{team}", dependencies=[Depends(admin)])
async def update(team: str, t: Team):
    v = settings(t)
    with s.write():
        if not s.db.execute(
            "update teams set name=?,rpm=?,budget=?,token_budget=?,blocked=?,policy=?,threshold=?,ttl=?,ab=?,shadow=? where id=?",
            (
                v["name"],
                v["rpm"],
                round(t.budget_inr * cfg.UNIT),
                t.token_budget,
                json.dumps(v["blocked_topics"]),
                t.policy,
                t.threshold,
                t.ttl,
                t.ab,
                t.shadow,
                team,
            ),
        ).rowcount:
            raise HTTPException(404)
        routes(team, t)
    return {"ok": True}


@app.post("/api/admin/keys/{team}", dependencies=[Depends(admin)])
async def key(team: str):
    if not s.rows(
        "select 1 from teams where id=? and id not in (select team from services)", team
    ):
        raise HTTPException(404)
    return {"api_key": s.issue(team)}


@app.delete("/api/admin/keys/{team}/{suffix}", dependencies=[Depends(admin)])
async def revoke(team: str, suffix: str):
    return {
        "revoked": s.db.execute(
            "update keys set active=0 where team=? and suffix=? and team not in (select team from services)",
            (team, suffix),
        ).rowcount
    }


class Named(BaseModel):
    name: str = Field(pattern=r"^[a-zA-Z_-]{1,40}$")


class Prompt(Named):
    template: str = Field(min_length=1, max_length=4096)


@app.post("/api/admin/prompts", dependencies=[Depends(admin)])
async def add(t: Prompt):
    with s.write():
        version = s.db.execute(
            "select coalesce(max(version),0)+1 from prompts where name=?", (t.name,)
        ).fetchone()[0]
        s.db.execute(
            "insert into prompts values(?,?,?,?)",
            (t.name, version, redact(t.template), int(version == 1)),
        )
        return {"version": version}


@app.post("/api/admin/prompts/{name}/{version}", dependencies=[Depends(admin)])
async def promote(name: str, version: int):
    with s.write():
        if not s.rows(
            "select 1 from prompts where name=? and version=?", name, version
        ):
            raise HTTPException(404)
        s.db.execute(
            "update prompts set live=(version=?) where name=?", (version, name)
        )
    return {"live": version}


class Case(BaseModel):
    variables: dict[str, str]
    expected: str = Field(min_length=1, max_length=512)


class Dataset(Named):
    cases: list[Case] = Field(min_length=1, max_length=50)


@app.post("/api/admin/datasets", dependencies=[Depends(admin)])
async def dataset(t: Dataset):
    s.db.execute(
        "insert or replace into datasets values(?,?)",
        (t.name, json.dumps(clean(t.model_dump()["cases"]))),
    )
    return {"ok": True}


class Experiment(Named):
    dataset: str
    a: int = 1
    b: int = 2


@app.post("/api/admin/runs", dependencies=[Depends(admin)])
async def run(t: Experiment):
    versions = s.rows(
        "select version,template from prompts where name=? and version in (?,?)",
        t.name,
        t.a,
        t.b,
    )
    ds = s.rows("select cases from datasets where name=?", t.dataset)
    if len(versions) != 2 or not ds:
        raise HTTPException(400, "Select two distinct versions and a dataset")
    cases = json.loads(ds[0]["cases"])
    try:
        for v in versions:
            for case in cases:
                render(v["template"], case["variables"])
    except Reject:
        raise HTTPException(400, "Dataset variables do not match the template")
    jid = secrets.token_hex(8)
    spec = dict(
        name=t.name, dataset=t.dataset, versions=versions, cases=cases, models=cfg.MODELS
    )
    s.db.execute(
        "insert into jobs values(?,?,'queued',?,'[]')",
        (jid, time.time(), json.dumps(spec)),
    )
    return {"id": jid}


def jobs_list():
    items = s.rows("select * from jobs order by ts desc limit 12")
    for row in items:
        spec = json.loads(row.pop("spec"))
        row.update(
            name=spec["name"], dataset=spec["dataset"], result=json.loads(row["result"])
        )
    return items


@app.get("/api/runs")
async def recent():
    return jobs_list()
