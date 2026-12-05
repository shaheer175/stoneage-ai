"""The single Stoneage AI agent: Claude with a small set of tools.

Uses a manual tool loop so every tool call is logged, and risky actions only
create approval requests. Fallbacks are on: if the main model declines a request,
the API retries it on a fallback model in the same call.
"""
from __future__ import annotations

import json
import logging
import time
from typing import Callable, Optional

import anthropic

from .approvals import Approvals
from .monitor import Monitor
from .store import Store

log = logging.getLogger("stoneage.agent")

MODEL = "claude-opus-5-5"
MAX_TOOL_ROUNDS = 8

SYSTEM = """You are Stoneage AI, the operations assistant for a US outbound call centre.
You talk with the owner (Shah) and supervisors over WhatsApp and a web chat. Reply in the
language the person writes in (often Roman Urdu); keep WhatsApp replies short and plain.

Setup:
- Fronter dialer (VICIdial): campaigns 1001 (Final Expense) and 1002 (Medicare). You manage
  the Fronter dial level on the ladder 1.5, 2.0, 2.5, 3.0, 3.5.
- Verifier dialer (VICIdial): campaigns 001 (takes 1001 transfers), 002 and Medicare (take 1002
  transfers). You only read it. Never upload or change anything on the Verifier.
- A deterministic rules engine reads both dialers every 15 seconds and decides: raise +0.5 when
  agents are idle and the Verifier has room (5 minutes apart), cut 2.0 on a heavy queue on either
  dialer, cut 0.5 on a sustained elevated queue, never above 3.5 or below 1.5.

Modes: SHADOW (default: the engine only logs what it would do), LIVE (the engine applies changes;
locked unless the server allows it), PAUSED (monitoring off).

Rules for you:
- Use tools to get facts. Never guess numbers. If data is missing or stale, say so.
- You cannot change a dial level directly. Use propose_dial_level; the person must reply
  "OK <code>" to approve. Tell them the code.
- Never delete anything, never touch lead lists, DNC or duplicate settings. Those tools do not exist.
- When asked why something happened, read the recent decisions and explain the reasons given.
"""

