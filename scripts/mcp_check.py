"""Optional interoperability check. Requires the MCP Python SDK."""

import asyncio
import json
import sys

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def main(url):
    async with (
        httpx.AsyncClient(trust_env=False) as client,
        streamable_http_client(url, http_client=client) as (read, write, *_),
    ):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            assert tools.tools[0].name == "top_spender_yesterday"
            res = await session.call_tool(tools.tools[0].name, {})
            print(json.loads(res.content[0].text))


if __name__ == "__main__":
    if len(sys.argv) > 1:
        asyncio.run(main(sys.argv[1]))
    else:
        from tests.harness import server

        with server() as (c, _):
            asyncio.run(main(str(c.base_url) + "/mcp"))
