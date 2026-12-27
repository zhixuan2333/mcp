"""DigiKey: part search, prices, substitutes, and the account's own orders.

Signs in with the app's client ID and secret (client credentials). DigiKey allows
1000 product calls a day, so every tool makes one call, prices for a quantity are
worked out here, and part data is cached for a few minutes.
"""

from __future__ import annotations

import asyncio
import os
import time
from collections import OrderedDict
from collections.abc import Callable
from datetime import date
from typing import Annotated, Any
from urllib.parse import quote

import httpx
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field

PRODUCTS = "/products/v4/search"
ORDERS = "/orderstatus/v4"
CACHE_ENTRIES = 1000
READ_ONLY = {"readOnlyHint": True, "openWorldHint": True}
# Left out of orders: no tool needs names, addresses or contact data.
PRIVATE_KEYS = ("address", "contact", "email", "phone", "firstname", "lastname")


class DigiKey:
    def __init__(
        self,
        client_id: str,
        client_secret: str,
        *,
        account_id: str = "",
        base_url: str = "https://api.digikey.com",
        site: str = "US",
        language: str = "en",
        currency: str = "USD",
        cache_seconds: int = 600,
    ) -> None:
        self.credentials = {"client_id": client_id, "client_secret": client_secret}
        self.account_id = account_id
        self.locale = {
            "X-DIGIKEY-Locale-Site": site,
            "X-DIGIKEY-Locale-Language": language,
            "X-DIGIKEY-Locale-Currency": currency,
        }
        self.cache_seconds = cache_seconds
        self.http = httpx.AsyncClient(base_url=base_url, timeout=30)
        self._cache: OrderedDict[tuple, tuple[float, Any]] = OrderedDict()
        self._token, self._token_expires, self._lock = "", 0.0, asyncio.Lock()

    async def _access_token(self) -> str:
        async with self._lock:
            if time.monotonic() >= self._token_expires:
                response = await self.http.post(
                    "/v1/oauth2/token", data={**self.credentials, "grant_type": "client_credentials"}
                )
                if response.is_error:
                    raise ToolError(f"DigiKey rejected the client ID or secret ({response.status_code}).")
                body = response.json()
                self._token = body["access_token"]
                self._token_expires = time.monotonic() + int(body["expires_in"]) - 60
            return self._token

    async def call(
        self, method: str, path: str, *, reduce: Callable[[Any], Any], cache: bool = False, **request: Any
    ) -> Any:
        """Call DigiKey once and return ``reduce(response)``."""
        key = (method, path, repr(request))
        if cache and (hit := self._cache.get(key)) and hit[0] > time.monotonic():
            return hit[1]
        try:
            headers = {
                "Authorization": f"Bearer {await self._access_token()}",
                "X-DIGIKEY-Client-Id": self.credentials["client_id"],
                "Accept": "application/json",
                **self.locale,
            }
            if self.account_id:
                headers["X-DIGIKEY-Account-Id"] = self.account_id
            response = await self.http.request(method, path, headers=headers, **request)
        except httpx.HTTPError as exc:
            raise ToolError(f"DigiKey could not be reached ({type(exc).__name__}).") from None
        if response.is_error:
            raise ToolError(_explain(response))
        result = reduce(response.json())
        if cache and self.cache_seconds:
            self._cache[key] = (time.monotonic() + self.cache_seconds, result)
            while len(self._cache) > CACHE_ENTRIES:
                self._cache.popitem(last=False)
        return result


def _explain(response: httpx.Response) -> str:
    code = response.status_code
    if code == 401:
        return "DigiKey refused the request (401): the app may not have this API enabled."
    if code == 403:
        return "DigiKey refused access to this data (403)."
    if code == 404:
        return "DigiKey found nothing under that number (404)."
    if code == 429:
        wait = response.headers.get("Retry-After")
        return "DigiKey's rate limit is reached (429)." + (f" Retry in {wait} s." if wait else "")
    return f"DigiKey answered with an error ({code})."


def _url(value: str | None) -> str | None:
    return f"https:{value}" if value and value.startswith("//") else value or None


def price_at(breaks: list[dict[str, Any]], quantity: int) -> float | None:
    """Unit price of the highest break that ``quantity`` reaches."""
    reached = [b for b in breaks if b["quantity"] <= quantity]
    return max(reached, key=lambda b: b["quantity"])["unit_price"] if reached else None


def part(product: dict[str, Any], *, parameters: bool) -> dict[str, Any]:
    """The useful fields of a V4 product."""
    description = product.get("Description") or {}
    result = {
        "manufacturer": (product.get("Manufacturer") or {}).get("Name"),
        "mpn": product.get("ManufacturerProductNumber"),
        "description": description.get("DetailedDescription") or description.get("ProductDescription"),
        "status": (product.get("ProductStatus") or {}).get("Status"),
        "stock": product.get("QuantityAvailable"),
        "lead_weeks": product.get("ManufacturerLeadWeeks"),
        "category": (product.get("Category") or {}).get("Name"),
        "url": product.get("ProductUrl"),
        "datasheet": _url(product.get("DatasheetUrl")),
        "packaging": [
            {
                "digikey_number": v.get("DigiKeyProductNumber"),
                "type": (v.get("PackageType") or {}).get("Name"),
                "stock": v.get("QuantityAvailableforPackageType"),
                "minimum_order": v.get("MinimumOrderQuantity"),
                "price_breaks": [
                    {"quantity": b["BreakQuantity"], "unit_price": b["UnitPrice"]}
                    for b in v.get("StandardPricing") or []
                ],
            }
            for v in product.get("ProductVariations") or []
        ],
    }
    if parameters:
        result["parameters"] = {p["ParameterText"]: p["ValueText"] for p in product.get("Parameters") or []}
        result["compliance"] = product.get("Classifications")
    return result