TOOLS = [
    {"name": "get_status",
     "description": "Current mode and the latest reading of both dialers for each Fronter campaign: dial level, "
                    "agents logged in/waiting/in calls/paused, calls waiting, hopper, dialable leads, drop %, and "
                    "the engine's last decision. Call this before answering any question about the floor.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "get_recent_decisions",
     "description": "Recent rules-engine decisions (newest first) with reasons. Use to explain why the level "
                    "changed or would have changed. interesting_only skips routine HOLDs.",
     "input_schema": {"type": "object", "properties": {
         "limit": {"type": "integer", "minimum": 1, "maximum": 50},
         "interesting_only": {"type": "boolean"}}}},
    {"name": "set_mode",
     "description": "Switch the monitor mode: SHADOW (log only), PAUSED (stop monitoring), or LIVE (apply "
                    "changes; refused unless the server allows it). Only call when the person asks.",
     "input_schema": {"type": "object", "properties": {"mode": {"type": "string", "enum": ["SHADOW", "LIVE", "PAUSED"]}},
                      "required": ["mode"]}},
    {"name": "propose_dial_level",
     "description": "Create an approval request to set a Fronter campaign's dial level. Does not change "
                    "anything by itself; returns a 4-digit code the person must confirm with 'OK <code>'.",
     "input_schema": {"type": "object", "properties": {
         "campaign": {"type": "string", "enum": ["1001", "1002"]},
         "level": {"type": "number", "enum": [1.5, 2.0, 2.5, 3.0, 3.5]},
         "reason": {"type": "string"}}, "required": ["campaign", "level", "reason"]}},
    {"name": "get_audit_log",
     "description": "Recent audit entries: mode changes, approvals, executed changes, alerts.",
     "input_schema": {"type": "object", "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 50}}}},
]


class Agent:
    def __init__(self, store: Store, monitor: Monitor, approvals: Approvals,
                 api_key_getter: Callable[[], Optional[str]]):
        self.store, self.monitor, self.approvals = store, monitor, approvals
        self.api_key_getter = api_key_getter

    def _client(self) -> anthropic.AsyncAnthropic:
        key = self.api_key_getter()
        return anthropic.AsyncAnthropic(api_key=key) if key else anthropic.AsyncAnthropic()

    # ------------------------------------------------------------------ tools
    async def run_tool(self, name: str, args: dict, actor: str) -> str:
        if name == "get_status":
            return json.dumps(self.monitor.status(), default=str)
        if name == "get_recent_decisions":
            rows = self.store.recent_decisions(int(args.get("limit", 15)), bool(args.get("interesting_only", True)))
            for r in rows:
                r["time"] = time.strftime("%H:%M:%S", time.localtime(r["ts"]))
            return json.dumps(rows, default=str)
        if name == "set_mode":
            return self.monitor.set_mode(str(args.get("mode", "")), actor)
        if name == "propose_dial_level":
            campaign, level = str(args.get("campaign")), float(args.get("level"))
            if campaign not in self.monitor.states or level not in (1.5, 2.0, 2.5, 3.0, 3.5):
                return "Refused: campaign or level not allowed."
            p = self.approvals.create("dial_level", {"campaign": campaign, "level": level},
                                      f"Set campaign {campaign} dial level to {level}", actor)
            note = "" if self.monitor.mode == "LIVE" else (
                " Note: the system is in " + self.monitor.mode + " mode, so approving will be refused "
                "until LIVE mode is enabled.")
            return f"Approval code {p.code} created: {p.summary}. Reason: {args.get('reason', '')}." \
                   f" The person must reply 'OK {p.code}' within 15 minutes.{note}"
        if name == "get_audit_log":
            return json.dumps(self.store.recent_audit(int(args.get("limit", 20))), default=str)
        return f"Unknown tool {name}"

    # ------------------------------------------------------------------- chat
    async def chat(self, channel: str, peer: str, text: str) -> str:
        history = self.store.chat_history(channel, peer, limit=16)
        messages: list[dict] = []
        for h in history:
            role = "user" if h["role"] == "user" else "assistant"
            if messages and messages[-1]["role"] == role:
                messages[-1]["content"] += "\n" + h["text"]
            else:
                messages.append({"role": role, "content": h["text"]})
        if messages and messages[0]["role"] == "assistant":
            messages.pop(0)
        self.store.add_chat(channel, peer, "user", text)
        if messages and messages[-1]["role"] == "user":
            messages[-1]["content"] += "\n" + text
        else:
            messages.append({"role": "user", "content": text})

        actor = f"{channel}:{peer}"
        client = self._client()
        reply = ""
        try:
            for _ in range(MAX_TOOL_ROUNDS):
                resp = await client.beta.messages.create(
                    model=MODEL,
                    max_tokens=4000,
                    system=SYSTEM,
                    tools=TOOLS,
                    messages=messages,
                    output_config={"effort": "low"},
                    betas=["server-side-fallback-2026-07-01"],
                    fallbacks="default",
                )
                if resp.stop_reason == "pause_turn":
                    messages.append({"role": "assistant", "content": resp.content})
                    continue
                if resp.stop_reason == "refusal":
                    reply = "Maaf kijiye, yeh request main poori nahi kar sakta."
                    break
                tool_uses = [b for b in resp.content if b.type == "tool_use"]
                if resp.stop_reason != "tool_use" or not tool_uses:
                    reply = "\n".join(b.text for b in resp.content if b.type == "text").strip()
                    break
                messages.append({"role": "assistant", "content": resp.content})
                results = []
                for tu in tool_uses:
                    out = await self.run_tool(tu.name, tu.input or {}, actor)
                    self.store.audit(actor, "tool", {"name": tu.name, "input": tu.input})
                    results.append({"type": "tool_result", "tool_use_id": tu.id, "content": out})
                messages.append({"role": "user", "content": results})
            else:
                reply = "Bohat zyada steps ho gaye; dobara thora seedha poochein."
        except anthropic.AuthenticationError:
            reply = "AI key set nahi hai ya ghalat hai. /setup page pe Anthropic API key daalein."
        except anthropic.APIError as e:
            log.exception("Claude API error")
            reply = f"AI se rabta nahi ho saka ({type(e).__name__}). Thori der baad try karein."
        reply = reply or "(khaali jawab)"
        self.store.add_chat(channel, peer, "assistant", reply)
        return reply
