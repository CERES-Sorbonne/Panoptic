"""Which web pages may talk to the server.

There is no login, so a page of another site must not reach the API through the user's
browser. `OriginGuard` refuses, for HTTP and websockets:
- an `Origin` that is neither the server itself nor an allowed origin;
- on a server only this machine can reach, a `Host` that is not this machine: another site
  can point its own domain name to 127.0.0.1 and then counts as the same origin.
Programs that are not browsers send no `Origin` and are not concerned.
"""
from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit

from starlette.datastructures import Headers
from starlette.responses import JSONResponse

#: the front in development (vite) and the launcher of the desktop app
APP_ORIGINS = (
    'http://localhost:5173',
    'http://127.0.0.1:5173',
    'tauri://localhost',          # macOS, Linux
    'http://tauri.localhost',     # Windows
    'https://tauri.localhost',
)


def host_name(netloc: str) -> str:
    """`Example.org:8000` → `example.org`, `[::1]:8000` → `::1`; '' when it is malformed."""
    try:
        return urlsplit(f'//{netloc}').hostname or ''
    except ValueError:
        return ''


def origin_netloc(origin: str) -> str | None:
    """`https://Example.org:8000` → `example.org:8000`; None for `null` or a malformed origin."""
    try:
        return urlsplit(origin).netloc.lower() or None
    except ValueError:
        return None


def is_loopback(host: str | None) -> bool:
    """Whether `host` (a name or an address, without port) is only this machine."""
    if not host:
        return False
    host = host.lower()
    if host == 'localhost' or host.endswith('.localhost'):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class OriginGuard:
    def __init__(self, app, allowed_origins=(), loopback_only: bool = False):
        self.app = app
        self.allowed_origins = frozenset(allowed_origins)
        # a proxy in front of a local server keeps the public name in Host
        self.allowed_hosts = {host_name(origin_netloc(o) or '') for o in self.allowed_origins} - {''}
        self.loopback_only = loopback_only

    async def __call__(self, scope, receive, send):
        if scope['type'] not in ('http', 'websocket'):
            return await self.app(scope, receive, send)
        problem = self._problem(Headers(scope=scope))
        if problem is None:
            return await self.app(scope, receive, send)
        if scope['type'] == 'websocket':
            return await send({'type': 'websocket.close', 'code': 1008, 'reason': 'Forbidden'})
        response = JSONResponse({'name': 'HTTPException', 'message': problem}, status_code=403)
        await response(scope, receive, send)

    def _problem(self, headers: Headers) -> str | None:
        host = headers.get('host', '')
        if self.loopback_only and host:
            name = host_name(host)
            if not is_loopback(name) and name not in self.allowed_hosts:
                return f'Host {host!r} refused: add its address to allowed_origins'
        origin = headers.get('origin')
        if origin is None or origin in self.allowed_origins:
            return None
        # a browser cannot forge X-Forwarded-Host towards another site
        own = {h.strip().lower() for h in (host, headers.get('x-forwarded-host', '')) if h}
        if origin_netloc(origin) in own:
            return None
        return f'Origin {origin!r} refused: add it to allowed_origins'
