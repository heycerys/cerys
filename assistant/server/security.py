"""Two auth layers + rate limiting.

1. Tailscale identity: `tailscale serve` sets Tailscale-User-Login for requests from tailnet
   users (and strips client-supplied copies). Only allowed logins get through.
2. Bearer token from config/secrets.toml, entered once in the app.
The server binds to 127.0.0.1, so only tailscale serve (and local processes) can reach it.
"""
import hmac
import time
from collections import defaultdict, deque

from fastapi import HTTPException, Request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from .config import secrets, settings

ALLOWED = {x.lower() for x in settings["server"]["allowed_logins"]}
TOKEN = secrets.get("token", "")
# These only need the Tailscale identity (the app shell and the token check itself).
TOKEN_EXEMPT = {"/api/health"}


class AuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if path == "/v1" or path.startswith("/v1/"):
            return await self._door(request, call_next)
        login = (request.headers.get("tailscale-user-login") or "").lower()
        if login not in ALLOWED:
            return JSONResponse({"error": "forbidden"}, status_code=403)
        if path.startswith("/api/") and path not in TOKEN_EXEMPT:
            auth = request.headers.get("authorization", "")
            given = auth[7:] if auth.lower().startswith("bearer ") else ""
            if not TOKEN or not hmac.compare_digest(given.encode(), TOKEN.encode()):
                return JSONResponse({"error": "bad token"}, status_code=401)
        response = await call_next(request)
        if path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"   # keep conversations out of the phone's browser cache
        return response

    @staticmethod
    async def _door(request: Request, call_next):
        """The model door (/v1, server/door.py): this computer's own tools only, each with its model-only key. The
        phone's token and the Tailscale identity don't open it, and a request relayed by tailscale serve is refused."""
        from . import door

        if not door.is_local(request):
            return door.error(403, "the model door is only for this computer's own tools", "permission_error")
        auth = request.headers.get("authorization", "")
        name = door.key_owner(auth[7:].strip() if auth.lower().startswith("bearer ") else "")
        if name is None:
            return door.error(401, "a model key is needed (scripts/model_keys.py add <tool>)", "authentication_error")
        request.state.door_client = name
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response


_hits: dict[str, deque] = defaultdict(deque)


def rate_limit(bucket: str, per_min: int):
    def dep():
        now = time.monotonic()
        q = _hits[bucket]
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= per_min:
            raise HTTPException(429, "too many requests, slow down")
        q.append(now)
    return dep