def without_private(value: Any) -> Any:
    """Drop empty values and personal data from an order."""
    if isinstance(value, dict):
        return {
            k: without_private(v)
            for k, v in value.items()
            if v not in (None, "", [], {}) and not any(p in k.lower() for p in PRIVATE_KEYS)
        }
    if isinstance(value, list):
        return [without_private(v) for v in value]
    return value


def build() -> FastMCP:
    digikey = DigiKey(
        os.environ["DIGIKEY_CLIENT_ID"],
        os.environ["DIGIKEY_CLIENT_SECRET"],
        account_id=os.getenv("DIGIKEY_ACCOUNT_ID", ""),
        base_url=os.getenv("DIGIKEY_API_BASE") or "https://api.digikey.com",
        site=os.getenv("DIGIKEY_SITE") or "US",
        language=os.getenv("DIGIKEY_LANGUAGE") or "en",
        currency=os.getenv("DIGIKEY_CURRENCY") or "USD",
    )
    mcp = FastMCP("DigiKey")

    @mcp.tool(title="Search parts", annotations=READ_ONLY)
    async def search_parts(
        keywords: Annotated[
            str, Field(min_length=1, max_length=250, description="Words, MPN or DigiKey number")
        ],
        limit: Annotated[int, Field(ge=1, le=50)] = 5,
        offset: Annotated[int, Field(ge=0)] = 0,
        in_stock_only: bool = False,
    ) -> dict[str, Any]:
        """Search DigiKey. Returns stock, packaging and price breaks for each part."""
        body: dict[str, Any] = {"Keywords": keywords, "Limit": limit, "Offset": offset}
        if in_stock_only:
            body["FilterOptionsRequest"] = {"SearchOptions": ["InStock"]}

        def reduce(data: Any) -> dict[str, Any]:
            return {
                "source": "DigiKey",
                "total": data.get("ProductsCount"),
                "currency": (data.get("SearchLocaleUsed") or {}).get("Currency"),
                "parts": [part(p, parameters=False) for p in data.get("Products") or []],
            }

        return await digikey.call("POST", f"{PRODUCTS}/keyword", json=body, reduce=reduce, cache=True)

    @mcp.tool(title="Get part", annotations=READ_ONLY)
    async def get_part(
        product_number: Annotated[
            str, Field(min_length=1, max_length=100, description="DigiKey number or MPN")
        ],
        quantity: Annotated[int | None, Field(ge=1, description="Also give the price for this many")] = None,
    ) -> dict[str, Any]:
        """Get one part with its parameters, datasheet, stock and price breaks."""

        def reduce(data: Any) -> dict[str, Any]:
            return {
                "source": "DigiKey",
                "currency": (data.get("SearchLocaleUsed") or {}).get("Currency"),
                **part(data.get("Product") or {}, parameters=True),
            }

        path = f"{PRODUCTS}/{quote(product_number, safe='')}/productdetails"
        found = await digikey.call("GET", path, reduce=reduce, cache=True)
        if quantity is None:
            return found
        prices = []
        for option in found["packaging"]:
            unit = price_at(option["price_breaks"], quantity)
            if unit is not None and quantity >= (option["minimum_order"] or 1):
                total = round(unit * quantity, 4)
                prices.append(
                    {"digikey_number": option["digikey_number"], "unit_price": unit, "total": total}
                )
        return {**found, "price_for_quantity": {"quantity": quantity, "options": prices}}

    @mcp.tool(title="Find substitutes", annotations=READ_ONLY)
    async def find_substitutes(
        product_number: Annotated[
            str, Field(min_length=1, max_length=100, description="DigiKey number or MPN")
        ],
    ) -> dict[str, Any]:
        """List the parts DigiKey suggests as substitutes."""

        def reduce(data: Any) -> dict[str, Any]:
            return {
                "source": "DigiKey",
                "substitutes": [
                    {
                        "type": s.get("SubstituteType"),
                        "manufacturer": (s.get("Manufacturer") or {}).get("Name"),
                        "mpn": s.get("ManufacturerProductNumber"),
                        "digikey_number": s.get("DigiKeyProductNumber"),
                        "description": s.get("Description"),
                    }
                    for s in data.get("ProductSubstitutes") or []
                ],
            }

        path = f"{PRODUCTS}/{quote(product_number, safe='')}/substitutions"
        return await digikey.call("GET", path, reduce=reduce, cache=True)

    if digikey.account_id:

        @mcp.tool(title="List orders", annotations=READ_ONLY)
        async def list_orders(
            start_date: date | None = None,
            end_date: date | None = None,
            page: Annotated[int, Field(ge=1)] = 1,
            page_size: Annotated[int, Field(ge=1, le=25)] = 10,
        ) -> dict[str, Any]:
            """List the account's DigiKey orders, optionally between two dates."""
            params: dict[str, Any] = {"PageNumber": page, "PageSize": page_size}
            if start_date:
                params["StartDate"] = start_date.isoformat()
            if end_date:
                params["EndDate"] = end_date.isoformat()
            return await digikey.call("GET", f"{ORDERS}/orders", params=params, reduce=without_private)

        @mcp.tool(title="Get order", annotations=READ_ONLY)
        async def get_order(sales_order_id: Annotated[int, Field(ge=1)]) -> dict[str, Any]:
            """Get one of the account's DigiKey orders with its lines, quantities and prices."""
            return await digikey.call("GET", f"{ORDERS}/salesorder/{sales_order_id}", reduce=without_private)

    return mcp
