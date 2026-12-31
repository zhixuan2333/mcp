import json
import socket
import threading
import time
from pathlib import Path

import httpx
import jwt
import pytest
import uvicorn
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from mcp_gateway import inventree, server

KEY, OTHER_KEY = (rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in range(2))
SERVICE_VARIABLES = (
    "INVENTREE_BASE_URL",
    "INVENTREE_API_TOKEN",
    "DIGIKEY_CLIENT_ID",
    "DIGIKEY_CLIENT_SECRET",
)


def serve(app):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    running = uvicorn.Server(uvicorn.Config(app, port=port, log_level="warning"))
    threading.Thread(target=running.run, daemon=True).start()
    while not running.started:
        time.sleep(0.02)
    return f"http://127.0.0.1:{port}"


class Outside:
    """The sign-in provider's keys and a fake DigiKey."""

    def __init__(self):
        self.calls: list[str] = []
        self.accounts: list[str | None] = []
        self.status = 200
        self.url = serve(
            Starlette(
                routes=[
                    Route("/.well-known/jwks.json", self.keys),
                    Route("/v1/oauth2/token", self.token, methods=["POST"]),
                    Route("/{path:path}", self.api, methods=["GET", "POST"]),
                ]
            )
        )

    async def keys(self, _: Request):
        jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key()))
        return JSONResponse({"keys": [{**jwk, "kid": "k1", "alg": "RS256", "use": "sig"}]})

    async def token(self, request: Request):
        self.calls.append("token")
        form = await request.form()
        good = (form["client_id"], form["client_secret"], form["grant_type"]) == (
            "id",
            "secret",
            "client_credentials",
        )
        return JSONResponse({"access_token": "t", "expires_in": 599}) if good else Response(status_code=401)

    async def api(self, request: Request):
        path = request.url.path
        self.calls.append(path)
        self.accounts.append(request.headers.get("x-digikey-account-id"))
        if self.status != 200:
            return Response(status_code=self.status, headers={"Retry-After": "9"})
        if path.startswith("/orderstatus"):
            order = {"SalesOrderId": 5, "ShippingAddress": {"City": "x"}, "Lines": [{"Qty": 2, "Note": None}]}
            return JSONResponse({"Orders": [order]})
        breaks = [{"BreakQuantity": 1, "UnitPrice": 10.0}, {"BreakQuantity": 100, "UnitPrice": 7.5}]
        product = {"ProductVariations": [{"DigiKeyProductNumber": "1-ND", "StandardPricing": breaks}]}
        return JSONResponse({"ProductsCount": 1, "Products": [product], "Product": product})


@pytest.fixture
def outside(monkeypatch):
    fake = Outside()
    for name in SERVICE_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    for name, value in {
        "PUBLIC_URL": "https://mcp.example.com/mcp",
        "OIDC_ISSUER": "https://id.example.com",
        "OIDC_JWKS_URL": f"{fake.url}/.well-known/jwks.json",
        "ALLOWED_SUBJECTS": "alice, bob",
        "DIGIKEY_API_BASE": fake.url,
    }.items():
        monkeypatch.setenv(name, value)
    return fake


@pytest.fixture
def with_digikey(outside, monkeypatch):
    monkeypatch.setenv("DIGIKEY_CLIENT_ID", "id")
    monkeypatch.setenv("DIGIKEY_CLIENT_SECRET", "secret")
    monkeypatch.setenv("DIGIKEY_ACCOUNT_ID", "42")
    return outside


