"""Tests for cross-platform installer (`install.py`) and bundle execution (Task 6)."""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import install
from core.coach_engine import init_progress_db
from core.paths import get_repo_root, load_config

PLACEHOLDER_RE = re.compile(r"\{\{[A-Z0-9_]+\}\}")


class _MockHTTPResponse:
    """Minimal context-managed response stub for offline `fetch_open_wordlists` tests."""

    def __init__(self, payload: bytes) -> None:
        self._buf = io.BytesIO(payload)

    def read(self) -> bytes:
        return self._buf.read()

    def close(self) -> None:
        self._buf.close()

    def __enter__(self) -> "_MockHTTPResponse":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


class TestInstallTargets(unittest.TestCase):
    def test_install_antigravity_hydrates_hooks_and_preserves_progress(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            dest = tmp / "plugins" / "cet-english-coach"
            data_home = tmp / "cet_home"

            summary = install.install_target(
                target="antigravity",
                data_home=data_home,
                dest=dest,
            )

            self.assertEqual(summary["target"], "antigravity")
            self.assertFalse(summary["dry_run"])
            self.assertEqual(Path(summary["dest"]), dest.resolve())
            self.assertEqual(Path(summary["data_home"]), data_home.resolve())
            self.assertGreaterEqual(summary["db_summary"]["words"], 100)
            self.assertTrue(summary["next_steps"])

            # Verify expected Antigravity plugin & self-contained runtime files.
            expected_files = (
                dest / "plugin.json",
                dest / "hooks.json",
                dest / "rules" / "AGENTS.md",
                dest / "skills" / "cet-coach" / "SKILL.md",
                dest / "scripts" / "hook_adapter.py",
                dest / "config.default.json",
                dest / "core" / "__init__.py",
                dest / "core" / "paths.py",
                dest / "core" / "build_db.py",
                dest / "core" / "coach_engine.py",
                dest / "core" / "hook_adapter.py",
                dest / "core" / "mcp_server.py",
                dest / "core" / "rules_template.md",
                dest / "data" / "builtin" / "sample_cet.json",
                dest / "data" / "builtin" / "cefr_stopwords.json",
                dest / "data" / "builtin" / "topic_keywords.json",
                data_home / "cet_coach.sqlite",
                data_home / "config.json",
            )
            for expected in expected_files:
                self.assertTrue(expected.is_file(), f"Missing expected installed file: {expected}")

            # Ensure no Python bytecode caches were copied into the bundle.
            self.assertFalse((dest / "core" / "__pycache__").exists())
            self.assertEqual(list((dest / "core").rglob("*.pyc")), [])

            plugin_meta = json.loads((dest / "plugin.json").read_text(encoding="utf-8"))
            self.assertEqual(plugin_meta["name"], "cet-english-coach")

            hooks_raw = (dest / "hooks.json").read_text(encoding="utf-8")
            self.assertEqual(PLACEHOLDER_RE.findall(hooks_raw), [])
            hooks_cfg = json.loads(hooks_raw)
            group = hooks_cfg["cet-english-coach"]
            self.assertIs(group["enabled"], True)

            resolved_home_str = str(data_home.resolve())
            for event_name, subcmd in (
                ("SessionStart", "antigravity-session-start"),
                ("PreInvocation", "antigravity-pre-invocation"),
            ):
                cmd = group[event_name][0]["command"]
                self.assertIn(sys.executable, cmd)
                self.assertIn(resolved_home_str, cmd)
                self.assertTrue(cmd.endswith(f" {subcmd}"))
                self.assertFalse(cmd.endswith('"'))

            # Prove the installed self-contained bundle executes end-to-end without the repo on PYTHONPATH.
            clean_env = {k: v for k, v in os.environ.items() if k not in {"PYTHONPATH", "CET_COACH_HOME"}}
            payload = {
                "conversationId": "install-smoke-conv",
                "lastUserInput": "Let's talk about remote work productivity and career growth in English.",
            }
            proc = subprocess.run(
                [
                    sys.executable,
                    str(dest / "scripts" / "hook_adapter.py"),
                    "antigravity-pre-invocation",
                    "--data-home",
                    str(data_home),
                ],
                input=json.dumps(payload),
                text=True,
                encoding="utf-8",
                capture_output=True,
                cwd=str(dest),
                env=clean_env,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"Hook execution failed: {proc.stderr}")
            hook_out = json.loads(proc.stdout)
            self.assertIn("injectSteps", hook_out)
            injected_text = hook_out["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertTrue(injected_text.startswith("[CET lang=zh-CN]"))

            # Seed sentinel progress, a custom import file, and a custom config setting.
            progress_db = data_home / "progress.sqlite"
            conn = init_progress_db(progress_db)
            try:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO word_progress
                        (word, seen_count, used_count, stage, last_seen_at, last_used_at, next_due_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "sentinelword",
                        7,
                        3,
                        4,
                        "2026-01-01T00:00:00+00:00",
                        "2026-01-02T00:00:00+00:00",
                        "2026-01-16T00:00:00+00:00",
                    ),
                )
                conn.commit()
            finally:
                conn.close()

            custom_dir = data_home / "custom_imports"
            custom_dir.mkdir(parents=True, exist_ok=True)
            custom_file = custom_dir / "my_notes.json"
            custom_payload = json.dumps(
                [{"word": "perseverance", "gloss_zh": "毅力", "in_cet4": 1, "in_cet6": 1}],
                ensure_ascii=False,
            )
            custom_file.write_text(custom_payload, encoding="utf-8")

            cfg_path = data_home / "config.json"
            cfg_data = json.loads(cfg_path.read_text(encoding="utf-8"))
            cfg_data["words_per_turn"] = 2
            cfg_path.write_text(json.dumps(cfg_data, indent=2, ensure_ascii=False), encoding="utf-8")

            # Reinstalling without --force must fail cleanly.
            with self.assertRaises(FileExistsError) as ctx:
                install.install_target(target="antigravity", data_home=data_home, dest=dest, force=False)
            self.assertIn("--force", str(ctx.exception))

            # Reinstalling with --force must refresh dest while preserving progress, custom imports, and config.
            stale_marker = dest / "stale_marker.txt"
            stale_marker.write_text("stale", encoding="utf-8")

            reinstall_summary = install.install_target(
                target="antigravity",
                data_home=data_home,
                dest=dest,
                force=True,
            )
            self.assertFalse(stale_marker.exists())
            self.assertGreaterEqual(reinstall_summary["db_summary"]["words"], 100)

            self.assertTrue(custom_file.is_file())
            self.assertEqual(custom_file.read_text(encoding="utf-8"), custom_payload)

            preserved_cfg = load_config(data_home)
            self.assertEqual(preserved_cfg["words_per_turn"], 2)

            check_conn = sqlite3.connect(str(progress_db))
            try:
                row = check_conn.execute(
                    "SELECT seen_count, used_count, stage FROM word_progress WHERE word = ?",
                    ("sentinelword",),
                ).fetchone()
            finally:
                check_conn.close()
            self.assertEqual(row, (7, 3, 4))

    def test_install_codex_and_claude_and_universal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)

            # 1. Codex target
            codex_dest = tmp / "codex_skill"
            codex_home = tmp / "codex_home"
            install.install_target(target="codex", data_home=codex_home, dest=codex_dest)
            self.assertTrue((codex_dest / "SKILL.md").is_file())
            self.assertTrue((codex_dest / "AGENTS.snippet.md").is_file())
            self.assertTrue((codex_dest / "mcp_config.snippet.json").is_file())
            self.assertTrue((codex_dest / "core" / "mcp_server.py").is_file())
            self.assertTrue((codex_dest / "data" / "builtin" / "sample_cet.json").is_file())
            self.assertTrue((codex_dest / "config.default.json").is_file())

            codex_mcp_raw = (codex_dest / "mcp_config.snippet.json").read_text(encoding="utf-8")
            self.assertEqual(PLACEHOLDER_RE.findall(codex_mcp_raw), [])
            codex_mcp = json.loads(codex_mcp_raw)
            server = codex_mcp["mcpServers"]["cet-english-coach"]
            self.assertEqual(server["command"], sys.executable)
            self.assertEqual(
                server["args"],
                [
                    f"{(codex_dest / 'core').resolve()}/mcp_server.py",
                    "--data-home",
                    str(codex_home.resolve()),
                ],
            )

            # 2. Claude Code target
            claude_dest = tmp / "claude_skill"
            claude_home = tmp / "claude_home"
            install.install_target(target="claude", data_home=claude_home, dest=claude_dest)
            self.assertTrue((claude_dest / "SKILL.md").is_file())
            self.assertTrue((claude_dest / "CLAUDE.snippet.md").is_file())
            self.assertTrue((claude_dest / "settings.hooks.json").is_file())
            self.assertTrue((claude_dest / "core" / "hook_adapter.py").is_file())

            claude_hooks_raw = (claude_dest / "settings.hooks.json").read_text(encoding="utf-8")
            self.assertEqual(PLACEHOLDER_RE.findall(claude_hooks_raw), [])
            claude_hooks = json.loads(claude_hooks_raw)
            claude_cmd = claude_hooks["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"]
            self.assertIn(sys.executable, claude_cmd)
            self.assertIn(f"{(claude_dest / 'core').resolve()}/hook_adapter.py", claude_cmd)
            self.assertIn(str(claude_home.resolve()), claude_cmd)
            self.assertTrue(claude_cmd.endswith(" claude-prompt"))
            self.assertFalse(claude_cmd.endswith('"'))

            # 3. Universal target
            univ_dest = tmp / "universal_bundle"
            univ_home = tmp / "universal_home"
            install.install_target(target="universal", data_home=univ_home, dest=univ_dest)
            self.assertTrue((univ_dest / "skills" / "cet-coach" / "SKILL.md").is_file())
            self.assertTrue((univ_dest / "AGENTS.snippet.md").is_file())
            self.assertTrue((univ_dest / "mcp_config.snippet.json").is_file())
            self.assertTrue((univ_dest / "core" / "coach_engine.py").is_file())

            univ_mcp_raw = (univ_dest / "mcp_config.snippet.json").read_text(encoding="utf-8")
            self.assertEqual(PLACEHOLDER_RE.findall(univ_mcp_raw), [])
            univ_mcp = json.loads(univ_mcp_raw)
            univ_server = univ_mcp["mcpServers"]["cet-english-coach"]
            self.assertEqual(univ_server["command"], sys.executable)
            self.assertEqual(
                univ_server["args"],
                [
                    f"{(univ_dest / 'core').resolve()}/mcp_server.py",
                    "--data-home",
                    str(univ_home.resolve()),
                ],
            )

            # 4. Dry-run creates zero files anywhere.
            dry_dest = tmp / "dry_dest"
            dry_home = tmp / "dry_home"
            dry_summary = install.install_target(
                target="antigravity",
                data_home=dry_home,
                dest=dry_dest,
                dry_run=True,
                native_lang="ja",
                exam_track="cet6-only",
            )
            self.assertTrue(dry_summary["dry_run"])
            self.assertGreater(len(dry_summary["planned_files"]), 5)
            self.assertEqual(dry_summary["config"]["native_language"], "ja")
            self.assertEqual(dry_summary["config"]["exam_track"], "cet6-only")
            self.assertFalse(dry_dest.exists())
            self.assertFalse(dry_home.exists())

            # 5. Default destination resolution (tested via dry_run + mocked home/cwd).
            fake_home = tmp / "fake_home"
            fake_cwd = tmp / "fake_cwd"
            fake_home.mkdir()
            fake_cwd.mkdir()
            with (
                mock.patch("pathlib.Path.home", return_value=fake_home),
                mock.patch("pathlib.Path.cwd", return_value=fake_cwd),
            ):
                ag_default = install.install_target("antigravity", data_home=dry_home, dry_run=True)
                codex_default = install.install_target("codex", data_home=dry_home, dry_run=True)
                claude_default = install.install_target("claude", data_home=dry_home, dry_run=True)
                univ_default = install.install_target("universal", data_home=dry_home, dry_run=True)

            self.assertEqual(
                Path(ag_default["dest"]),
                (fake_home / ".gemini" / "config" / "plugins" / "cet-english-coach").resolve(),
            )
            self.assertEqual(
                Path(codex_default["dest"]),
                (fake_home / ".codex" / "skills" / "cet-coach").resolve(),
            )
            self.assertEqual(
                Path(claude_default["dest"]),
                (fake_home / ".claude" / "skills" / "cet-coach").resolve(),
            )
            self.assertEqual(
                Path(univ_default["dest"]),
                (fake_cwd / "cet-english-coach-bundle").resolve(),
            )

            # 6. Validation errors for invalid target / exam_track.
            with self.assertRaises(ValueError):
                install.install_target("unknown-agent", data_home=dry_home, dest=dry_dest)
            with self.assertRaises(ValueError):
                install.install_target("codex", data_home=dry_home, dest=dry_dest, exam_track="ielts-only")

    def test_install_with_import_data_and_config_flags(self) -> None:
        repo_root = get_repo_root()
        repo_data_before = sorted(p.relative_to(repo_root).as_posix() for p in (repo_root / "data").rglob("*"))

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            dest = tmp / "claude_bundle"
            data_home = tmp / "custom_home"
            mock_csv = tmp / "my_cet_vocab.csv"
            mock_csv.write_text(
                "单词,释义,四级真题词频,频次分级,CEFR,是否考纲\n"
                "ubiquitousness,普遍存在；无处不在,18,高频,C1,考纲内\n"
                "resilience,韧性；恢复力,25,高频,B2,考纲内\n",
                encoding="utf-8-sig",
            )

            summary = install.install_target(
                target="claude",
                data_home=data_home,
                dest=dest,
                import_paths=[mock_csv],
                native_lang="zh-TW",
                exam_track="cet6-only",
            )

            self.assertEqual(summary["config"]["native_language"], "zh-TW")
            self.assertEqual(summary["config"]["exam_track"], "cet6-only")

            saved_cfg = json.loads((data_home / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(saved_cfg["native_language"], "zh-TW")
            self.assertEqual(saved_cfg["exam_track"], "cet6-only")

            copied_csv = data_home / "custom_imports" / "my_cet_vocab.csv"
            self.assertTrue(copied_csv.is_file())

            conn = sqlite3.connect(str(data_home / "cet_coach.sqlite"))
            try:
                row = conn.execute(
                    "SELECT word, cet4_freq, cet4_tier, cefr FROM words WHERE word = ?",
                    ("ubiquitousness",),
                ).fetchone()
            finally:
                conn.close()
            self.assertEqual(row, ("ubiquitousness", 18, "high", "C1"))

        repo_data_after = sorted(p.relative_to(repo_root).as_posix() for p in (repo_root / "data").rglob("*"))
        self.assertEqual(repo_data_before, repo_data_after)

    def test_fetch_open_wordlists_mocked_opener(self) -> None:
        repo_root = get_repo_root()
        repo_custom_before = sorted((repo_root / "data" / "custom").iterdir())

        with tempfile.TemporaryDirectory() as tmp_dir:
            data_home = Path(tmp_dir) / "fetch_home"
            seen_requests: list[tuple[str, str]] = []

            def valid_opener(request, timeout: float = 20.0):
                url = request.full_url if hasattr(request, "full_url") else str(request)
                user_agent = request.get_header("User-agent") if hasattr(request, "get_header") else ""
                seen_requests.append((url, user_agent or ""))
                if url.endswith("CET4_T.json"):
                    data = [{"name": "meticulous", "trans": ["adj. 一丝不苟的"], "usphone": "məˈtɪkjələs"}]
                elif url.endswith("CET6_T.json"):
                    data = [{"name": "ubiquitous", "trans": ["adj. 无处不在的"], "usphone": "juːˈbɪkwɪtəs"}]
                else:
                    raise AssertionError(f"Unexpected URL: {url}")
                return _MockHTTPResponse(json.dumps(data, ensure_ascii=False).encode("utf-8"))

            stderr_buf = io.StringIO()
            with contextlib.redirect_stderr(stderr_buf):
                written = install.fetch_open_wordlists(data_home, opener=valid_opener)

            self.assertEqual(len(written), 2)
            custom_dir = data_home / "custom_imports"
            self.assertEqual(written, [custom_dir / "CET4_T.json", custom_dir / "CET6_T.json"])
            for path in written:
                self.assertTrue(path.is_file())
                parsed = json.loads(path.read_text(encoding="utf-8"))
                self.assertIsInstance(parsed, list)
                self.assertGreater(len(parsed), 0)

            self.assertEqual(len(seen_requests), 2)
            for _, ua in seen_requests:
                self.assertTrue(ua, "Expected explicit User-Agent header")

            notice = stderr_buf.getvalue()
            self.assertIn("GPL-3.0", notice)
            self.assertIn("DATA_ATTRIBUTION.md", notice)

            # Invalid non-JSON payload (even on the second file) must fail cleanly without writing partial files.
            bad_home = Path(tmp_dir) / "bad_fetch_home"

            def partial_invalid_opener(request, timeout: float = 20.0):
                url = request.full_url if hasattr(request, "full_url") else str(request)
                if url.endswith("CET4_T.json"):
                    return _MockHTTPResponse(b'[{"name": "meticulous", "trans": ["adj. \xe4\xb8\x80\xe4\xb8\x9d\xe4\xb8\x8d\xe8\x8b\x9f\xe7\x9a\x84"]}]')
                return _MockHTTPResponse(b"<html>not json</html>")

            with self.assertRaises(ValueError):
                install.fetch_open_wordlists(bad_home, opener=partial_invalid_opener)

            bad_custom_dir = bad_home / "custom_imports"
            if bad_custom_dir.exists():
                self.assertEqual(list(bad_custom_dir.iterdir()), [])

            # End-to-end install_target(fetch_open=True) downloads & compiles words into cet_coach.sqlite,
            # while dry_run=True makes zero network calls and writes zero files.
            e2e_dest = Path(tmp_dir) / "fetch_dest"
            e2e_home = Path(tmp_dir) / "fetch_e2e_home"

            def failing_urlopen(*args, **kwargs):
                raise AssertionError("dry_run must not make network requests")

            with mock.patch("urllib.request.urlopen", side_effect=failing_urlopen):
                dry = install.install_target(
                    target="universal",
                    data_home=e2e_home,
                    dest=e2e_dest,
                    fetch_open=True,
                    dry_run=True,
                )
            self.assertTrue(dry["dry_run"])
            self.assertFalse(e2e_dest.exists())
            self.assertFalse(e2e_home.exists())

            def e2e_urlopen(request, timeout: float = 20.0):
                url = request.full_url if hasattr(request, "full_url") else str(request)
                if url.endswith("CET4_T.json"):
                    data = [{"name": "serendipity", "trans": ["n. 机缘巧合"], "usphone": "ˌserənˈdɪpəti"}]
                else:
                    data = [{"name": "perspicacious", "trans": ["adj. 敏锐的"], "usphone": "ˌpɜːrspɪˈkeɪʃəs"}]
                return _MockHTTPResponse(json.dumps(data, ensure_ascii=False).encode("utf-8"))

            with (
                mock.patch("urllib.request.urlopen", side_effect=e2e_urlopen),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                e2e_summary = install.install_target(
                    target="universal",
                    data_home=e2e_home,
                    dest=e2e_dest,
                    fetch_open=True,
                )
            self.assertEqual(len(e2e_summary["fetched_wordlists"]), 2)
            conn = sqlite3.connect(str(e2e_home / "cet_coach.sqlite"))
            try:
                fetched_words = {
                    row[0]
                    for row in conn.execute(
                        "SELECT word FROM words WHERE word IN ('serendipity', 'perspicacious')"
                    ).fetchall()
                }
            finally:
                conn.close()
            self.assertEqual(fetched_words, {"serendipity", "perspicacious"})

        repo_custom_after = sorted((repo_root / "data" / "custom").iterdir())
        self.assertEqual(repo_custom_before, repo_custom_after)

    def test_cli_main_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            dest = tmp / "cli_dest"
            data_home = tmp / "cli_home"

            stdout_buf = io.StringIO()
            stderr_buf = io.StringIO()
            with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
                rc = install.main(
                    [
                        "--target",
                        "antigravity",
                        "--dest",
                        str(dest),
                        "--data-home",
                        str(data_home),
                        "--native-lang",
                        "ja",
                        "--track",
                        "cet4+6",
                        "--json",
                    ]
                )

            self.assertEqual(rc, 0, stderr_buf.getvalue())
            parsed = json.loads(stdout_buf.getvalue())
            self.assertEqual(parsed["target"], "antigravity")
            self.assertFalse(parsed["dry_run"])
            self.assertEqual(parsed["config"]["native_language"], "ja")
            self.assertEqual(parsed["config"]["exam_track"], "cet4+6")
            self.assertTrue((dest / "hooks.json").is_file())

            # Second run without --force returns non-zero with clear stderr message.
            stdout_buf2 = io.StringIO()
            stderr_buf2 = io.StringIO()
            with contextlib.redirect_stdout(stdout_buf2), contextlib.redirect_stderr(stderr_buf2):
                rc2 = install.main(
                    [
                        "--target",
                        "antigravity",
                        "--dest",
                        str(dest),
                        "--data-home",
                        str(data_home),
                    ]
                )
            self.assertNotEqual(rc2, 0)
            self.assertIn("--force", stderr_buf2.getvalue())

            # Invalid target returns non-zero cleanly.
            stdout_buf3 = io.StringIO()
            stderr_buf3 = io.StringIO()
            with contextlib.redirect_stdout(stdout_buf3), contextlib.redirect_stderr(stderr_buf3):
                rc3 = install.main(["--target", "nonexistent"])
            self.assertNotEqual(rc3, 0)
            self.assertTrue(stderr_buf3.getvalue().strip())

            # Human-readable --dry-run returns 0 and leaves dest/home untouched.
            dry_dest = tmp / "cli_dry_dest"
            dry_home = tmp / "cli_dry_home"
            stdout_buf4 = io.StringIO()
            stderr_buf4 = io.StringIO()
            with contextlib.redirect_stdout(stdout_buf4), contextlib.redirect_stderr(stderr_buf4):
                rc4 = install.main(
                    [
                        "--target",
                        "universal",
                        "--dest",
                        str(dry_dest),
                        "--data-home",
                        str(dry_home),
                        "--dry-run",
                    ]
                )
            self.assertEqual(rc4, 0, stderr_buf4.getvalue())
            self.assertIn("Dry run", stdout_buf4.getvalue())
            self.assertFalse(dry_dest.exists())
            self.assertFalse(dry_home.exists())


if __name__ == "__main__":
    unittest.main()
