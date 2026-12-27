"""One MCP connector for several services, behind any OpenID Connect provider.

Every tool carries its service in its name (``digikey_get_part``) and title
("DigiKey: Get part"). A service is on when its variables are set.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Sequence
from urllib.parse import urlsplit

from fastmcp import FastMCP
from fastmcp.server.auth import AccessToken, RemoteAuthProvider
from fastmcp.server.auth.providers.jwt import JWTVerifier
from fastmcp.server.transforms import GetToolNext, Transform
from fastmcp.tools.base import Tool
from fastmcp.utilities.versions import VersionSpec
from starlette.requests import Request
from starlette.responses import PlainTextResponse

from mcp_gateway import digikey, inventree

# prefix: (display name, variable that turns it on, builder, note for Claude)
SERVICES: dict[str, tuple[str, str, Callable[[], FastMCP], str]] = {
    "inventree": (
        "InvenTree",
        "INVENTREE_BASE_URL",
        inventree.build,
        (
            "inventree_* tools are the user's own inventory. Their descriptions name each other without the "
            "inventree_ prefix. If one fails, call inventree_get_server_info. To change anything, call an "
            "inventree_plan_* tool, show the user the plan, and apply it only after they agree."
        ),
    ),
    "digikey": (
        "DigiKey",
        "DIGIKEY_CLIENT_ID",
        digikey.build,
        (
            "digikey_* tools are the DigiKey shop: its stock is not the user's stock. Calls are limited per "
            "day. One search already returns stock and prices, so do not look every result up again."
        ),
    ),
}


class Titled(Transform):
    """Puts the service name in front of each tool's title."""

    def __init__(self, service: str) -> None:
        self.service = service

    def _title(self, tool: Tool) -> Tool:
        title = tool.title or (tool.annotations and tool.annotations.title)
        title = f"{self.service}: {title or tool.name.replace('_', ' ')}"
        annotations = tool.annotations and tool.annotations.model_copy(update={"title": title})
        return tool.model_copy(update={"title": title, "annotations": annotations})

    async def list_tools(self, tools: Sequence[Tool]) -> Sequence[Tool]:
        return [self._title(tool) for tool in tools]

    async def get_tool(
        self, name: str, call_next: GetToolNext, *, version: VersionSpec | None = None
    ) -> Tool | None:
        tool = await call_next(name, version=version)
        return tool and self._title(tool)


class AllowedUsers(JWTVerifier):
    """Accepts tokens for this server, but only from the listed users."""

    def __init__(self, allowed: frozenset[str], **options: object) -> None:
        super().__init__(**options)  # type: ignore[arg-type]
        self.allowed = allowed

    async def verify_token(self, token: str) -> AccessToken | None:
        verified = await super().verify_token(token)
        return verified if verified and verified.claims.get("sub") in self.allowed else None


def auth() -> RemoteAuthProvider:
    url, issuer = os.environ["PUBLIC_URL"], os.environ["OIDC_ISSUER"]
    allowed = frozenset(s.strip() for s in os.environ["ALLOWED_SUBJECTS"].split(",") if s.strip())
    if not allowed:
        raise SystemExit("ALLOWED_SUBJECTS must list at least one user ID")
    parts = urlsplit(url)
    if parts.path in ("", "/") or url.endswith("/"):
        raise SystemExit("PUBLIC_URL must be the full connector address, such as https://mcp.example.com/mcp")
    return RemoteAuthProvider(
        token_verifier=AllowedUsers(
            allowed,
            jwks_uri=os.getenv("OIDC_JWKS_URL") or f"{issuer.rstrip('/')}/.well-known/jwks.json",
            issuer=issuer,
            audience=url,
            algorithm=os.getenv("OIDC_ALGORITHM") or "RS256",
            required_scopes=[os.getenv("OIDC_SCOPE") or "mcp:use"],
        ),
        authorization_servers=[issuer],  # type: ignore[list-item]
        base_url=f"{parts.scheme}://{parts.netloc}",
    )


def build(*, with_auth: bool = True) -> FastMCP:
    enabled = {prefix: service for prefix, service in SERVICES.items() if os.getenv(service[1])}
    if not enabled:
        raise SystemExit("Set INVENTREE_BASE_URL or DIGIKEY_CLIENT_ID to turn a service on")
    gateway = FastMCP(
        " + ".join(name for name, *_ in enabled.values()),
        auth=auth() if with_auth else None,
        instructions="\n".join(note for *_, note in enabled.values()),
    )
    for prefix, (name, _, builder, _) in enabled.items():
        server = builder()
        server.add_transform(Titled(name))
        gateway.mount(server, namespace=prefix)

    @gateway.custom_route("/healthz", methods=["GET"])
    async def healthz(_: Request) -> PlainTextResponse:
        return PlainTextResponse("ok")

    return gateway


def main() -> None:
    if "--stdio" in sys.argv:  # for trying it out locally, without sign-in
        build(with_auth=False).run(show_banner=False)
    else:
        build().run(
            transport="http",
            host="0.0.0.0",
            port=8000,
            path=urlsplit(os.environ["PUBLIC_URL"]).path,
            stateless_http=True,
            show_banner=False,
        )


if __name__ == "__main__":
    main()
