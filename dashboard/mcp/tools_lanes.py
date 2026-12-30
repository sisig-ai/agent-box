"""MCP tools: Ops Board lanes (columns).

The board has four fixed lanes — Scouting, Building, Proving, Shipped — in that
order. Lanes cannot be added, renamed, reordered or deleted through any
interface, so the only lane tool is ``list_lanes``.
"""

from .. import db, kanban
from .protocol import tool_spec


def list_lanes(_args):
    with db.get_db() as conn:
        return {"lanes": kanban.lanes(conn)}


TOOLS = {
    "list_lanes": {
        "spec": tool_spec(
            "list_lanes",
            "List lanes",
            "Board columns in fixed display order (Scouting, Building, Proving, "
            "Shipped) with live and archived card counts.",
            read_only=True,
        ),
        "handler": list_lanes,
    },
}
