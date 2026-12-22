import hashlib
import hmac
import math
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(".env")
env = os.getenv
MODE = env("MODE", "mock")
MOCK = MODE == "mock"
ADMIN = env("ADMIN_TOKEN", "")
HOOKS = env("ENABLE_EVAL_HOOKS", "false").lower() == "true"
PORT = int(env("PORT", 8000))
CONTROL = int(env("CONTROL_PORT", 8765))
BASE = f"http://127.0.0.1:{PORT}"
DATA = Path(env("DATA_DIR", "data")) / ("mock" if MOCK else "live")
DATA.mkdir(exist_ok=True, parents=True)
TIMEOUT = float(env("TIMEOUT_SECONDS", 25))
FX = float(env("USD_INR", 85))
UNIT = 10**9
CAP = round(float(env("GLOBAL_BUDGET_INR", 200)) * UNIT)
MODELS = {
    "groq": env("GROQ_MODEL", "openai/gpt-oss-120b"),
    "openai": env("OPENAI_MODEL", "gpt-5.4-mini"),
}
URL = {
    "groq": "https://api.groq.com/openai/v1/chat/completions",
    "openai": "https://api.openai.com/v1/chat/completions",
}
PRICES = {
    p: tuple(map(float, env(p.upper() + "_PRICES", s).split(",")))
    for p, s in {"openai": "0.75,4.50,0.075", "groq": "0.33,0.71,0.33"}.items()
}


def secret(p):
    return env(p.upper() + "_API_KEY", "")


def internal(name):
    return "tm_" + hmac.new(ADMIN.encode(), name.encode(), hashlib.sha256).hexdigest()


def check():
    if MODE not in ("live", "mock") or len(ADMIN) < 32 or not ADMIN.isascii():
        raise SystemExit(
            "Set MODE=mock or live and use a random ASCII ADMIN_TOKEN (32+ characters)."
        )
    keys = {secret(p).strip() for p in MODELS}
    if not MOCK and ("" in keys or len(keys) != len(MODELS)):
        raise SystemExit("Live mode needs two distinct provider keys. No mock fallback.")
    if any(not m.strip() or m in (*MODELS, "auto") for m in MODELS.values()) or len(
        set(MODELS.values())
    ) != len(MODELS):
        raise SystemExit("Use distinct model IDs separate from provider aliases and auto.")
    if (
        not math.isfinite(FX)
        or FX <= 0
        or not math.isfinite(TIMEOUT)
        or TIMEOUT <= 0
        or CAP <= 0
        or any(
            len(x) != 3 or not all(map(math.isfinite, x)) or min(x) < 0 or x[2] > x[0]
            for x in PRICES.values()
        )
    ):
        raise SystemExit("Check FX, cap and provider price settings.")


def cost(p, usage):
    i, o, c = PRICES[p]
    cached = min(
        usage["prompt_tokens"],
        (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0),
    )
    return round(
        1000
        * FX
        * (
            (usage["prompt_tokens"] - cached) * i
            + cached * c
            + usage["completion_tokens"] * o
        )
    )
