import os
from contextlib import asynccontextmanager

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


@asynccontextmanager
async def connect(token, url=None, *, app=None):
    endpoint = url or os.getenv("MCP_URL")
    transport = None
    if not endpoint and app is not None:
        # Keep the real MCP HTTP protocol and auth middleware without a socket
        # or a second invocation of the hosted function.
        transport = httpx.ASGITransport(app=app)
        endpoint = "http://127.0.0.1:8000/mcp"
    if not endpoint:
        endpoint = "http://127.0.0.1:" + os.getenv("PORT", "8000") + "/mcp"
    async with httpx.AsyncClient(
        headers={"Authorization": "Bearer " + token},
        timeout=30,
        trust_env=False,
        transport=transport,
    ) as http:
        async with streamable_http_client(endpoint, http_client=http) as (
            read,
            write,
            _,
        ):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session
