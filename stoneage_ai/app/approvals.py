"""Approval queue. The AI can only *propose* changes; a human approves them.

Approval is checked here in plain code ("OK 1234" from an allowed WhatsApp number
or the web UI), never by the language model, so the model cannot approve itself.
"""
from __future__ import annotations

import secrets
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Optional

from .store import Store

EXPIRY_S = 15 * 60


@dataclass
class Pending:
    code: str
    kind: str
    payload: dict
    summary: str
    requested_by: str
    created: float = field(default_factory=time.time)


Executor = Callable[[dict], Awaitable[str]]


class Approvals:
    def __init__(self, store: Store):
        self.store = store
        self.pending: dict[str, Pending] = {}
        self.executors: dict[str, Executor] = {}

    def register(self, kind: str, executor: Executor) -> None:
        self.executors[kind] = executor

    def _expire(self) -> None:
        now = time.time()
        for code in [c for c, p in self.pending.items() if now - p.created > EXPIRY_S]:
            del self.pending[code]

    def create(self, kind: str, payload: dict, summary: str, requested_by: str) -> Pending:
        self._expire()
        code = f"{secrets.randbelow(9000) + 1000}"
        while code in self.pending:
            code = f"{secrets.randbelow(9000) + 1000}"
        p = Pending(code, kind, payload, summary, requested_by)
        self.pending[code] = p
        self.store.audit(requested_by, "approval_requested", {"code": code, "kind": kind, "payload": payload})
        return p

    def list(self) -> list[Pending]:
        self._expire()
        return list(self.pending.values())

    async def approve(self, code: str, actor: str) -> str:
        self._expire()
        p = self.pending.pop(code, None)
        if p is None:
            return f"No pending request with code {code} (it may have expired)."
        self.store.audit(actor, "approved", {"code": code, "kind": p.kind, "payload": p.payload})
        try:
            result = await self.executors[p.kind](p.payload)
        except Exception as e:
            result = f"Failed: {e}"
        self.store.audit(actor, "executed", {"code": code, "result": result})
        return result

    def reject(self, code: str, actor: str) -> str:
        p = self.pending.pop(code, None)
        if p is None:
            return f"No pending request with code {code}."
        self.store.audit(actor, "rejected", {"code": code, "kind": p.kind})
        return f"Cancelled: {p.summary}"


def parse_approval(text: str) -> Optional[tuple[str, str]]:
    """'OK 1234' / 'ok1234' -> ('approve','1234'); 'NO 1234' / 'cancel 1234' -> ('reject','1234')."""
    import re
    m = re.fullmatch(r"\s*(ok|okay|yes|haan|han|approve)\s*#?\s*(\d{4})\s*", text, re.I)
    if m:
        return ("approve", m.group(2))
    m = re.fullmatch(r"\s*(no|nahi|cancel|reject)\s*#?\s*(\d{4})\s*", text, re.I)
    if m:
        return ("reject", m.group(2))
    return None
