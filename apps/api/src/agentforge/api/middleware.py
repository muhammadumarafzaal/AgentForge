import re
import time
from uuid import uuid4

import structlog
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

log = structlog.get_logger()

CLIENT_HEADER = "x-agentforge-client"
_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
_REQUEST_ID = re.compile(r"^[A-Za-z0-9_\-]{8,64}$")


class RequestContextMiddleware:
    """Request ids, access logging, security headers and CSRF protection.

    Written as plain ASGI because BaseHTTPMiddleware interferes with streaming responses.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        supplied = headers.get("x-request-id", "")
        request_id = supplied if _REQUEST_ID.match(supplied) else uuid4().hex
        scope.setdefault("state", {})["request_id"] = request_id
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)

        started = time.perf_counter()
        status = 500

        async def send_wrapper(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                out = MutableHeaders(scope=message)
                out["x-request-id"] = request_id
                out["x-content-type-options"] = "nosniff"
                out.setdefault("cache-control", "no-store")
            await send(message)

        try:
            if self._is_forgeable(scope["method"], headers):
                body = {
                    "error": {
                        "code": "csrf",
                        "message": f"Send the {CLIENT_HEADER} header with cookie-authenticated "
                        "requests.",
                        "details": None,
                        "request_id": request_id,
                    }
                }
                await JSONResponse(body, 403)(scope, receive, send_wrapper)
            else:
                await self.app(scope, receive, send_wrapper)
        finally:
            log.info(
                "request",
                method=scope["method"],
                path=scope["path"],
                status=status,
                duration_ms=round((time.perf_counter() - started) * 1000, 1),
            )

    @staticmethod
    def _is_forgeable(method: str, headers: Headers) -> bool:
        """A cross-site form can send cookies but cannot set a custom header."""
        return (
            method not in _SAFE_METHODS
            and "authorization" not in headers
            and CLIENT_HEADER not in headers
        )
