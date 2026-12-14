"""In-memory per-session state (attempts, status). Swap for Redis/DB later."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone


class SessionStore:
    def __init__(self):
        self._s: dict[str, dict] = {}

    def ensure(self, session_id: str | None) -> str:
        sid = session_id or str(uuid.uuid4())
        self._s.setdefault(sid, {"attempts": 0, "status": "pending"})
        return sid

    def get(self, session_id: str) -> dict | None:
        return self._s.get(session_id)

    def bump_attempt(self, session_id: str) -> int:
        self._s[session_id]["attempts"] += 1
        return self._s[session_id]["attempts"]

    def set_status(self, session_id: str, status: str, **extra) -> None:
        self._s[session_id]["status"] = status
        self._s[session_id].update(extra)

    def mark_imported(self, session_id: str, rows: int) -> None:
        self.set_status(
            session_id, "imported",
            imported_at=datetime.now(timezone.utc).isoformat(), rows=rows,
        )


sessions = SessionStore()
