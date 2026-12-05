"""WhatsApp Business Cloud API: receive commands, send replies and alerts."""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re

import httpx

log = logging.getLogger("stoneage.whatsapp")
GRAPH_VERSION = os.environ.get("WA_GRAPH_VERSION", "v23.0")


def normalize_number(n: str) -> str:
    return re.sub(r"\D", "", n or "")


def allowed_numbers(raw: str | None) -> set[str]:
    return {normalize_number(x) for x in re.split(r"[,\s]+", raw or "") if normalize_number(x)}


def valid_signature(app_secret: str | None, body: bytes, header: str | None) -> bool:
    """Meta signs each webhook with the app secret (X-Hub-Signature-256: sha256=<hex>)."""
    if not app_secret:
        return False
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(app_secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.removeprefix("sha256="))


def extract_text_messages(payload: dict) -> list[dict]:
    """Return [{'id','from','text'}] for incoming text messages in a webhook payload."""
    out = []
    for entry in payload.get("entry", []) or []:
        for change in entry.get("changes", []) or []:
            value = change.get("value", {}) or {}
            for m in value.get("messages", []) or []:
                if m.get("type") == "text":
                    out.append({"id": m.get("id"), "from": normalize_number(m.get("from", "")),
                                "text": (m.get("text") or {}).get("body", "")})
    return out


async def send_text(token: str, phone_id: str, to: str, body: str) -> bool:
    url = f"https://graph.facebook.com/{GRAPH_VERSION}/{phone_id}/messages"
    chunks = [body[i:i + 4000] for i in range(0, len(body), 4000)] or [""]
    async with httpx.AsyncClient(timeout=20) as http:
        for chunk in chunks:
            r = await http.post(url, headers={"Authorization": f"Bearer {token}"},
                                json={"messaging_product": "whatsapp", "to": to, "type": "text",
                                      "text": {"body": chunk}})
            if r.status_code >= 300:
                log.warning("WhatsApp send failed: HTTP %s %s", r.status_code, r.text[:300])
                return False
    return True
