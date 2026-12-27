"""Stands in for inventree-mcp: remembers a plan until it is applied."""

import os

from fastmcp import FastMCP

mcp, plans = FastMCP("child"), []


@mcp.tool
def plan(text: str) -> int:
    plans.append(text)
    return len(plans) - 1


@mcp.tool
def apply(plan_id: int) -> str:
    return plans[plan_id]


@mcp.tool
def environment() -> list[str]:
    return sorted(os.environ)


@mcp.tool
def crash() -> None:
    os._exit(1)


mcp.run(show_banner=False)
