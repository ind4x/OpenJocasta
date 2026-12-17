"""MCP (Model Context Protocol) layer for Jocasta."""

from jocasta.mcp.client import MCPClient
from jocasta.mcp.protocol import MCPError, MCPNotification, MCPRequest, MCPResponse
from jocasta.mcp.server import MCPServer
from jocasta.mcp.transport import (
    InProcessTransport,
    MCPTransport,
    SSETransport,
    StdioTransport,
    StreamableHTTPTransport,
)

__all__ = [
    "MCPClient",
    "MCPError",
    "MCPNotification",
    "MCPRequest",
    "MCPResponse",
    "MCPServer",
    "MCPTransport",
    "InProcessTransport",
    "SSETransport",
    "StdioTransport",
    "StreamableHTTPTransport",
]
