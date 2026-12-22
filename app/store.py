"""Short SQLite transactions. No network or await inside a transaction."""

import asyncio
import hashlib
import json
import secrets
import sqlite3
import time
from contextlib import contextmanager

from . import config as cfg


def connect(name="state"):
    con = sqlite3.connect(cfg.DATA / f"{name}.sqlite", isolation_level=None, timeout=4)
    con.row_factory = sqlite3.Row
    con.execute("pragma journal_mode=wal")
    con.execute("pragma synchronous=normal")
    return con


db = connect()


@contextmanager
def write():
    db.execute("begin immediate")
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


def rows(sql, *args, con=db):
    return [dict(r) for r in con.execute(sql, args)]


def digest(s):
    return hashlib.sha256(s.encode()).hexdigest()


def issue(team, key=None):
    key = key or "tm_" + secrets.token_urlsafe(32)
    db.execute("insert into keys values(?,?,?,1)", (digest(key), team, key[-6:]))
    return key


def create(
    name,
    rpm=60,
    budget_inr=10,
    token_budget=100000,
    blocked_topics=None,
    policy="cheapest",
    threshold=0.91,
    ttl=600,
    ab=0,
    shadow=0,
):
    team = secrets.token_hex(8)
    db.execute(
        "insert into teams values(?,?,?,?,?,?,?,?,?,?,?,0,0)",
        (
            team,
            name,
            rpm,
            round(budget_inr * cfg.UNIT),
            token_budget,
            json.dumps(blocked_topics or []),
            policy,
            threshold,
            ttl,
            ab,
            shadow,
        ),
    )
    return team


def init():
    db.executescript("""
    create table if not exists teams(id text primary key,name text,rpm int,budget int,token_budget int,blocked text,policy text,threshold real,ttl int,ab int,shadow int,spent int,used int);
    create table if not exists keys(hash text primary key,team text,suffix text,active int);
    create table if not exists routes(team text,route text,policy text,primary key(team,route));
    create table if not exists reservations(id text primary key,team text,tokens int,cost int);
    create table if not exists prompts(name text,version int,template text,live int,primary key(name,version));
    create table if not exists datasets(name text primary key,cases text);
    create table if not exists jobs(id text primary key,ts real,status text,spec text,result text);
    create table if not exists orders(id text primary key,amount int,status text,days int,refunded int);
    create table if not exists services(name text primary key,team text);
    create table if not exists heartbeat(name text primary key,ts real);
    """)
    with write():
        # One supervisor owns this data directory. No old calls survive a restart.
        db.execute("delete from reservations")
        db.execute("update jobs set status='interrupted' where status='running'")
        for name in ("Refund desk", "Evaluation lab"):
            row = db.execute(
                "select team from services where name=?", (name,)
            ).fetchone()
            if row:
                team = row[0]
            else:
                team = create(name, 120, 40, 500000)
                db.execute("insert into services values(?,?)", (name, team))
            db.execute("delete from keys where team=?", (team,))
            issue(team, cfg.internal(name))
        db.executemany(
            "insert or ignore into orders values(?,?,?,?,0)",
            [
                ("T101", 449, "delivered", 2),
                ("T102", 299, "delivered", 12),
                ("T103", 649, "in_transit", 1),
            ],
        )
        db.executemany(
            "insert or ignore into prompts values('triage',?,?,?)",
            [
                (
                    1,
                    "Classify the issue as REFUND or TRACK. Reply with one label. Issue: {{issue}}",
                    1,
                ),
                (
                    2,
                    "Output only REFUND for reimbursement, damaged or missing items. Use TRACK for delivery progress or ETA. Issue: {{issue}}",
                    0,
                ),
            ],
        )
        cases = [
            {"variables": {"issue": q}, "expected": a}
            for q, a in [
                ("My food arrived cold. Return my money.", "REFUND"),
                ("Where is my order?", "TRACK"),
                ("Half the items were missing.", "REFUND"),
                ("When will it arrive?", "TRACK"),
            ]
        ]
        db.execute(
            "insert or ignore into datasets values('support',?)", (json.dumps(cases),)
        )


def authenticate(key):
    r = db.execute(
        """select t.*,r.policy as default_override
           from keys k join teams t on t.id=k.team
           left join routes r on r.team=t.id and r.route='default'
           where k.hash=? and k.active=1""",
        (digest(key),),
    ).fetchone()
    return dict(r) if r else None


def _reserve(rid, team, tokens, amount, balances):
    # BEGIN IMMEDIATE excludes other writers. Within this transaction, carry
    # forward each accepted hold instead of re-summing every preceding row.
    if team not in balances:
        balances[team] = db.execute(
            """select budget-spent-coalesce(sum(cost),0),token_budget-used-coalesce(sum(tokens),0)
               from teams t left join reservations r on t.id=r.team where t.id=? group by t.id""",
            (team,),
        ).fetchone()
    available = balances[team]
    if not available or available[0] < amount:
        return "budget_inr_exceeded"
    if available[1] < tokens:
        return "token_budget_exceeded"
    if None not in balances:
        total = db.execute(
            "select (select coalesce(sum(spent),0) from teams)+(select coalesce(sum(cost),0) from reservations)"
        ).fetchone()[0]
        balances[None] = cfg.CAP - total
    if balances[None] < amount:
        return "platform_budget_exceeded"
    db.execute("insert into reservations values(?,?,?,?)", (rid, team, tokens, amount))
    balances[team] = (available[0] - amount, available[1] - tokens)
    balances[None] -= amount


def _settle(rid, team, tokens, amount, balances):
    if db.execute(
        "delete from reservations where id=? and team=?", (rid, team)
    ).rowcount:
        # An intervening settlement changes both outstanding and spent totals.
        balances.pop(team, None)
        balances.pop(None, None)
        db.execute(
            "update teams set used=used+?,spent=spent+? where id=?",
            (tokens, amount, team),
        )


def release(rid, team):
    db.execute("delete from reservations where id=? and team=?", (rid, team))


# One event loop owns this connection. Group only ready writes, without a timer.
# A caller cannot dispatch or acknowledge usage until its group commits.
_pending = []


def _flush(batch):
    global _pending
    if batch is _pending:
        _pending = []
    active = [(f, op, args) for f, op, args in batch if not f.cancelled()]
    if not active:
        return
    try:
        with write():
            balances = {}
            results = [op(*args, balances) for _, op, args in active]
    except Exception as exc:
        for future, _, _ in active:
            future.set_exception(exc)
    else:
        for (future, _, _), result in zip(active, results):
            future.set_result(result)


def _submit(op, args):
    global _pending
    loop = asyncio.get_running_loop()
    future = loop.create_future()
    if not _pending:
        loop.call_soon(_flush, _pending)
    _pending.append((future, op, args))
    if len(_pending) == 64:
        _pending = []
    return future


async def reserve(rid, team, tokens, amount):
    future = _submit(_reserve, (rid, team, tokens, amount))
    try:
        return await future
    except asyncio.CancelledError:
        # Cancellation can arrive between the commit and the caller resuming.
        if (
            not future.cancelled()
            and future.exception() is None
            and future.result() is None
        ):
            release(rid, team)
        raise


async def settle(rid, team, tokens, amount):
    args = (rid, team, tokens, amount)
    future = _submit(_settle, args)
    try:
        await future
    except asyncio.CancelledError:
        # A usage receipt remains billable even if its waiting task goes away.
        if future.cancelled():
            with write():
                _settle(*args, {})
        raise


def beat(name):
    db.execute("insert or replace into heartbeat values(?,?)", (name, time.time()))
