"""Who a client is and which project it is on.

A client opens a socket and is one session from then on, named by a connection id it keeps (it
sends it again when it reconnects, and with every request). The session holds its user and its
project: no request says who it is any other way. It outlives its sockets, for as long as the
server runs: a client that comes back is where it was.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field

from panoptic.panoptic_databases.panoptic.reader import User


@dataclass
class Session:
    id: str
    user: User
    project: str | None = None    # the project it is on
    loading: str | None = None    # asked for, still opening
    resume: str | None = None     # released while the client was away: opened again when it is back
    sids: list[str] = field(default_factory=list)
    left_at: float | None = None   # when its last socket closed

    def on(self, project_id: str) -> bool:
        return project_id in (self.project, self.loading)

    def on_any(self) -> bool:
        return self.project is not None or self.loading is not None

    def view(self) -> dict:
        """The `connection_state` event."""
        return {
            'connection_id': self.id,
            'user': {'id': self.user.id, 'name': self.user.name},
            'connected_project': self.project,
            'loading_project': self.loading,
        }


class Sessions:
    """The sessions of a server. Read from any thread, changed on the event loop."""

    def __init__(self):
        self._by_id: dict[str, Session] = {}
        self._by_sid: dict[str, Session] = {}

    def __iter__(self):
        return iter(list(self._by_id.values()))

    def get(self, session_id: str | None) -> Session | None:
        return self._by_id.get(session_id) if session_id else None

    def of_socket(self, sid: str) -> Session | None:
        return self._by_sid.get(sid)

    def connect(self, sid: str, session_id: str | None, user: User) -> tuple[Session, bool]:
        """The session of a new socket, and whether it is a new one (then of `user`)."""
        session = self.get(session_id)
        new = session is None
        if new:
            session = Session(session_id or uuid.uuid4().hex, user)
            self._by_id[session.id] = session
        session.sids.append(sid)
        session.left_at = None
        self._by_sid[sid] = session
        return session, new

    def disconnect(self, sid: str) -> Session | None:
        """The session of a closed socket when it was its last one, else None."""
        session = self._by_sid.pop(sid, None)
        if session is None:
            return None
        session.sids.remove(sid)
        if session.sids:
            return None
        session.left_at = time.monotonic()
        return session

    def on(self, project_id: str) -> list[Session]:
        """The sessions on a project, or opening it."""
        return [s for s in self if s.on(project_id)]

    def sids_on(self, project_id: str) -> list[str]:
        return [sid for s in self if s.project == project_id for sid in s.sids]
