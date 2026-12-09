"""Unit and end-to-end stdio tests for Task 4: Zero-Dependency MCP Server."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from core.build_db import build_database
from core.mcp_server import handle_rpc_message, serve_stdio
from core.paths import get_repo_root


def _encode_content_length(payload: dict) -> bytes:
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
    return header + body


def _decode_content_length_stream(raw: bytes) -> list[dict]:
    messages: list[dict] = []
    pos = 0
    total = len(raw)
    while pos < total:
        while pos < total and raw[pos : pos + 1] in (b"\r", b"\n"):
            pos += 1
        if pos >= total:
            break
        sep_idx = raw.find(b"\r\n\r\n", pos)
        sep_len = 4
        if sep_idx == -1:
            sep_idx = raw.find(b"\n\n", pos)
            sep_len = 2
        if sep_idx == -1:
            raise AssertionError(f"Missing header separator in MCP output: {raw[pos:]!r}")
        header_block = raw[pos:sep_idx].decode("ascii")
        content_length = None
        for line in header_block.splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                if k.strip().lower() == "content-length":
                    content_length = int(v.strip())
        if content_length is None:
            raise AssertionError(f"Missing Content-Length header: {header_block!r}")
        body_start = sep_idx + sep_len
        body_end = body_start + content_length
        body = raw[body_start:body_end]
        if len(body) != content_length:
            raise AssertionError(f"Truncated MCP frame: expected {content_length}, got {len(body)}")
        messages.append(json.loads(body.decode("utf-8")))
        pos = body_end
    return messages


class TestMcpServerRpc(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name) / "coach_home"
        sample_exam_csv = get_repo_root() / "data" / "custom" / "sample_exam_items.csv"
        build_database(data_home=self.home, extra_sources=[sample_exam_csv])

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_rpc_lifecycle_ping_and_unknown_method(self) -> None:
        init_resp = handle_rpc_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "test-client", "version": "1.0.0"},
                },
            },
            data_home=self.home,
        )
        self.assertIsNotNone(init_resp)
        assert init_resp is not None
        self.assertEqual(init_resp["jsonrpc"], "2.0")
        self.assertEqual(init_resp["id"], 1)
        result = init_resp["result"]
        self.assertEqual(result["protocolVersion"], "2024-11-05")
        self.assertEqual(result["capabilities"], {"tools": {}})
        self.assertEqual(result["serverInfo"], {"name": "cet-english-coach", "version": "0.1.0"})

        # Notification without id returns None
        self.assertIsNone(
            handle_rpc_message(
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                data_home=self.home,
            )
        )
        self.assertIsNone(
            handle_rpc_message(
                {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 9}},
                data_home=self.home,
            )
        )

        # Ping returns empty result dict (including falsy integer id=0)
        ping_resp = handle_rpc_message(
            {"jsonrpc": "2.0", "id": "ping-1", "method": "ping"},
            data_home=self.home,
        )
        self.assertEqual(ping_resp, {"jsonrpc": "2.0", "id": "ping-1", "result": {}})

        ping_zero = handle_rpc_message(
            {"jsonrpc": "2.0", "id": 0, "method": "ping"},
            data_home=self.home,
        )
        self.assertEqual(ping_zero, {"jsonrpc": "2.0", "id": 0, "result": {}})

        # Invalid tools/call params return JSON-RPC -32602
        bad_params = handle_rpc_message(
            {"jsonrpc": "2.0", "id": 98, "method": "tools/call", "params": {"name": "cet_study_stats", "arguments": "bad"}},
            data_home=self.home,
        )
        assert bad_params is not None
        self.assertEqual(bad_params["error"]["code"], -32602)

        # Unknown method with id returns -32601
        unknown_resp = handle_rpc_message(
            {"jsonrpc": "2.0", "id": 99, "method": "nonexistent/method"},
            data_home=self.home,
        )
        self.assertIsNotNone(unknown_resp)
        assert unknown_resp is not None
        self.assertEqual(unknown_resp["id"], 99)
        self.assertEqual(unknown_resp["error"]["code"], -32601)

    def test_rpc_tools_list_exact_four_tools(self) -> None:
        resp = handle_rpc_message(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            data_home=self.home,
        )
        self.assertIsNotNone(resp)
        assert resp is not None
        tools = resp["result"]["tools"]
        names = [t["name"] for t in tools]
        self.assertEqual(
            names,
            ["cet_session_pack", "cet_turn_pack", "cet_search_exam", "cet_study_stats"],
        )

        by_name = {t["name"]: t for t in tools}
        for name, tool in by_name.items():
            self.assertTrue(tool.get("description"), f"Tool {name} missing description")
            schema = tool["inputSchema"]
            self.assertEqual(schema["type"], "object")
            self.assertIsInstance(schema["properties"], dict)

        self.assertIn("topic", by_name["cet_session_pack"]["inputSchema"]["properties"])
        self.assertIn("conversation_id", by_name["cet_session_pack"]["inputSchema"]["properties"])
        self.assertIn("count", by_name["cet_session_pack"]["inputSchema"]["properties"])

        self.assertEqual(by_name["cet_turn_pack"]["inputSchema"]["required"], ["user_text"])
        self.assertIn("conversation_id", by_name["cet_turn_pack"]["inputSchema"]["properties"])

        self.assertEqual(by_name["cet_search_exam"]["inputSchema"]["required"], ["query"])
        self.assertIn("limit", by_name["cet_search_exam"]["inputSchema"]["properties"])

        self.assertEqual(by_name["cet_study_stats"]["inputSchema"].get("required", []), [])

    def test_rpc_tools_call_all_tools_and_error_cases(self) -> None:
        # 1. cet_session_pack
        r_sess = handle_rpc_message(
            {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {
                    "name": "cet_session_pack",
                    "arguments": {"topic": "software architecture", "conversation_id": "mcp-conv-1", "count": 6},
                },
            },
            data_home=self.home,
        )
        assert r_sess is not None
        self.assertFalse(r_sess["result"]["isError"])
        sess_data = json.loads(r_sess["result"]["content"][0]["text"])
        self.assertTrue(sess_data["text"].startswith("[CET-Pool"))
        self.assertGreaterEqual(len(sess_data["words"]), 1)

        # 2. cet_turn_pack
        r_turn = handle_rpc_message(
            {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {
                    "name": "cet_turn_pack",
                    "arguments": {
                        "user_text": "Please help consolidate these databases into a reliable system.",
                        "conversation_id": "mcp-conv-1",
                    },
                },
            },
            data_home=self.home,
        )
        assert r_turn is not None
        self.assertFalse(r_turn["result"]["isError"])
        turn_data = json.loads(r_turn["result"]["content"][0]["text"])
        self.assertFalse(turn_data["skipped"])
        self.assertTrue(turn_data["text"].startswith("[CET"))

        # 3. cet_search_exam
        r_search = handle_rpc_message(
            {
                "jsonrpc": "2.0",
                "id": 12,
                "method": "tools/call",
                "params": {
                    "name": "cet_search_exam",
                    "arguments": {"query": "consolidate", "limit": 2},
                },
            },
            data_home=self.home,
        )
        assert r_search is not None
        self.assertFalse(r_search["result"]["isError"])
        search_data = json.loads(r_search["result"]["content"][0]["text"])
        items = search_data["items"] if isinstance(search_data, dict) else search_data
        self.assertGreaterEqual(len(items), 1)
        self.assertTrue(any("consolidate" in item["prompt"].lower() or "consolidate" in item["analysis"].lower() for item in items))

        # 4. cet_study_stats
        r_stats = handle_rpc_message(
            {
                "jsonrpc": "2.0",
                "id": 13,
                "method": "tools/call",
                "params": {"name": "cet_study_stats", "arguments": {}},
            },
            data_home=self.home,
        )
        assert r_stats is not None
        self.assertFalse(r_stats["result"]["isError"])
        stats_data = json.loads(r_stats["result"]["content"][0]["text"])
        self.assertGreater(stats_data["total_words"], 0)
        self.assertGreaterEqual(stats_data["exam_items"], 3)
        self.assertGreaterEqual(stats_data["seen_words"], 1)

        # 5. Unknown tool returns isError=True
        r_unknown_tool = handle_rpc_message(
            {
                "jsonrpc": "2.0",
                "id": 14,
                "method": "tools/call",
                "params": {"name": "cet_does_not_exist", "arguments": {}},
            },
            data_home=self.home,
        )
        assert r_unknown_tool is not None
        self.assertTrue(r_unknown_tool["result"]["isError"])

        # 6. Missing required argument / invalid boolean int returns isError=True
        r_bad_args = handle_rpc_message(
            {
                "jsonrpc": "2.0",
                "id": 15,
                "method": "tools/call",
                "params": {"name": "cet_turn_pack", "arguments": {}},
            },
            data_home=self.home,
        )
        assert r_bad_args is not None
        self.assertTrue(r_bad_args["result"]["isError"])

        r_bad_int = handle_rpc_message(
            {
                "jsonrpc": "2.0",
                "id": 16,
                "method": "tools/call",
                "params": {"name": "cet_search_exam", "arguments": {"query": "consolidate", "limit": True}},
            },
            data_home=self.home,
        )
        assert r_bad_int is not None
        self.assertTrue(r_bad_int["result"]["isError"])

    def test_serve_stdio_in_memory_error_recovery_and_utf8_byte_length(self) -> None:
        # 1. JSONL parse error recovery: bad line emits -32700 and server continues to handle ping
        in_jsonl = io.BytesIO(b"{malformed json\n" + b'{"jsonrpc":"2.0","id":7,"method":"ping"}\n')
        out_jsonl = io.BytesIO()
        rc = serve_stdio(data_home=self.home, stdin_stream=in_jsonl, stdout_stream=out_jsonl)
        self.assertEqual(rc, 0)
        lines = [json.loads(line) for line in out_jsonl.getvalue().decode("utf-8").splitlines() if line.strip()]
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0]["error"]["code"], -32700)
        self.assertEqual(lines[1], {"jsonrpc": "2.0", "id": 7, "result": {}})

        # 2. Content-Length with Content-Type header and Chinese UTF-8 multibyte payload
        req = {
            "jsonrpc": "2.0",
            "id": "zh-1",
            "method": "tools/call",
            "params": {"name": "cet_search_exam", "arguments": {"query": "人工智能 整合", "limit": 2}},
        }
        body = json.dumps(req, ensure_ascii=False).encode("utf-8")
        frame = (
            b"Content-Type: application/vscode-jsonrpc; charset=utf-8\r\n"
            + f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
            + body
        )
        out_cl = io.BytesIO()
        rc2 = serve_stdio(data_home=self.home, stdin_stream=io.BytesIO(frame), stdout_stream=out_cl)
        self.assertEqual(rc2, 0)
        decoded = _decode_content_length_stream(out_cl.getvalue())
        self.assertEqual(len(decoded), 1)
        self.assertEqual(decoded[0]["id"], "zh-1")
        self.assertFalse(decoded[0]["result"]["isError"])

    def test_serve_stdio_bom_content_length_and_malformed_colon_jsonl_recovery(self) -> None:
        # 1. UTF-8 BOM immediately before a Content-Length framed request must parse cleanly
        bom_req = {"jsonrpc": "2.0", "id": "bom-cl-1", "method": "ping"}
        bom_stream = io.BytesIO(b"\xef\xbb\xbf" + _encode_content_length(bom_req))
        bom_out = io.BytesIO()
        rc_bom = serve_stdio(data_home=self.home, stdin_stream=bom_stream, stdout_stream=bom_out)
        self.assertEqual(rc_bom, 0)
        self.assertTrue(bom_out.getvalue().startswith(b"Content-Length: "))
        bom_decoded = _decode_content_length_stream(bom_out.getvalue())
        self.assertEqual(bom_decoded, [{"jsonrpc": "2.0", "id": "bom-cl-1", "result": {}}])

        # 2. Malformed colon-containing JSONL lines must emit -32700 and NOT swallow the next request
        in_stream = io.BytesIO(
            b'"method": "ping"\n'
            b"bad: line\n"
            b'{"jsonrpc":"2.0","id":42,"method":"ping"}\n'
        )
        out_stream = io.BytesIO()
        rc_rec = serve_stdio(data_home=self.home, stdin_stream=in_stream, stdout_stream=out_stream)
        self.assertEqual(rc_rec, 0)
        responses = [
            json.loads(line)
            for line in out_stream.getvalue().decode("utf-8").splitlines()
            if line.strip()
        ]
        self.assertEqual(len(responses), 3)
        self.assertEqual(responses[0]["error"]["code"], -32700)
        self.assertEqual(responses[1]["error"]["code"], -32700)
        self.assertEqual(responses[2], {"jsonrpc": "2.0", "id": 42, "result": {}})

    def test_stdio_subprocess_newline_delimited_round_trip(self) -> None:
        script_path = get_repo_root() / "core" / "mcp_server.py"
        requests = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2024-11-05", "capabilities": {}},
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "cet_turn_pack",
                    "arguments": {
                        "user_text": "We should verify performance metrics before release.",
                        "conversation_id": "stdio-jsonl-1",
                    },
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "cet_study_stats", "arguments": {}},
            },
        ]
        stdin_bytes = b"".join(
            (json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8") for req in requests
        )
        proc = subprocess.run(
            [sys.executable, "-W", "error", str(script_path), "--data-home", str(self.home)],
            input=stdin_bytes,
            capture_output=True,
            env=os.environ.copy(),
            timeout=15,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr.decode("utf-8", errors="replace"))
        lines = [ln for ln in proc.stdout.decode("utf-8").splitlines() if ln.strip()]
        self.assertEqual(len(lines), 5)  # notification produced no response
        responses = [json.loads(ln) for ln in lines]
        self.assertEqual([r["id"] for r in responses], [1, 2, 3, 4, 5])
        self.assertEqual(responses[0]["result"]["serverInfo"]["name"], "cet-english-coach")
        self.assertEqual(responses[1]["result"], {})
        self.assertEqual(len(responses[2]["result"]["tools"]), 4)
        self.assertFalse(responses[3]["result"]["isError"])
        turn_payload = json.loads(responses[3]["result"]["content"][0]["text"])
        self.assertTrue(turn_payload["text"].startswith("[CET"))
        stats_payload = json.loads(responses[4]["result"]["content"][0]["text"])
        self.assertGreater(stats_payload["total_words"], 0)

    def test_stdio_subprocess_content_length_round_trip(self) -> None:
        script_path = get_repo_root() / "core" / "mcp_server.py"
        requests = [
            {
                "jsonrpc": "2.0",
                "id": "cl-1",
                "method": "initialize",
                "params": {"protocolVersion": "2024-11-05"},
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": "cl-2", "method": "tools/list"},
            {
                "jsonrpc": "2.0",
                "id": "cl-3",
                "method": "tools/call",
                "params": {
                    "name": "cet_search_exam",
                    "arguments": {"query": "pragmatic", "limit": 2},
                },
            },
        ]
        stdin_bytes = b"".join(_encode_content_length(req) for req in requests)
        proc = subprocess.run(
            [sys.executable, "-W", "error", str(script_path), "--data-home", str(self.home)],
            input=stdin_bytes,
            capture_output=True,
            env=os.environ.copy(),
            timeout=15,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr.decode("utf-8", errors="replace"))
        self.assertTrue(proc.stdout.startswith(b"Content-Length: "))
        responses = _decode_content_length_stream(proc.stdout)
        self.assertEqual([r["id"] for r in responses], ["cl-1", "cl-2", "cl-3"])
        self.assertEqual(responses[0]["result"]["serverInfo"]["version"], "0.1.0")
        self.assertEqual(len(responses[1]["result"]["tools"]), 4)
        self.assertFalse(responses[2]["result"]["isError"])
        search_payload = json.loads(responses[2]["result"]["content"][0]["text"])
        items = search_payload["items"] if isinstance(search_payload, dict) else search_payload
        self.assertGreaterEqual(len(items), 1)
        self.assertTrue(any("pragmatic" in item["prompt"].lower() for item in items))


if __name__ == "__main__":
    unittest.main()
