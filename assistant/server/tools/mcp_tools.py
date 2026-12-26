"""MCP tools registered from config/mcp.toml (see server/mcp.py)."""
from .. import mcp, permissions
from . import Tool, ToolError, register


def _ask_mode(args: dict) -> bool:
    return not permissions.is_trust()


def _register(spec: dict) -> None:
    client = spec["client"]
    server = spec["server"]
    tool = spec["tool"]
    name = spec["name"]
    perm = spec["permission"]

    def handler(**args):
        try:
            return client.call_tool(tool, args)
        except mcp.McpError as e:
            raise ToolError(str(e))
        except Exception as e:  # noqa: BLE001
            raise ToolError(f"MCP tool failed ({type(e).__name__})")

    kwargs = {}
    if perm == "confirm":
        kwargs = {"needs_confirmation": True, "always_confirm": True}
    elif perm == "trust":
        kwargs = {"confirm_if": _ask_mode}
    register(Tool(
        name=name,
        description=f"[MCP:{server}] {spec['description']}",
        parameters=spec["input_schema"],
        handler=handler,
        status=f"Using {server}",
        summarize=lambda a, r: f"{server}: {tool}",
        **kwargs,
    ))


for _spec in mcp.load_tools():
    try:
        _register(_spec)
    except Exception:  # noqa: BLE001 - one bad tool schema must not break the others
        import logging
        logging.getLogger(__name__).exception("MCP tool %s skipped", _spec.get("name"))
