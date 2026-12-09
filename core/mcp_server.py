"""Zero-dependency stdio MCP server (JSON-RPC 2.0) for CET-4/6 English Coach.

Supports both newline-delimited JSON-RPC (standard MCP stdio transport) and
`Content-Length` framed JSON-RPC (LSP-style framing) over binary streams so it
runs reliably on Windows and POSIX without any third-party packages.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Optional, Union

if __package__ in (None, ""):
    _REPO_ROOT = str(Path(__file__).resolve().parent.parent)
    if _REPO_ROOT not in sys.path:
        sys.path.insert(0, _REPO_ROOT)

from core.coach_engine import (
    build_session_warmup,
    build_turn_pack,
    get_study_stats,
    search_exam,
)

SERVER_NAME = "cet-english-coach"
SERVER_VERSION = "0.1.0"
DEFAULT_PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_PROTOCOL_VERSIONS = frozenset(
    {
        "2024-11-05",
        "2025-03-26",
        "2025-06-18",
        "2025-11-25",
    }
)

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "cet_session_pack",
        "description": "Build a CET-4/6 SessionStart vocabulary warmup pool and seed recent conversation words.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "topic": {
                    "type": "string",
                    "description": "Optional conversation topic to bias vocabulary selection.",
                },
                "conversation_id": {
                    "type": "string",
                    "description": "Conversation identifier used for anti-repetition state.",
                },
                "count": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "Optional number of warmup vocabulary words to select.",
                },
            },
            "required": [],
        },
    },
    {
        "name": "cet_turn_pack",
        "description": "Generate a per-turn CET-4/6 vocabulary pack and optional exam reference for user input.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "user_text": {
                    "type": "string",
                    "description": "The user's latest prompt text.",
                },
                "conversation_id": {
                    "type": "string",
                    "description": "Conversation identifier for pause/resume and anti-repetition state.",
                },
            },
            "required": ["user_text"],
        },
    },
    {
        "name": "cet_search_exam",
        "description": "Search local CET-4/6 exam items by keyword or phrase using FTS5/LIKE.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Search keyword or phrase (English or Chinese).",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "Maximum number of matching exam items to return (default 3).",
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "cet_study_stats",
        "description": "Return CET-4/6 content database counts and spaced-repetition learning progress statistics.",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "required": [],
        },
    },
]


def _rpc_result(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "result": result,
    }


def _rpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {
            "code": code,
            "message": message,
        },
    }


def _tool_text_result(payload: Any, *, is_error: bool = False) -> dict[str, Any]:
    return {
        "content": [
            {
                "type": "text",
                "text": json.dumps(payload, ensure_ascii=False),
            }
        ],
        "isError": is_error,
    }


def _validate_optional_str(arguments: dict[str, Any], key: str, default: str) -> str:
    if key not in arguments or arguments[key] is None:
        return default
    val = arguments[key]
    if not isinstance(val, str):
        raise ValueError(f"Argument '{key}' must be a string")
    return val


def _validate_optional_positive_int(
    arguments: dict[str, Any],
    key: str,
    default: Optional[int],
) -> Optional[int]:
    if key not in arguments or arguments[key] is None:
        return default
    val = arguments[key]
    if isinstance(val, bool) or not isinstance(val, int) or val < 1:
        raise ValueError(f"Argument '{key}' must be a positive integer")
    return val


def _execute_tool(
    tool_name: str,
    arguments: dict[str, Any],
    data_home: Optional[Union[str, Path]] = None,
) -> dict[str, Any]:
    try:
        if tool_name == "cet_session_pack":
            topic = _validate_optional_str(arguments, "topic", "")
            conversation_id = _validate_optional_str(arguments, "conversation_id", "default")
            count = _validate_optional_positive_int(arguments, "count", None)
            result = build_session_warmup(
                conversation_id=conversation_id,
                data_home=data_home,
                topic=topic,
                count=count,
            )
            return _tool_text_result(result, is_error=False)

        if tool_name == "cet_turn_pack":
            if "user_text" not in arguments or not isinstance(arguments["user_text"], str):
                raise ValueError("Argument 'user_text' is required and must be a string")
            user_text = arguments["user_text"]
            conversation_id = _validate_optional_str(arguments, "conversation_id", "default")
            result = build_turn_pack(
                user_text=user_text,
                conversation_id=conversation_id,
                data_home=data_home,
            )
            return _tool_text_result(result, is_error=False)

        if tool_name == "cet_search_exam":
            if "query" not in arguments or not isinstance(arguments["query"], str):
                raise ValueError("Argument 'query' is required and must be a string")
            query = arguments["query"]
            limit = _validate_optional_positive_int(arguments, "limit", 3)
            assert limit is not None
            items = search_exam(query=query, limit=limit, data_home=data_home)
            return _tool_text_result(
                {"query": query, "count": len(items), "items": items},
                is_error=False,
            )

        if tool_name == "cet_study_stats":
            stats = get_study_stats(data_home=data_home)
            return _tool_text_result(stats, is_error=False)

        return _tool_text_result({"error": f"Unknown tool: {tool_name}"}, is_error=True)
    except Exception as exc:
        return _tool_text_result({"error": str(exc)}, is_error=True)


def handle_rpc_message(
    msg: dict[str, Any],
    data_home: Optional[Union[str, Path]] = None,
) -> Optional[dict[str, Any]]:
    """Handle a single parsed JSON-RPC 2.0 MCP message.

    Returns a response dict, or `None` for notifications (no response required).
    """
    if not isinstance(msg, dict):
        return _rpc_error(None, -32600, "Invalid Request")

    has_id = "id" in msg
    req_id = msg.get("id")
    method = msg.get("method")

    # Notifications have no `id` and expect no reply.
    if method == "notifications/initialized" or (not has_id and isinstance(method, str)):
        return None

    if not isinstance(method, str) or not method.strip():
        return _rpc_error(req_id, -32600, "Invalid Request: missing method")

    params = msg.get("params")

    if method == "initialize":
        proto_version = DEFAULT_PROTOCOL_VERSION
        if isinstance(params, dict):
            requested = params.get("protocolVersion")
            if isinstance(requested, str) and requested in SUPPORTED_PROTOCOL_VERSIONS:
                proto_version = requested
        return _rpc_result(
            req_id,
            {
                "protocolVersion": proto_version,
                "capabilities": {"tools": {}},
                "serverInfo": {
                    "name": SERVER_NAME,
                    "version": SERVER_VERSION,
                },
            },
        )

    if method == "ping":
        return _rpc_result(req_id, {})

    if method == "tools/list":
        return _rpc_result(req_id, {"tools": TOOL_DEFINITIONS})

    if method == "tools/call":
        if not isinstance(params, dict):
            return _rpc_error(req_id, -32602, "Invalid params: object expected")
        tool_name = params.get("name")
        if not isinstance(tool_name, str) or not tool_name.strip():
            return _rpc_error(req_id, -32602, "Invalid params: tool 'name' must be a non-empty string")
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            return _rpc_error(req_id, -32602, "Invalid params: 'arguments' must be an object")
        tool_result = _execute_tool(tool_name.strip(), arguments, data_home=data_home)
        return _rpc_result(req_id, tool_result)

    return _rpc_error(req_id, -32601, f"Method not found: {method}")


def _read_exact(stream: Any, length: int) -> Optional[bytes]:
    if length == 0:
        return b""
    chunks: list[bytes] = []
    remaining = length
    while remaining > 0:
        chunk = stream.read(remaining)
        if not chunk:
            return None
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


_CONTENT_LENGTH_HEADER_PREFIXES = (b"content-length:", b"content-type:")


def _read_rpc_frame(in_stream: Any) -> tuple[Optional[bytes], str]:
    """Read one JSON-RPC message frame in either newline-delimited or Content-Length format."""
    while True:
        first_line = in_stream.readline()
        if not first_line:
            return None, "jsonl"
        if first_line.startswith(b"\xef\xbb\xbf"):
            first_line = first_line[3:]
        stripped = first_line.strip()
        if not stripped:
            continue

        # Content-Length framed JSON-RPC (LSP-style headers)
        if stripped.lower().startswith(_CONTENT_LENGTH_HEADER_PREFIXES):
            headers: dict[str, str] = {}
            line = first_line
            while True:
                if not line:
                    return None, "content-length"
                if line in (b"\r\n", b"\n"):
                    break
                if b":" in line:
                    key_b, val_b = line.split(b":", 1)
                    key = key_b.decode("ascii", errors="replace").strip().lower()
                    val = val_b.decode("ascii", errors="replace").strip()
                    headers[key] = val
                line = in_stream.readline()

            length_str = headers.get("content-length")
            if length_str is None:
                return b"", "content-length"
            try:
                content_length = int(length_str)
            except ValueError:
                return b"", "content-length"
            if content_length < 0:
                return b"", "content-length"

            body = _read_exact(in_stream, content_length)
            if body is None:
                return None, "content-length"
            return body, "content-length"

        # Newline-delimited JSON-RPC (standard MCP stdio transport)
        return stripped, "jsonl"


def _write_rpc_frame(out_stream: Any, payload: dict[str, Any], framing: str) -> None:
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if framing == "content-length":
        header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
        out_stream.write(header + body)
    else:
        out_stream.write(body + b"\n")
    out_stream.flush()


def serve_stdio(
    data_home: Optional[Union[str, Path]] = None,
    stdin_stream: Any = None,
    stdout_stream: Any = None,
) -> int:
    """Serve MCP JSON-RPC 2.0 over binary stdio streams until EOF."""
    in_stream = stdin_stream if stdin_stream is not None else sys.stdin.buffer
    out_stream = stdout_stream if stdout_stream is not None else sys.stdout.buffer

    try:
        while True:
            raw_body, framing = _read_rpc_frame(in_stream)
            if raw_body is None:
                return 0

            try:
                msg = json.loads(raw_body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                _write_rpc_frame(out_stream, _rpc_error(None, -32700, "Parse error"), framing)
                continue

            response = handle_rpc_message(msg, data_home=data_home)
            if response is not None:
                _write_rpc_frame(out_stream, response, framing)
    except (BrokenPipeError, KeyboardInterrupt):
        return 0


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="mcp_server",
        description="Zero-dependency stdio MCP server for CET-4/6 English Coach.",
    )
    parser.add_argument(
        "--data-home",
        default=None,
        help="Override persistent data directory (defaults to CET_COACH_HOME or ~/.cet-english-coach).",
    )
    args = parser.parse_args(argv)
    return serve_stdio(data_home=args.data_home)


if __name__ == "__main__":
    sys.exit(main())
