"""InvenTree: runs eiaro/inventree-mcp as a child process, through ``inventree_child``.

One child serves all requests, because it keeps planned changes in memory
between the plan call and the apply call.
"""

from __future__ import annotations

import os
import sys

from fastmcp import FastMCP
from fastmcp.client.transports import StdioTransport
from fastmcp.server import create_proxy

COMMAND = ["-m", "mcp_gateway.inventree_child"]


def build() -> FastMCP:
    # Only what the child needs: it must not see the other services' secrets.
    env = {
        "PATH": os.environ.get("PATH", ""),
        "INVENTREE_BASE_URL": os.environ["INVENTREE_BASE_URL"],
        "INVENTREE_API_TOKEN": os.environ["INVENTREE_API_TOKEN"],
        "INVENTREE_MCP_WRITE_ENABLED": os.getenv("INVENTREE_WRITE_ENABLED") or "false",
    }
    return create_proxy(StdioTransport(sys.executable, COMMAND, env=env), name="InvenTree")
