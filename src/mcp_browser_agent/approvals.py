"""Human-in-the-loop approval queue (resolved from the authenticated live view)."""
from __future__ import annotations

import asyncio
import secrets
import time
from dataclasses import dataclass, field
from typing import Any, Callable


class Denied(Exception):
    """The human denied (or did not answer) an approval request."""


@dataclass
class Approval:
    id: str
    kind: str            # action | domain | tool | plugin
    summary: str
    risk: str
    details: dict[str, Any]
    options: list[str]
    created: float = field(default_factory=time.time)
    future: asyncio.Future | None = None

    def public(self) -> dict[str, Any]:
        return {"id": self.id, "kind": self.kind, "summary": self.summary, "risk": self.risk,
                "details": self.details, "options": self.options, "created": self.created}


class ApprovalQueue:
    def __init__(self, timeout: int, publish: Callable[[dict], None], audit):
        self.timeout, self.publish, self.audit = timeout, publish, audit
        self.pending: dict[str, Approval] = {}

    async def request(self, kind: str, summary: str, *, risk: str = "high",
                      details: dict | None = None, options: list[str] | None = None) -> str:
        a = Approval(secrets.token_hex(6), kind, summary, risk, details or {}, options or ["allow_once", "deny"])
        a.future = asyncio.get_running_loop().create_future()
        self.pending[a.id] = a
        self.publish({"t": "approval", "approval": a.public()})
        self.audit.write("approval_requested", id=a.id, kind=kind, summary=summary, risk=risk)
        try:
            decision = await asyncio.wait_for(a.future, self.timeout)
        except asyncio.TimeoutError:
            decision = "deny"
            self.audit.write("approval_timeout", id=a.id)
        finally:
            self.pending.pop(a.id, None)
        self.publish({"t": "approval_done", "id": a.id, "decision": decision})
        self.audit.write("approval_decided", id=a.id, decision=decision)
        if decision == "deny":
            raise Denied(f"Denied by user (or timed out): {summary}")
        return decision

    def resolve(self, approval_id: str, decision: str) -> bool:
        a = self.pending.get(approval_id)
        if not a or decision not in a.options or a.future.done():
            return False
        a.future.set_result(decision)
        return True

    def deny_all(self) -> None:
        for a in list(self.pending.values()):
            if a.future and not a.future.done():
                a.future.set_result("deny")
