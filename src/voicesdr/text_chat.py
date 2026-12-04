"""Talk to the agent by text over the same WebSocket as a call, with the real tools and a fake calendar.

    python -m voicesdr.text_chat "Alô" "Pode falar" "Uns 600 reais" ...
"""

from __future__ import annotations

import asyncio
import json
import sys

import websockets

from .call import env, signed_url
from .tools import FakeCalendar, Tools


async def chat(lines: list[str], name: str = "João") -> list[tuple[str, str]]:
    log, pending, tools = [], list(lines), None
    async with websockets.connect(signed_url(env("VOICESDR_AGENT_ID"), env("VOICESDR_ELEVENLABS_KEY")), max_size=2**23) as ws:
        await ws.send(json.dumps({"type": "conversation_initiation_client_data", "dynamic_variables": {"nome": name},
                                  "conversation_config_override": {"conversation": {"text_only": True}}}))

        async def say_next() -> bool:
            if not pending:
                return False
            line = pending.pop(0)
            log.append(("lead", line))
            await ws.send(json.dumps({"type": "user_message", "text": line}))
            return True

        while True:
            try:
                ev = json.loads(await asyncio.wait_for(ws.recv(), 40))
            except (TimeoutError, websockets.ConnectionClosed):
                break
            t = ev.get("type")
            if t == "conversation_initiation_metadata":
                tools = Tools(ev["conversation_initiation_metadata_event"]["conversation_id"], {"name": name}, FakeCalendar())
                await say_next()  # the agent waits for "alô"
            elif t == "ping":
                await ws.send(json.dumps({"type": "pong", "event_id": ev["ping_event"]["event_id"]}))
            elif t == "agent_response":
                log.append(("agent", ev["agent_response_event"]["agent_response"]))
                if not await say_next():
                    break
            elif t == "client_tool_call":
                c = ev["client_tool_call"]
                res = tools(c["tool_name"], c.get("parameters") or {})
                log.append(("tool", f"{c['tool_name']}({json.dumps(c.get('parameters'), ensure_ascii=False)}) -> "
                                    f"{json.dumps(res, ensure_ascii=False)}"))
                await ws.send(json.dumps({"type": "client_tool_result", "tool_call_id": c["tool_call_id"],
                                          "result": json.dumps(res, ensure_ascii=False), "is_error": "erro" in res}))
    return log


if __name__ == "__main__":
    for who, text in asyncio.run(chat(sys.argv[1:])):
        print(f"{who:>5}: {text}")
