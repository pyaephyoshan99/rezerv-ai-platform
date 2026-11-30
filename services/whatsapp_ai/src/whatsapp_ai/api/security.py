"""Gateway service authentication.

Authentication is middleware rather than a FastAPI dependency because FastAPI decodes
the JSON body before it resolves dependencies. As middleware it is guaranteed to run
before the body is read or validated (FR-14).

The approved mechanism is still open (docs/decisions-and-open-questions.md, D-06). This module
implements the shared bearer token option. A different approved mechanism (mTLS, signed
JWT, mesh identity) replaces `_is_authorized` without changing the rest of the service.
"""

import hmac

from starlette.types import ASGIApp, Receive, Scope, Send

from rezerv_common.http.errors import ErrorCode, error_response
from whatsapp_ai.config import InternalApiAuthMode, Settings

PROTECTED_PATH_PREFIX = "/api/"
_BEARER_PREFIX = "bearer "


class GatewayAuthenticationMiddleware:
    """Checks the gateway's bearer token on every /api/ request before the body is read.

    Other paths (/health, /ready) pass through. With auth mode `disabled` every request
    passes. With no token configured, protected requests get 503
    `authentication_not_configured`; a missing or wrong token gets 401 `unauthorized`.
    """

    def __init__(self, app: ASGIApp, settings: Settings) -> None:
        self.app = app
        self.auth_mode = settings.internal_api_auth_mode
        token = settings.internal_api_token
        self.expected_token = token.get_secret_value().encode() if token else None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Handle one ASGI call, rejecting unauthenticated /api/ requests."""
        if scope["type"] != "http" or not scope["path"].startswith(PROTECTED_PATH_PREFIX):
            await self.app(scope, receive, send)
            return

        if self.auth_mode is InternalApiAuthMode.DISABLED:
            # Settings validation allows this only in development and test.
            await self.app(scope, receive, send)
            return

        if self.expected_token is None:
            response = error_response(503, ErrorCode.AUTHENTICATION_NOT_CONFIGURED)
            await response(scope, receive, send)
            return

        if not self._is_authorized(scope):
            response = error_response(
                401, ErrorCode.UNAUTHORIZED, headers={"WWW-Authenticate": "Bearer"}
            )
            await response(scope, receive, send)
            return

        await self.app(scope, receive, send)

    def _is_authorized(self, scope: Scope) -> bool:
        """Whether the request carries the expected bearer token (compared in constant time)."""
        presented_token = _read_bearer_token(scope)
        if presented_token is None or self.expected_token is None:
            return False
        # Constant-time comparison so response timing does not leak the token.
        return hmac.compare_digest(presented_token, self.expected_token)


def _read_bearer_token(scope: Scope) -> bytes | None:
    """Return the token from the first Authorization header, or None.

    None also covers a non-bearer scheme and an empty token. The scheme is matched
    case-insensitively.
    """
    for header_name, header_value in scope.get("headers", []):
        if header_name == b"authorization":
            value = header_value.decode("latin-1")
            if value.lower().startswith(_BEARER_PREFIX):
                token = value[len(_BEARER_PREFIX) :].strip()
                return token.encode("latin-1") if token else None
            return None
    return None
