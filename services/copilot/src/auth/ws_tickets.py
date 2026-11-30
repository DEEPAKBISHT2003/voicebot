"""
Short-lived, single-use WebSocket ticket manager for authenticated dashboard connections.

Security properties:
- Tickets are high-entropy random tokens (secrets.token_urlsafe(32)).
- Only SHA-256 digests are stored in memory (raw ticket is never stored or logged).
- Each ticket is bound to (user_id, session_id, effective_role) and expires after TTL.
- Validation atomically pops the ticket, preventing replay attacks.
- Single-process in-memory store (compatible with WEB_CONCURRENCY=1; multi-worker
  deployments will require a shared atomic store such as Redis).
"""

import hashlib
import os
import secrets
import threading
import time
from typing import Any, Dict, Optional, Tuple


class WebSocketTicketError(Exception):
    """Raised when a WebSocket ticket is missing, invalid, expired, replayed, or mismatched."""
    pass


class WebSocketTicketManager:
    def __init__(self, default_ttl_seconds: Optional[int] = None):
        env_ttl = int(os.getenv("WS_TICKET_TTL_SECONDS", "60"))
        self.default_ttl_seconds = default_ttl_seconds if default_ttl_seconds is not None else max(5, env_ttl)
        self._tickets: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()

    @staticmethod
    def _hash_ticket(raw_ticket: str) -> str:
        return hashlib.sha256(raw_ticket.encode("utf-8")).hexdigest()

    def _purge_expired_locked(self, now: float) -> None:
        expired = [k for k, v in self._tickets.items() if v["expires_at"] <= now]
        for k in expired:
            self._tickets.pop(k, None)

    def issue_ticket(
        self,
        user_id: str,
        session_id: str,
        effective_role: str,
        ttl_seconds: Optional[int] = None,
    ) -> Tuple[str, int]:
        if not user_id or not session_id:
            raise ValueError("user_id and session_id are required to issue a WebSocket ticket.")

        ttl = ttl_seconds if ttl_seconds is not None else self.default_ttl_seconds
        raw_ticket = secrets.token_urlsafe(32)
        digest = self._hash_ticket(raw_ticket)
        now = time.time()

        with self._lock:
            self._purge_expired_locked(now)
            self._tickets[digest] = {
                "user_id": str(user_id),
                "session_id": str(session_id),
                "effective_role": str(effective_role),
                "issued_at": now,
                "expires_at": now + ttl,
            }

        return raw_ticket, ttl

    def consume_ticket(
        self,
        raw_ticket: Optional[str],
        session_id: str,
        expected_user_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not raw_ticket or not isinstance(raw_ticket, str) or not raw_ticket.strip():
            raise WebSocketTicketError("WebSocket ticket is required.")

        digest = self._hash_ticket(raw_ticket.strip())
        now = time.time()

        with self._lock:
            entry = self._tickets.pop(digest, None)
            self._purge_expired_locked(now)

        if entry is None:
            raise WebSocketTicketError("Invalid or already used WebSocket ticket.")

        if entry["expires_at"] <= now:
            raise WebSocketTicketError("WebSocket ticket has expired.")

        if entry["session_id"] != str(session_id):
            raise WebSocketTicketError("WebSocket ticket is not valid for this session.")

        if expected_user_id is not None and entry["user_id"] != str(expected_user_id):
            raise WebSocketTicketError("WebSocket ticket user mismatch.")

        return entry

    def clear(self) -> None:
        with self._lock:
            self._tickets.clear()


ws_ticket_manager = WebSocketTicketManager()