@pytest.fixture
def with_inventree(outside, monkeypatch):
    monkeypatch.setenv("INVENTREE_BASE_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("INVENTREE_API_TOKEN", "x")
    return outside


def start():
    return serve(server.build().http_app(path="/mcp", stateless_http=True))


def token(key=KEY, **changes):
    claims = {
        "iss": "https://id.example.com",
        "aud": "https://mcp.example.com/mcp",
        "sub": "alice",
        "scope": "mcp:use",
        "exp": time.time() + 60,
    }
    return jwt.encode({**claims, **changes}, key, algorithm="RS256", headers={"kid": "k1"})


def post(base, method, bearer=None, **params):
    headers = {"accept": "application/json, text/event-stream"}
    if bearer:
        headers["authorization"] = f"Bearer {bearer}"
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    return httpx.post(f"{base}/mcp", json=body, headers=headers, timeout=30)


def call(base, name, **arguments):
    response = post(base, "tools/call", token(), name=name, arguments=arguments)
    assert response.status_code == 200, response.text
    text = response.text
    if not text.startswith("{"):
        text = next(line[6:] for line in text.splitlines() if line.startswith("data: "))
    return json.loads(text)["result"]


def test_only_listed_users_get_in(with_digikey):
    base = start()
    assert post(base, "tools/list", token()).status_code == 200
    assert post(base, "tools/list", token(sub="bob")).status_code == 200
    refused = post(base, "tools/list")
    assert refused.status_code == 401
    assert (
        "https://mcp.example.com/.well-known/oauth-protected-resource/mcp"
        in refused.headers["www-authenticate"]
    )
    for bad in (
        "abc",
        token(sub="mallory"),
        token(aud="https://other.example.com/mcp"),
        token(iss="https://evil.example.com"),
        token(exp=time.time() - 60),
        token(key=OTHER_KEY),
        jwt.encode({"sub": "alice"}, None, algorithm="none"),
    ):
        assert post(base, "tools/list", bad).status_code == 401
    assert post(base, "tools/list", token(scope="openid")).status_code in (401, 403)


def test_metadata_points_to_the_provider(with_digikey):
    data = httpx.get(f"{start()}/.well-known/oauth-protected-resource/mcp").json()
    assert data["resource"] == "https://mcp.example.com/mcp"
    assert [s.rstrip("/") for s in data["authorization_servers"]] == ["https://id.example.com"]
    assert data["scopes_supported"] == ["mcp:use"]


def test_every_tool_says_which_service_it_belongs_to(with_digikey, with_inventree):
    response = post(start(), "tools/list", token()).text
    line = response if response.startswith("{") else response.split("data: ", 1)[1].splitlines()[0]
    tools = {t["name"]: t["title"] for t in json.loads(line)["result"]["tools"]}
    assert "inventree_search_parts" in tools and "digikey_search_parts" in tools
    for name, title in tools.items():
        assert title.startswith({"inventree": "InvenTree: ", "digikey": "DigiKey: "}[name.split("_")[0]])
    assert "inventree_apply_write_plan" not in tools  # writing is off unless asked for


def test_plan_survives_between_requests_and_a_crash_is_repaired(with_inventree, with_digikey, monkeypatch):
    monkeypatch.setattr(inventree, "COMMAND", [str(Path(__file__).with_name("stateful_child.py"))])
    base = start()
    for text in ("first", "second"):
        plan_id = call(base, "inventree_plan", text=text)["structuredContent"]["result"]
        assert call(base, "inventree_apply", plan_id=plan_id)["structuredContent"]["result"] == text
    seen = call(base, "inventree_environment")["structuredContent"]["result"]
    assert "INVENTREE_API_TOKEN" in seen and not [name for name in seen if "DIGIKEY" in name]
    call_failed = post(base, "tools/call", token(), name="inventree_crash", arguments={})
    assert call_failed.status_code == 200
    assert call(base, "digikey_search_parts", keywords="x")["structuredContent"]["total"] == 1
    for _ in range(5):
        result = call(base, "inventree_plan", text="again")
        if not result.get("isError"):
            break
        time.sleep(0.5)
    assert result["structuredContent"]["result"] == 0


def fake_inventree(api_version, calls):
    async def answer(request: Request):
        calls.append(f"{request.method} {request.url.path}")
        if request.url.path == "/api/":
            return JSONResponse({"server": "InvenTree", "version": "1.8.0", "apiVersion": api_version})
        return JSONResponse({"count": 0, "next": None, "previous": None, "results": []})

    return serve(Starlette(routes=[Route("/{path:path}", answer, methods=["GET", "POST"])]))


@pytest.mark.parametrize("api_version", [570, 614, 9999])
def test_inventree_570_and_newer_work(with_inventree, monkeypatch, api_version):
    calls = []
    monkeypatch.setenv("INVENTREE_BASE_URL", fake_inventree(api_version, calls))
    base = start()
    info = call(base, "inventree_get_server_info")["structuredContent"]
    assert info["ordinary_operations_allowed"] and not info["blocking_reasons"]
    assert bool(info["warnings"]) == (api_version > 570)
    assert not call(base, "inventree_list_companies").get("isError")
    assert "GET /api/company/" in calls


def test_older_inventree_stays_blocked(with_inventree, monkeypatch):
    calls = []
    monkeypatch.setenv("INVENTREE_BASE_URL", fake_inventree(569, calls))
    result = call(start(), "inventree_list_companies")
    assert result["isError"] and "[incompatible_version]" in result["content"][0]["text"]
    assert set(calls) == {"GET /api/"}


def test_digikey_uses_few_calls(with_digikey):
    base = start()
    for quantity, unit in ((1, 10.0), (99, 10.0), (100, 7.5)):
        found = call(base, "digikey_get_part", product_number="A/B 1", quantity=quantity)["structuredContent"]
        assert found["price_for_quantity"]["options"][0]["unit_price"] == unit
    assert with_digikey.calls == ["token", "/products/v4/search/A/B 1/productdetails"]


def test_digikey_orders_leave_out_addresses(with_digikey):
    found = call(start(), "digikey_list_orders")["structuredContent"]
    assert found == {"Orders": [{"SalesOrderId": 5, "Lines": [{"Qty": 2}]}]}
    assert with_digikey.accounts == ["42"]


def test_digikey_errors_are_explained(with_digikey):
    base = start()
    with_digikey.status = 429
    result = call(base, "digikey_search_parts", keywords="x")
    assert result["isError"] and "Retry in 9 s" in result["content"][0]["text"]


def test_refuses_to_start_half_configured(outside, with_digikey, monkeypatch):
    monkeypatch.setenv("ALLOWED_SUBJECTS", " , ")
    with pytest.raises(SystemExit, match="ALLOWED_SUBJECTS"):
        server.build()
    monkeypatch.setenv("ALLOWED_SUBJECTS", "alice")
    monkeypatch.setenv("PUBLIC_URL", "https://mcp.example.com")
    with pytest.raises(SystemExit, match="PUBLIC_URL"):
        server.build()
    monkeypatch.delenv("DIGIKEY_CLIENT_ID")
    with pytest.raises(SystemExit, match="turn a service on"):
        server.build()
