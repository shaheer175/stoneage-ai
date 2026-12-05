"""Encrypted credential store.

Secrets (dialer usernames/passwords, API keys, WhatsApp tokens) are kept in one
Fernet-encrypted file on the server. The encryption key comes from the
STONEAGE_SECRET_KEY environment variable and is never written to disk by the app.
Values are never returned to the browser: the UI only sees which keys are set.
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

KNOWN_KEYS = (
    "fronter_url", "fronter_user", "fronter_pass",
    "verifier_url", "verifier_user", "verifier_pass",
    "anthropic_api_key",
    "wa_token", "wa_phone_id", "wa_verify_token", "wa_app_secret", "wa_allowed_numbers",
)
SECRET_KEYS = {"fronter_pass", "verifier_pass", "anthropic_api_key", "wa_token", "wa_verify_token", "wa_app_secret"}


class SecretStore:
    def __init__(self, path: Path, key: str | None = None):
        key = key or os.environ.get("STONEAGE_SECRET_KEY")
        if not key:
            raise RuntimeError(
                "STONEAGE_SECRET_KEY is not set. Generate one with: "
                "python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'"
            )
        self._f = Fernet(key.encode() if isinstance(key, str) else key)
        self.path = Path(path)
        self._lock = threading.Lock()
        self._data: dict[str, str] = self._load()

    def _load(self) -> dict[str, str]:
        if not self.path.exists():
            return {}
        try:
            return json.loads(self._f.decrypt(self.path.read_bytes()))
        except InvalidToken as e:
            raise RuntimeError("Secret file cannot be decrypted with STONEAGE_SECRET_KEY") from e

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_bytes(self._f.encrypt(json.dumps(self._data).encode()))
        os.chmod(tmp, 0o600)
        tmp.replace(self.path)

    def get(self, name: str, default: str | None = None) -> str | None:
        return self._data.get(name, default)

    def update(self, values: dict[str, str]) -> None:
        """Set non-empty values; empty strings leave the stored value unchanged."""
        with self._lock:
            for k, v in values.items():
                if k in KNOWN_KEYS and v is not None and str(v).strip() != "":
                    self._data[k] = str(v).strip()
            self._save()

    def status(self) -> dict[str, bool | str]:
        """What the UI may see: non-secret values, and only set/unset for secrets."""
        out: dict[str, bool | str] = {}
        for k in KNOWN_KEYS:
            if k in SECRET_KEYS:
                out[k] = k in self._data
            else:
                out[k] = self._data.get(k, "")
        return out
