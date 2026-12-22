"""Defence in depth behind Cloudflare Tunnel (docs/design.md, Security).

Minuit listens on 127.0.0.1 unless config.toml sets `host`, so by default a
tunnel or proxy (such as cloudflared) is the only way in from outside.
Cloudflare Access should stop anyone but the owner at Cloudflare's edge; this
module makes sure a misconfigured tunnel or Access policy does not leave the
app open anyway:

- A request counts as remote when its Host is not a loopback name, or when it
  carries a header Cloudflare's edge adds (`Cf-Ray`, `Cf-Connecting-Ip`, ...).
  cloudflared connects from 127.0.0.1, so the client address cannot tell.
- It also counts as remote when it carries a header that proxies add (`Forwarded`,
  `Via`, `X-Forwarded-For`, ...). Some proxies, nginx by default, replace the Host
  with the address they forward to, so a visitor's request arrives naming 127.0.0.1.
  A proxy that does that and adds no header can't be told from a local browser:
  docs/configuration.md says what a proxy must pass on.
- When Minuit listens on an address other computers can reach (`host`), a
  request also counts as remote unless it comes from a loopback address:
  anyone on the network can send `Host: 127.0.0.1`.
- [auth] decides what a remote request needs (registry.Auth). Minuit has no
  login of its own; it trusts a sign-in done in front of it:
  - provider "cloudflare-access": a `Cf-Access-Jwt-Assertion` token signed by
    one of the team's Access keys, issued by the team domain, for this
    application's audience tag, and not expired.
  - provider "jwt": the same check for any sign-in service in front of Minuit
    that adds a signed token to each request: its header, its public keys
    (jwks_url), issuer, audience and algorithms come from [auth]. Cloudflare
    Access is this with its settings filled in (registry.cloudflare_token).
  - provider "none": no sign-in is checked.
  - required (default true): a remote request with no sign-in gets 403. Set to
    false, it is let in anonymously. A sign-in that is present but invalid is
    refused either way: it means a mistake or an attack, not "no sign-in".
- With no [auth] or [access] settings, remote requests are refused outright.
- Local requests (the owner's own browser on the PC) pass.

The request's `state.user` is the signed-in email (or subject), or None for a
local or anonymous request; `state.remote` says which side it came from.

Every response also carries `X-Minuit: 1`. The service worker uses it to tell
Minuit's answers from Cloudflare's own error pages (a 530 while the PC sleeps).
The browser protection headers (PROTECTION) go on every response too.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

import jwt

from minuit.registry import CLOUDFLARE_ACCESS, NO_SIGN_IN, Auth, Token, is_loopback

log = logging.getLogger("minuit.access")

LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})
# Headers a proxy puts on a request it passes on. A browser on this computer sends none.
PROXY_HEADERS = frozenset({b"forwarded", b"via", b"x-real-ip", b"x-client-ip", b"x-original-host", b"true-client-ip"})
PROXY_PREFIXES = (b"cf-", b"x-forwarded-")
MARKER = (b"x-minuit", b"1")
# On every response. Pages use only Minuit's own files, so the browser is told to load nothing
# else: text that got past escaping could then neither run nor send anything away. Inline
# styles stay allowed (bar widths, and the ones HTMX and Cytoscape add); inline scripts don't.
# No other site may show Minuit in a frame.
PROTECTION = (
    (b"content-security-policy",
     (b"default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; "
      b"base-uri 'none'; form-action 'self'; frame-ancestors 'none'")),
    (b"x-frame-options", b"DENY"),
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"same-origin"),
)
LEEWAY_SECONDS = 30  # clock skew allowed on exp / iat


class AccessDenied(Exception):
    pass


class KeySource(Protocol):
    def get_signing_key_from_jwt(self, token: str) -> Any: ...


class TokenVerifier:
    """Checks a signed sign-in token (a Cloudflare Access token, or the jwt provider's).
    Fails closed: any doubt is a denial."""

    def __init__(self, token: Token, keys: KeySource | None = None):
        self.issuer = token.issuer
        self.audience = token.audience
        self.algorithms = list(token.algorithms)
        # The service's public keys; PyJWKClient caches them and refetches when
        # a token names a key id it has not seen (services rotate their keys).
        self.keys = keys or jwt.PyJWKClient(token.jwks_url, cache_keys=True, lifespan=3600, timeout=10)

    def verify(self, token: str) -> dict[str, Any]:
        try:
            key = self.keys.get_signing_key_from_jwt(token)
            return jwt.decode(
                token,
                key.key,
                algorithms=self.algorithms,
                audience=self.audience,
                issuer=self.issuer,
                leeway=LEEWAY_SECONDS,
                options={"require": ["exp", "iat", "iss", "aud"]},
            )
        except jwt.PyJWTError as exc:
            raise AccessDenied(str(exc)) from exc


def read_token(headers: dict[bytes, bytes], header: str) -> str:
    """The token in the header named, or "". In Authorization only a Bearer token counts."""
    value = headers.get(header.lower().encode("latin-1"), b"").decode("latin-1").strip()
    if header.lower() != "authorization":
        return value
    scheme, _, rest = value.partition(" ")
    return rest.strip() if scheme.lower() == "bearer" else ""


def _host(headers: dict[bytes, bytes]) -> str:
    host = headers.get(b"host", b"").decode("latin-1").strip().lower()
    if host.startswith("["):  # [::1]:8765
        return host[1:].split("]", 1)[0]
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


def is_remote(headers: dict[bytes, bytes], client: str | None = None, network: bool = False) -> bool:
    """Whether a request came from elsewhere. network: Minuit listens on an address other
    computers can reach, so the client's address must be this computer's too."""
    if any(name in PROXY_HEADERS or name.startswith(PROXY_PREFIXES) for name in headers):
        return True
    if network and (client is None or not is_loopback(client)):
        return True
    return _host(headers) not in LOOPBACK


@dataclass(frozen=True)
class Gate:
    """The running [auth] settings and, for Cloudflare Access, the token checker."""

    auth: Auth
    verifier: TokenVerifier | None = None
    network: bool = False  # Minuit listens on an address other computers can reach


def gate_for(auth: Auth, network: bool = False) -> Gate:
    return Gate(auth, TokenVerifier(auth.token) if auth.token else None, network)


def anonymous_access_warning(auth: Auth, network: bool = False) -> str | None:
    """What the page banner and the log say while requests from elsewhere can get in
    without signing in ([auth] required = false), or None when they cannot."""
    if auth.required:
        return None
    via = "your network, a tunnel or a proxy" if network else "a tunnel or proxy"
    if auth.provider == NO_SIGN_IN:
        return (f"This Minuit is open: anyone who can reach it through {via} can read "
                "everything in it, without signing in.")
    return (f"Sign-in is not required: anyone who can reach this Minuit through {via} can read "
            "everything in it. Signing in only says who someone is.")


LOCAL_ONLY = Gate(Auth())  # before the config is loaded: remote requests are refused


class AccessGuard:
    """ASGI middleware (not BaseHTTPMiddleware, so the event stream is untouched)."""

    def __init__(self, app: Any, gate: Callable[[], Gate | None]):
        # A callable, because the config (and so the gate) is loaded when the
        # app starts, after the middleware stack is built, and follows config.toml.
        self.app = app
        self.gate = gate

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.lower(): v for k, v in scope.get("headers", [])}
        client = scope.get("client")
        gate = self.gate() or LOCAL_ONLY
        remote, user = is_remote(headers, client[0] if client else None, gate.network), None
        if remote:
            reason, user = await self._check(headers, gate)
            if reason:
                log.warning("refused remote request to %s: %s", scope.get("path"), reason)
                await _forbidden(send, reason)
                return
        state = scope.setdefault("state", {})
        state["remote"], state["user"] = remote, user

        async def send_marked(message: dict) -> None:
            if message["type"] == "http.response.start":
                message = {**message, "headers": [*message.get("headers", []), MARKER, *PROTECTION]}
            await send(message)

        await self.app(scope, receive, send_marked)

    async def _check(self, headers: dict[bytes, bytes], gate: Gate) -> tuple[str | None, str | None]:
        """(why the request is refused, or None; the signed-in user, or None)."""
        auth = gate.auth
        if auth.provider == NO_SIGN_IN:
            if auth.required:
                return "remote access is not configured ([auth] in config.toml)", None
            return None, None
        what = "Cloudflare Access token" if auth.provider == CLOUDFLARE_ACCESS else "sign-in token"
        if auth.token is None or gate.verifier is None:  # cannot happen with a loaded config; fail closed
            return "sign-in is not configured", None
        token = read_token(headers, auth.token.header)
        if not token:
            return (f"no {what}" if auth.required else None), None
        try:
            # Fetching the keys can touch the network; keep it off the event loop.
            claims = await asyncio.to_thread(gate.verifier.verify, token)
        except AccessDenied as exc:
            return f"invalid {what}: {exc}", None
        # A service that lets people type in any address says so here. Believing it would let
        # someone read a project by claiming a reader's email. Most services leave it out.
        if claims.get("email") and str(claims.get("email_verified", True)).strip().lower() in ("false", "0"):
            return "the sign-in service has not verified this email address (email_verified is false)", None
        user = claims.get("email") or claims.get("sub")
        return None, user if isinstance(user, str) else None


async def _forbidden(send: Any, reason: str) -> None:
    body = f"Forbidden: {reason}\n".encode()
    await send({"type": "http.response.start", "status": 403, "headers": [
        (b"content-type", b"text/plain; charset=utf-8"), (b"content-length", str(len(body)).encode()),
        (b"cache-control", b"no-store"), MARKER, *PROTECTION,
    ]})
    await send({"type": "http.response.body", "body": body})
