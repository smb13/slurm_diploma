import os
import sys
from datetime import timedelta

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def call_tool(name, arguments):
    env = {
        key: os.environ[key]
        for key in ("KANEO_URL", "KANEO_MCP_KEY_FILE", "KANEO_PUBLIC_URL")
        if key in os.environ
    }
    server = StdioServerParameters(
        command=sys.executable, args=["-m", "app.kaneo.server"], env=env,
    )
    async with stdio_client(server) as (read, write):
        async with ClientSession(read, write, read_timeout_seconds=timedelta(minutes=10)) as session:
            await session.initialize()
            return await session.call_tool(name, arguments)
