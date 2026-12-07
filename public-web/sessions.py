"""In-memory user sessions (API key + access token). Restart clears them."""

from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Session:
    sid: str
    broker: str  # kite | upstox
    api_key: str
    api_secret: str
    access_token: str | None = None
    user_id: str | None = None
    user_name: str | None = None
    created_at: float = field(default_factory=time.time)

    def connected(self) -> bool:
        return bool(self.access_token and self.api_key)

    def public(self) -> dict[str, Any]:
        label = "zerodha_kite" if self.broker == "kite" else "upstox"
        return {
            "connected": self.connected(),
            "broker": label,
            "broker_id": self.broker,
            "api_key_suffix": (self.api_key[-4:] if self.api_key else None),
            "user_id": self.user_id,
            "user_name": self.user_name,
            "live_data": self.connected(),
            "orders": "paper_only",
        }


class SessionStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sessions: dict[str, Session] = {}

    def create(self, broker: str, api_key: str, api_secret: str) -> Session:
        broker = (broker or "kite").strip().lower()
        if broker not in ("kite", "upstox"):
            raise ValueError("broker must be kite or upstox")
        sid = secrets.token_urlsafe(24)
        sess = Session(
            sid=sid,
            broker=broker,
            api_key=api_key.strip(),
            api_secret=api_secret.strip(),
        )
        with self._lock:
            self._sessions[sid] = sess
        return sess

    def get(self, sid: str | None) -> Session | None:
        if not sid:
            return None
        with self._lock:
            return self._sessions.get(sid)

    def set_token(self, sid: str, access_token: str, user_id: str | None, user_name: str | None) -> Session:
        with self._lock:
            sess = self._sessions[sid]
            sess.access_token = access_token
            sess.user_id = user_id
            sess.user_name = user_name
            return sess

    def delete(self, sid: str | None) -> None:
        if not sid:
            return
        with self._lock:
            self._sessions.pop(sid, None)


STORE = SessionStore()
