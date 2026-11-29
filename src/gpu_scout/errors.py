"""Public errors must be actionable and must never expose provider credentials."""

from mcp.server.mcpserver.exceptions import ToolError

__all__ = ["ToolError"]
