"""The tool server: a core transport that serves granted contract operations to an agent runner over MCP.

It knows only operation names, their JSON input schemas, their handlers and the grants. The composition root builds
the operation table from the registry; this package never looks up plugins itself.
"""

from .operations import CATALOGUE, OperationSpec, build_table
from .server import Operation, ToolServer, serve

__all__ = ["CATALOGUE", "Operation", "OperationSpec", "ToolServer", "build_table", "serve"]
