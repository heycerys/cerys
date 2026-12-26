"""The `remember` tool: append a durable fact to the user's long-term memory."""
from .. import memory
from . import Tool, ToolError, register


def remember(text: str) -> str:
    try:
        return memory.remember(text)
    except ValueError as e:
        raise ToolError(str(e))


register(Tool(
    name="remember",
    description="Remember a durable fact about the user or their preferences across conversations. Use it when the user says 'remember that...' or when something is clearly worth keeping.",
    parameters={"type": "object", "properties": {
        "text": {"type": "string", "description": "Short fact to remember, e.g. 'prefers tea over coffee'"},
    }, "required": ["text"]},
    handler=remember,
    status="Saving to memory",
    summarize=lambda a, r: "Saved to memory",
))
