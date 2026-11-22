"""Explicit paid same-question full-chain diagnostic; records local model/tool timing.

Forwards bind_tools kwargs unchanged so reviewer-specific parameters reach the SDK.
Raw answers and tool arguments are written only under ignored var/.
"""

import asyncio
import json
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

from it_helpdesk import llm
from it_helpdesk.config import Settings
from it_helpdesk.mcp_client import MCPTools


async def main():
    s = Settings()
    started = time.monotonic()
    requests = []
    tools_log = []
    path = Path("var/full-chain-reviewer-fixed-wrapper.json")
    report = {
        "created_at": datetime.now(UTC).isoformat(),
        "model": s.llm_model,
        "request_timeout_seconds": s.llm_timeout_seconds,
        "max_calls": 12,
        "task_timeout_seconds": 180,
        "requests": requests,
        "tools": tools_log,
        "status": "running",
    }

    def save():
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2))

    original_provider = llm.provider

    @asynccontextmanager
    async def tracked_provider(settings):
        async with original_provider(settings) as model:

            class Model:
                def bind_tools(self, schemas, **kwargs):
                    names = [t["function"]["name"] for t in schemas]
                    bound = model.bind_tools(schemas, **kwargs)

                    class Bound:
                        async def ainvoke(self, messages):
                            row = {
                                "number": len(requests) + 1,
                                "role": "reviewer" if names == ["submit_review"] else "generator",
                                "input_message_chars": sum(len(str(m.content)) for m in messages),
                                "message_count": len(messages),
                                "last_tool_feedback": str(messages[-1].content)[:700]
                                if getattr(messages[-1], "type", None) == "tool"
                                else None,
                                "started_seconds": round(time.monotonic() - started, 3),
                                "status": "running",
                            }
                            requests.append(row)
                            save()
                            t = time.monotonic()
                            try:
                                reply = await bound.ainvoke(messages)
                                row.update(
                                    status="completed",
                                    tool_calls=reply.tool_calls,
                                    invalid_tool_calls=reply.invalid_tool_calls,
                                    usage=reply.usage_metadata,
                                )
                                return reply
                            except BaseException as exc:
                                row.update(
                                    status="failed",
                                    error_type=type(exc).__name__,
                                    error_code=getattr(exc, "code", None),
                                    http_status=getattr(exc, "status_code", None),
                                )
                                raise
                            finally:
                                row["elapsed_seconds"] = round(time.monotonic() - t, 3)
                                save()

                    return Bound()

            yield Model()

    llm.provider = tracked_provider
    q = (
        "Windows 11、VPN客户端2.0，新设备E102。我已经刷新设备登记两次，仍然失败。不要"
        "让我重复刷新，也不要查设备工单。请检索product=vpn并完整读取handbook-vpn:"
        "win2-registration，给我下一步简短操作，不要搬整章原文。请以procedure提"
        "交，action贴合已尝试步骤，原文依据需完整。"
    )
    report["question"] = q
    save()
    async with MCPTools(s, "alice") as tools:
        original = tools.call

        async def recorded(name, args):
            t = time.monotonic()
            r = await original(name, args)
            tools_log.append(
                {
                    "tool": name,
                    "ok": r["ok"],
                    "error_code": r.get("error_code"),
                    "elapsed_seconds": round(time.monotonic() - t, 3),
                }
            )
            save()
            return r

        tools.call = recorded
        try:
            result = await llm.ask(s, tools, q, backend="live", max_calls=12)
            report.update(status="completed", result=result)
        except Exception as exc:
            report.update(
                status="failed", error_type=type(exc).__name__, error_code=getattr(exc, "code", None)
            )
    report["elapsed_seconds"] = round(time.monotonic() - started, 3)
    save()
    print(
        json.dumps(
            {
                "status": report["status"],
                "elapsed_seconds": report["elapsed_seconds"],
                "requests": [
                    {k: v for k, v in r.items() if k not in ("tool_calls", "usage")} for r in requests
                ],
                "grounding": report.get("result", {}).get("grounding"),
                "reviews": report.get("result", {}).get("reviews"),
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    asyncio.run(main())
