"""Starts inventree-mcp without its block on newer InvenTree API versions.

inventree-mcp 1.0.0 refuses every API version but 570 and has no setting for it. Here a newer version
only gives a warning in get_server_info. Older versions stay blocked.
"""

from __future__ import annotations

from dataclasses import replace

from inventree_mcp import access
from inventree_mcp.__main__ import main

_evaluate = access.evaluate_compatibility


def evaluate(info: access.ServerInfo) -> access.CompatibilityVerdict:
    verdict = _evaluate(info)
    if verdict.status is access.CompatibilityStatus.NEWER_UNTESTED:
        return replace(verdict, status=access.CompatibilityStatus.VERIFIED, reasons=())
    return verdict


if __name__ == "__main__":
    access.evaluate_compatibility = evaluate
    main()
