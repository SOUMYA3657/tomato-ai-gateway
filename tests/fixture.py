"""HTTP fixture used only by the benchmark. Never import it in the production server."""

import asyncio
import json

from fastapi import FastAPI
from fastapi.responses import StreamingResponse

from app.simulator import answer, chunks

app = FastAPI()


@app.post("/{provider}")
async def reply(provider: str, body: dict):
    await asyncio.sleep(0.15)

    async def events():
        async for obj in chunks(answer(provider, body)):
            if provider == "groq" and obj.get("usage"):
                obj["x_groq"] = {"usage": obj.pop("usage")}
            yield "data: " + json.dumps(obj) + "\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(events(), media_type="text/event-stream")
