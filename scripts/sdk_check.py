"""Run the OpenAI Python SDK against a disposable mock gateway."""

import json

import httpx
from openai import OpenAI

from tests.harness import server


def main():
    with server() as (c, _):
        key = c.post("/api/eval/team").raise_for_status().json()["api_key"]
        with OpenAI(
            base_url=str(c.base_url).rstrip("/") + "/v1",
            api_key=key,
            max_retries=0,
            http_client=httpx.Client(trust_env=False),
        ) as sdk:
            chat = sdk.chat.completions.create
            messages = [{"role": "user", "content": "What is the capital of France?"}]
            assert chat(model="auto", messages=messages).choices[0].message.content == "Paris"
            for provider in ("openai", "groq"):
                with chat(
                    model=provider,
                    messages=messages,
                    stream=True,
                    stream_options={"include_usage": True},
                ) as stream:
                    chunks = list(stream)
                assert "".join(c.choices[0].delta.content or "" for c in chunks if c.choices) == "Paris"
                assert chunks[-1].usage.total_tokens == 24
                tools = [
                    {"type": "function", "function": {
                        "name": name,
                        "parameters": {"type": "object", "properties": {}},
                    }}
                    for name in ("skip", "ping")
                ]
                response = chat(
                    model=provider, messages=messages, tools=tools,
                    tool_choice={"type": "function", "function": {"name": "ping"}},
                )
                msg = response.choices[0].message
                call = msg.tool_calls[0]
                assert call.function.name == "ping" and json.loads(call.function.arguments) == {}
                result = chat(
                    model=provider,
                    messages=[
                        *messages, msg.model_dump(exclude_none=True),
                        {"role": "tool", "tool_call_id": call.id, "content": "pong"},
                    ],
                )
                assert "pong" in result.choices[0].message.content
                print(provider, "mock SDK chat, stream usage and tool round trip passed")


if __name__ == "__main__":
    main()
