import asyncio
import json
import os
import sys
from contextlib import AsyncExitStack
from datetime import timedelta

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from it_helpdesk.accounts import validate_user
from it_helpdesk.config import Settings, project_root
from it_helpdesk.contracts import Envelope


class MCPTools:
    """One event-loop-owned set of child processes per CLI run; deterministic cleanup."""

    def __init__(self, settings: Settings, user: str, *, knowledge: bool = True, fault: str | None = None):
        self.settings, self.user = settings, validate_user(user, settings.app_data_dir)
        self.knowledge, self.fault = knowledge, fault
        self.stack = AsyncExitStack()
        self.sessions = {}
        self.schemas = {}

    def child_environment(self) -> dict[str, str]:
        env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "SYSTEMROOT") if k in os.environ}
        env.update(
            {
                "APP_DATA_DIR": str(self.settings.app_data_dir.resolve()),
                "APP_DEMO_MODE": "true",
                "EMBEDDING_BACKEND": self.settings.embedding_backend,
                "EMBEDDING_MODEL_PATH": (
                    str(self.settings.embedding_model_path.resolve())
                    if self.settings.embedding_model_path is not None
                    else ""
                ),
                "EMBEDDING_MAX_LENGTH": str(self.settings.embedding_max_length),
                "EMBEDDING_CPU_THREADS": str(self.settings.embedding_cpu_threads),
                "EMBEDDING_QUERY_TIMEOUT_SECONDS": str(self.settings.embedding_query_timeout_seconds),
                "FLOW_MAX_RESPONSE_CHARS": str(self.settings.flow_max_response_chars),
                "LANGSMITH_TRACING": "false",
            }
        )
        # Optional paths must be absent rather than empty (Path('') means current directory).
        if self.settings.embedding_model_path is None:
            env.pop("EMBEDDING_MODEL_PATH")
        return env

    async def __aenter__(self):
        try:
            for kind in ["business", "knowledge"] if self.knowledge else ["business"]:
                env = self.child_environment()
                if kind == "business":
                    env["DEMO_VPN_STATUS"] = self.settings.demo_vpn_status
                args = ["-m", "it_helpdesk.mcp_server", kind, "--user", self.user]
                if kind == "business" and self.fault == "after-commit":
                    args += ["--fault", self.fault]
                params = StdioServerParameters(command=sys.executable, args=args, env=env, cwd=project_root())
                read, write = await self.stack.enter_async_context(stdio_client(params))
                session = await self.stack.enter_async_context(
                    ClientSession(
                        read,
                        write,
                        read_timeout_seconds=timedelta(seconds=self.settings.embedding_query_timeout_seconds)
                        if kind == "knowledge"
                        else timedelta(seconds=20),
                    )
                )
                await session.initialize()
                self.sessions[kind] = session
                for tool in (await session.list_tools()).tools:
                    self.schemas[tool.name] = (kind, tool.inputSchema, tool.description or "")
            return self
        except BaseException:
            await self.stack.aclose()
            raise

    async def __aexit__(self, *exc):
        await self.stack.aclose()

    async def call(self, name: str, args: dict) -> dict:
        kind = self.schemas[name][0]
        timeout = self.settings.embedding_query_timeout_seconds + 5 if kind == "knowledge" else 25
        async with asyncio.timeout(timeout):
            result = await self.sessions[kind].call_tool(name, arguments=args)
        if result.isError:
            return Envelope(ok=False, error_code="MCP_TOOL_ERROR").model_dump()
        data = result.structuredContent
        if data is None:
            blocks = [block.text for block in result.content if block.type == "text"]
            data = json.loads(blocks[0])
        return Envelope.model_validate(data).model_dump()

    def model_tools(self, *, writes: bool = False) -> list[dict]:
        return [
            {"type": "function", "function": {"name": name, "description": desc, "parameters": schema}}
            for name, (_, schema, desc) in self.schemas.items()
            if writes or name != "create_ticket"
        ]
