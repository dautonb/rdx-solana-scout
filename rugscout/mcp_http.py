"""A stateless MCP server over Streamable HTTP: one POST, one JSON answer, no session.

Built for serverless hosting: every request stands alone, so it works on Vercel where two calls may land on
different instances. Supports initialize, ping, tools/list and tools/call (single messages and batches).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, List, Optional

PROTOCOL_VERSIONS = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"]


@dataclass
class Tool:
    name: str
    description: str
    input_schema: Dict[str, Any]
    handler: Callable[[Dict[str, Any]], Awaitable[Dict[str, Any]]]


def _error(msg_id: Any, code: int, message: str) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def _result(msg_id: Any, result: Dict[str, Any]) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


async def handle_message(message: Any, tools: List[Tool], server_info: Dict[str, str], instructions: str) -> Optional[Dict[str, Any]]:
    """One JSON-RPC message in, its response out (None for notifications)."""
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
        return _error(message.get("id") if isinstance(message, dict) else None, -32600, "invalid JSON-RPC request")
    method, msg_id = message["method"], message.get("id")
    if "id" not in message:
        return None  # notification, e.g. notifications/initialized
    params = message.get("params") if isinstance(message.get("params"), dict) else {}

    if method == "initialize":
        asked = params.get("protocolVersion")
        return _result(msg_id, {
            "protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": server_info,
            "instructions": instructions,
        })
    if method == "ping":
        return _result(msg_id, {})
    if method == "tools/list":
        return _result(msg_id, {"tools": [{"name": t.name, "description": t.description, "inputSchema": t.input_schema} for t in tools]})
    if method == "tools/call":
        tool = next((t for t in tools if t.name == params.get("name")), None)
        if tool is None:
            return _error(msg_id, -32602, f"unknown tool: {params.get('name')}")
        arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        try:
            output = await tool.handler(arguments)
            is_error = bool(output.get("error")) and "payment_required" not in output
        except Exception:
            output, is_error = {"error": "the tool failed on the server; try again shortly"}, True
        return _result(msg_id, {
            "content": [{"type": "text", "text": json.dumps(output, ensure_ascii=False)}],
            "structuredContent": output,
            "isError": is_error,
        })
    return _error(msg_id, -32601, f"method not found: {method}")


async def handle_body(body: Any, tools: List[Tool], server_info: Dict[str, str], instructions: str) -> Optional[Any]:
    if isinstance(body, list):
        if not body:
            return _error(None, -32600, "empty batch")
        answers = [a for a in [await handle_message(m, tools, server_info, instructions) for m in body] if a is not None]
        return answers or None
    return await handle_message(body, tools, server_info, instructions)
