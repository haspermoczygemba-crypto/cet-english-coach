"""Unit and integration tests for Task 4: Antigravity and Claude hook adapters."""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from core.build_db import build_database
from core.hook_adapter import (
    handle_antigravity_pre_invocation,
    handle_antigravity_session_start,
    handle_claude_user_prompt,
    main as hook_main,
)
from core.paths import get_content_db_path, get_repo_root

WORD_TOKEN_RE = re.compile(r"([a-z][a-z-]+)\s*\(")


def _extract_injected_words(text: str) -> set[str]:
    """Extract lowercase headwords from `[CET ...]` or `[CET-Pool ...]` lines."""
    first_line = text.splitlines()[0] if text else ""
    if "]" in first_line:
        first_line = first_line.split("]", 1)[1]
    return {match.group(1).lower() for match in WORD_TOKEN_RE.finditer(first_line)}


def _run_hook_cli(
    args: list[str],
    stdin_text: str,
    env_override: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[bytes]:
    repo_root = get_repo_root()
    script_path = repo_root / "core" / "hook_adapter.py"
    env = os.environ.copy()
    if env_override:
        env.update(env_override)
    return subprocess.run(
        [sys.executable, "-W", "error", str(script_path), *args],
        input=stdin_text.encode("utf-8"),
        capture_output=True,
        env=env,
        timeout=15,
        check=False,
    )


class TestAntigravityHooks(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name) / "coach_home"
        build_database(data_home=self.home)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _assert_valid_protojson_inject(self, res: dict, expected_prefix: str = "[CET") -> str:
        self.assertEqual(list(res.keys()), ["injectSteps"])
        steps = res["injectSteps"]
        self.assertIsInstance(steps, list)
        self.assertEqual(len(steps), 1)
        self.assertEqual(list(steps[0].keys()), ["systemMessage"])
        sys_msg = steps[0]["systemMessage"]
        self.assertEqual(list(sys_msg.keys()), ["systemMessage"])
        text = sys_msg["systemMessage"]
        self.assertIsInstance(text, str)
        self.assertTrue(text.startswith(expected_prefix), f"Unexpected prefix in {text!r}")
        return text

    def test_pre_invocation_omitted_or_zero_fires_and_nonzero_skips(self) -> None:
        prompt = "Please help me evaluate the architecture and optimize database latency."

        # Omitted invocationNum (proto3 default 0 omitted on the wire)
        res_omitted = handle_antigravity_pre_invocation(
            {"conversationId": "conv-omit", "lastUserInput": prompt},
            data_home=self.home,
        )
        self._assert_valid_protojson_inject(res_omitted, "[CET")

        # Explicit None invocationNum
        res_none = handle_antigravity_pre_invocation(
            {"conversationId": "conv-none", "invocationNum": None, "lastUserInput": prompt},
            data_home=self.home,
        )
        self._assert_valid_protojson_inject(res_none, "[CET")

        # Explicit integer 0 invocationNum
        res_zero = handle_antigravity_pre_invocation(
            {"conversationId": "conv-zero", "invocationNum": 0, "lastUserInput": prompt},
            data_home=self.home,
        )
        self._assert_valid_protojson_inject(res_zero, "[CET")

        # Non-zero invocationNum and booleans MUST skip with strict empty dict
        for bad_num in (1, 2, -1, True, False, "0"):
            with self.subTest(invocationNum=bad_num):
                res_skip = handle_antigravity_pre_invocation(
                    {
                        "conversationId": f"conv-skip-{bad_num!r}",
                        "invocationNum": bad_num,
                        "lastUserInput": prompt,
                    },
                    data_home=self.home,
                )
                self.assertEqual(res_skip, {})

    def test_pre_invocation_transcript_fallback(self) -> None:
        tmp_dir = Path(self._tmp.name)

        # 1. Standard role/content format (list of text parts) with trailing assistant turn
        std_transcript = tmp_dir / "std_transcript.jsonl"
        std_lines = [
            json.dumps({"role": "user", "content": "纯中文历史消息"}, ensure_ascii=False),
            json.dumps(
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Please analyze how renewable energy scales sustainably."}
                    ],
                },
                ensure_ascii=False,
            ),
            json.dumps({"role": "assistant", "content": "Sure, let us examine renewable grids."}, ensure_ascii=False),
        ]
        std_transcript.write_text("\n".join(std_lines) + "\n", encoding="utf-8")

        res_std = handle_antigravity_pre_invocation(
            {"conversationId": "conv-tr-std", "transcriptPath": str(std_transcript)},
            data_home=self.home,
        )
        self._assert_valid_protojson_inject(res_std, "[CET")

        # 2. Antigravity userInput.items format when lastUserInput is empty string
        agy_transcript = tmp_dir / "agy_transcript.jsonl"
        agy_lines = [
            json.dumps({"type": "SYSTEM", "text": "system boot"}, ensure_ascii=False),
            json.dumps(
                {
                    "userInput": {
                        "items": [
                            {"text": "Let us investigate distributed consensus and fault tolerance."}
                        ]
                    }
                },
                ensure_ascii=False,
            ),
            json.dumps({"role": "assistant", "content": "Assistant response ignored"}, ensure_ascii=False),
        ]
        agy_transcript.write_text("\n".join(agy_lines) + "\n", encoding="utf-8")

        res_agy = handle_antigravity_pre_invocation(
            {
                "conversationId": "conv-tr-agy",
                "invocationNum": 0,
                "lastUserInput": "   ",
                "transcriptPath": str(agy_transcript),
            },
            data_home=self.home,
        )
        self._assert_valid_protojson_inject(res_agy, "[CET")

        # 3. Nested message.role == user format and large > 70 KB transcript tail cap
        big_transcript = tmp_dir / "big_transcript.jsonl"
        with big_transcript.open("w", encoding="utf-8") as fh:
            # Older pure-Chinese message at start of file (outside 64 KB tail)
            fh.write(json.dumps({"role": "user", "content": "帮我看一下这段中文"}, ensure_ascii=False) + "\n")
            # Write > 72 KB of assistant padding records
            padding_entry = json.dumps(
                {"role": "assistant", "content": "assistant log " + ("x" * 900)},
                ensure_ascii=False,
            )
            for _ in range(85):
                fh.write(padding_entry + "\n")
            # Insert a corrupted JSON line near the tail
            fh.write("{broken json line that must be skipped\n")
            # Latest user message inside the 64 KB tail
            fh.write(
                json.dumps(
                    {
                        "type": "user",
                        "message": {
                            "role": "user",
                            "content": "Can we consolidate our deployment pipeline and verify resilience?",
                        },
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
            fh.write(json.dumps({"role": "assistant", "content": "Working on it."}, ensure_ascii=False) + "\n")

        self.assertGreater(big_transcript.stat().st_size, 70 * 1024)
        res_big = handle_antigravity_pre_invocation(
            {"conversationId": "conv-tr-big", "transcriptPath": str(big_transcript)},
            data_home=self.home,
        )
        self._assert_valid_protojson_inject(res_big, "[CET")

        # 4. Typed USER_INPUT record format
        typed_transcript = tmp_dir / "typed_transcript.jsonl"
        typed_transcript.write_text(
            json.dumps(
                {
                    "type": "USER_INPUT",
                    "text": "Please compare different caching strategies for low-latency queries.",
                },
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
        res_typed = handle_antigravity_pre_invocation(
            {"conversationId": "conv-tr-typed", "transcriptPath": str(typed_transcript)},
            data_home=self.home,
        )
        self._assert_valid_protojson_inject(res_typed, "[CET")

        # 5. Unreadable / missing transcript returns {}
        res_missing = handle_antigravity_pre_invocation(
            {"conversationId": "conv-tr-missing", "transcriptPath": str(tmp_dir / "does_not_exist.jsonl")},
            data_home=self.home,
        )
        self.assertEqual(res_missing, {})

    def test_session_start_seeds_recent_words(self) -> None:
        conv_id = "conv-seed-001"
        session_res = handle_antigravity_session_start(
            {"conversationId": conv_id},
            data_home=self.home,
        )
        session_text = self._assert_valid_protojson_inject(session_res, "[CET-Pool")
        session_words = _extract_injected_words(session_text)
        self.assertGreaterEqual(len(session_words), 4)

        turn1_res = handle_antigravity_pre_invocation(
            {
                "conversationId": conv_id,
                "lastUserInput": "Please explain how software reliability affects long-term maintenance.",
            },
            data_home=self.home,
        )
        turn1_text = self._assert_valid_protojson_inject(turn1_res, "[CET ")
        turn1_words = _extract_injected_words(turn1_text)
        self.assertGreaterEqual(len(turn1_words), 2)
        self.assertEqual(
            session_words & turn1_words,
            set(),
            f"Turn-1 repeated SessionStart words: {session_words & turn1_words}",
        )

    def test_pre_invocation_skips_quiet_and_paused_with_empty_json(self) -> None:
        # Pure Chinese skips with {}
        res_zh = handle_antigravity_pre_invocation(
            {"conversationId": "conv-zh", "lastUserInput": "帮我看一下这个接口的报错原因"},
            data_home=self.home,
        )
        self.assertEqual(res_zh, {})

        # Pause command skips with {} and persists paused state
        res_pause = handle_antigravity_pre_invocation(
            {"conversationId": "conv-pause", "lastUserInput": "暂停四六级"},
            data_home=self.home,
        )
        self.assertEqual(res_pause, {})

        res_while_paused = handle_antigravity_pre_invocation(
            {
                "conversationId": "conv-pause",
                "lastUserInput": "Please review my English essay structure and argument.",
            },
            data_home=self.home,
        )
        self.assertEqual(res_while_paused, {})

        # Resume command re-enables injection
        res_resume = handle_antigravity_pre_invocation(
            {"conversationId": "conv-pause", "lastUserInput": "恢复四六级"},
            data_home=self.home,
        )
        self._assert_valid_protojson_inject(res_resume, "[CET")

    def test_malformed_stdin_fails_open(self) -> None:
        # Broken JSON stdin across all subcommands -> exit 0 and stdout "{}"
        for subcmd in ("antigravity-pre-invocation", "antigravity-session-start", "claude-prompt"):
            with self.subTest(subcmd=subcmd):
                proc = _run_hook_cli(
                    [subcmd, "--data-home", str(self.home)],
                    stdin_text="{broken json payload",
                )
                self.assertEqual(proc.returncode, 0, msg=proc.stderr.decode("utf-8", errors="replace"))
                self.assertEqual(json.loads(proc.stdout.decode("utf-8")), {})

        # Invalid subcommand / unknown flag -> exit 0 and stdout "{}"
        proc_bad_cmd = _run_hook_cli(["unknown-hook-event", "--bogus"], stdin_text="{}")
        self.assertEqual(proc_bad_cmd.returncode, 0)
        self.assertEqual(json.loads(proc_bad_cmd.stdout.decode("utf-8")), {})

        # Corrupt SQLite content DB -> fail-open to exit 0 and stdout "{}"
        corrupt_home = Path(self._tmp.name) / "corrupt_home"
        corrupt_home.mkdir()
        get_content_db_path(corrupt_home).write_bytes(b"not a valid sqlite database file")
        proc_corrupt = _run_hook_cli(
            ["--data-home", str(corrupt_home), "antigravity-pre-invocation"],
            stdin_text=json.dumps(
                {
                    "conversationId": "conv-corrupt",
                    "lastUserInput": "Please verify database recovery behavior cleanly.",
                }
            ),
        )
        self.assertEqual(proc_corrupt.returncode, 0)
        self.assertEqual(json.loads(proc_corrupt.stdout.decode("utf-8")), {})

        # Valid CLI invocation with --data-home BEFORE subcommand + UTF-8 BOM stdin succeeds
        proc_ok = _run_hook_cli(
            [f"--data-home={self.home}", "antigravity-pre-invocation"],
            stdin_text="\ufeff"
            + json.dumps(
                {
                    "conversationId": "conv-cli-ok",
                    "lastUserInput": "Please help refactor this module for readability.",
                }
            ),
        )
        self.assertEqual(proc_ok.returncode, 0, msg=proc_ok.stderr.decode("utf-8", errors="replace"))
        payload = json.loads(proc_ok.stdout.decode("utf-8"))
        self._assert_valid_protojson_inject(payload, "[CET")

        # Valid SessionStart CLI invocation succeeds
        proc_sess = _run_hook_cli(
            ["antigravity-session-start", "--data-home", str(self.home)],
            stdin_text=json.dumps({"conversationId": "conv-cli-sess"}),
        )
        self.assertEqual(proc_sess.returncode, 0, msg=proc_sess.stderr.decode("utf-8", errors="replace"))
        sess_payload = json.loads(proc_sess.stdout.decode("utf-8"))
        self._assert_valid_protojson_inject(sess_payload, "[CET-Pool")

    def test_claude_user_prompt_hook(self) -> None:
        # Direct call with prompt & session_id
        res = handle_claude_user_prompt(
            {
                "session_id": "claude-sess-1",
                "prompt": "Let us discuss how automated testing improves software reliability.",
            },
            data_home=self.home,
        )
        self.assertEqual(list(res.keys()), ["hookSpecificOutput"])
        output = res["hookSpecificOutput"]
        self.assertEqual(output["hookEventName"], "UserPromptSubmit")
        self.assertIsInstance(output["additionalContext"], str)
        self.assertTrue(output["additionalContext"].startswith("[CET"))

        # Fallback fields userPrompt / conversationId
        res_fb = handle_claude_user_prompt(
            {
                "conversationId": "claude-sess-2",
                "userPrompt": "Please summarize the key economic trade-offs in this report.",
            },
            data_home=self.home,
        )
        self.assertEqual(res_fb["hookSpecificOutput"]["hookEventName"], "UserPromptSubmit")
        self.assertTrue(res_fb["hookSpecificOutput"]["additionalContext"])

        # Skipped pure Chinese returns {}
        res_skip = handle_claude_user_prompt(
            {"session_id": "claude-sess-zh", "prompt": "帮我解释一下这个中文句子"},
            data_home=self.home,
        )
        self.assertEqual(res_skip, {})

        # End-to-end subprocess CLI test
        proc = _run_hook_cli(
            ["claude-prompt", "--data-home", str(self.home)],
            stdin_text=json.dumps(
                {
                    "session_id": "claude-cli-1",
                    "prompt": "Can you help polish this English abstract for clarity and coherence?",
                },
                ensure_ascii=False,
            ),
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr.decode("utf-8", errors="replace"))
        cli_out = json.loads(proc.stdout.decode("utf-8"))
        self.assertEqual(cli_out["hookSpecificOutput"]["hookEventName"], "UserPromptSubmit")
        self.assertTrue(cli_out["hookSpecificOutput"]["additionalContext"].startswith("[CET"))

        # Also check callable hook_main returns 0 and emits "{}" on bad args
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = hook_main(["--invalid-flag"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(buf.getvalue()), {})


if __name__ == "__main__":
    unittest.main()
