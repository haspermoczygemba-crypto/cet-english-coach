"""Privacy, configuration, path resolution, and starter data tests for Task 1."""

from __future__ import annotations

import csv
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core.paths import (
    get_config_path,
    get_content_db_path,
    get_custom_imports_dir,
    get_data_home,
    get_progress_db_path,
    get_repo_root,
    load_config,
    save_config,
)

EXPECTED_DEFAULT_CONFIG = {
    "exam_track": "cet4-first",
    "native_language": "zh-CN",
    "min_cefr": "B1",
    "words_per_turn": 4,
    "session_warmup_words": 12,
    "include_exam_snippet": True,
    "exam_match_threshold": 2,
    "quiet_on_pure_chinese": True,
    "allow_zero_exam": False,
    "voice_mode_rules": True,
}

DOC_PATH_PLACEHOLDERS = {
    "...",
    "…",
    "you",
    "yourname",
    "your-name",
    "your_name",
    "user",
    "username",
    "example",
}

SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", ".superpowers", ".venv", "venv"}
BINARY_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".pyc", ".zip", ".gz", ".exe", ".dll"}


def _iter_repo_files(repo_root: Path) -> list[Path]:
    """Return all tracked and non-gitignored untracked files under repo_root."""
    try:
        proc = subprocess.run(
            [
                "git",
                "-C",
                str(repo_root),
                "-c",
                "core.quotepath=false",
                "ls-files",
                "--cached",
                "--others",
                "--exclude-standard",
                "-z",
            ],
            capture_output=True,
            check=True,
        )
        raw_items = proc.stdout.decode("utf-8", errors="replace").split("\0")
        files = [repo_root / item for item in raw_items if item]
        return [p for p in files if p.is_file()]
    except (OSError, subprocess.SubprocessError):
        results: list[Path] = []
        for path in repo_root.rglob("*"):
            if not path.is_file():
                continue
            if any(part in SKIP_DIRS for part in path.parts):
                continue
            results.append(path)
        return results


def _is_placeholder_segment(segment: str) -> bool:
    cleaned = segment.strip("`\"'.,;:()[]")
    if not cleaned:
        return True
    if cleaned.startswith("<") and cleaned.endswith(">"):
        inner = cleaned[1:-1]
        if inner and "<" not in inner and ">" not in inner:
            return True
    if cleaned.startswith("{") and cleaned.endswith("}"):
        inner = cleaned.strip("{}")
        if inner and "{" not in inner and "}" not in inner:
            return True
    cleaned_inner = cleaned.strip("<>{}")
    if not cleaned_inner:
        return True
    return cleaned_inner.lower() in DOC_PATH_PLACEHOLDERS


class TestPathsAndConfig(unittest.TestCase):
    def test_get_data_home_honors_override_env_and_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_env, tempfile.TemporaryDirectory() as tmp_override:
            with mock.patch.dict(os.environ, {"CET_COACH_HOME": tmp_env}, clear=False):
                self.assertEqual(get_data_home(), Path(tmp_env))
                self.assertEqual(get_data_home(override=tmp_override), Path(tmp_override))

            env_without_home = {k: v for k, v in os.environ.items() if k != "CET_COACH_HOME"}
            with mock.patch.dict(os.environ, env_without_home, clear=True):
                self.assertEqual(get_data_home(), Path.home() / ".cet-english-coach")

    def test_path_helpers_resolve_under_data_home(self) -> None:
        repo_root = get_repo_root()
        self.assertTrue((repo_root / "config.default.json").is_file())
        with tempfile.TemporaryDirectory() as tmp_dir:
            home = Path(tmp_dir)
            self.assertEqual(get_content_db_path(home), home / "cet_coach.sqlite")
            self.assertEqual(get_progress_db_path(home), home / "progress.sqlite")
            self.assertEqual(get_config_path(home), home / "config.json")
            self.assertEqual(get_custom_imports_dir(home), home / "custom_imports")

            with mock.patch.dict(os.environ, {"CET_COACH_HOME": tmp_dir}, clear=False):
                self.assertEqual(get_content_db_path(""), home / "cet_coach.sqlite")
                self.assertEqual(get_progress_db_path("   "), home / "progress.sqlite")
                self.assertEqual(get_config_path(""), home / "config.json")
                self.assertEqual(get_custom_imports_dir(""), home / "custom_imports")

            env_without_home = {k: v for k, v in os.environ.items() if k != "CET_COACH_HOME"}
            with mock.patch.dict(os.environ, env_without_home, clear=True):
                expected_default = Path.home() / ".cet-english-coach"
                self.assertEqual(get_content_db_path(""), expected_default / "cet_coach.sqlite")
                self.assertEqual(get_config_path(""), expected_default / "config.json")

    def test_load_config_defaults_and_save_merge(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            home = Path(tmp_dir) / "nested_home"
            defaults = load_config(data_home=home)
            for key, expected in EXPECTED_DEFAULT_CONFIG.items():
                self.assertIn(key, defaults)
                self.assertEqual(defaults[key], expected)

            saved_path = save_config(
                {"native_language": "zh-TW", "words_per_turn": 3, "allow_zero_exam": True},
                data_home=home,
            )
            self.assertEqual(saved_path, home / "config.json")
            self.assertTrue(saved_path.is_file())

            merged = load_config(data_home=home)
            self.assertEqual(merged["native_language"], "zh-TW")
            self.assertEqual(merged["words_per_turn"], 3)
            self.assertTrue(merged["allow_zero_exam"])
            self.assertEqual(merged["exam_track"], "cet4-first")
            self.assertEqual(merged["min_cefr"], "B1")
            self.assertEqual(merged["session_warmup_words"], 12)
            self.assertTrue(merged["voice_mode_rules"])

            # UTF-8 BOM (common on Windows Notepad / PowerShell 5.1) must preserve overrides.
            saved_path.write_text(
                json.dumps({"native_language": "ja", "words_per_turn": 2}),
                encoding="utf-8-sig",
            )
            bom_loaded = load_config(data_home=home)
            self.assertEqual(bom_loaded["native_language"], "ja")
            self.assertEqual(bom_loaded["words_per_turn"], 2)
            self.assertEqual(bom_loaded["exam_track"], "cet4-first")

            # Malformed JSON must fail open to defaults.
            saved_path.write_text("{malformed json", encoding="utf-8")
            recovered = load_config(data_home=home)
            self.assertEqual(recovered, EXPECTED_DEFAULT_CONFIG)

            # Invalid UTF-8 bytes (e.g., GBK-saved or corrupted file) must also fail open.
            saved_path.write_bytes(b'\xff\xfe{"native_language": "\xd6\xd0\xce\xc4"}')
            recovered_bad_utf8 = load_config(data_home=home)
            self.assertEqual(recovered_bad_utf8, EXPECTED_DEFAULT_CONFIG)


class TestBuiltinStarterData(unittest.TestCase):
    def setUp(self) -> None:
        self.repo_root = get_repo_root()

    def test_sample_cet_json_schema_and_coverage(self) -> None:
        sample_path = self.repo_root / "data" / "builtin" / "sample_cet.json"
        self.assertTrue(sample_path.is_file())
        entries = json.loads(sample_path.read_text(encoding="utf-8"))
        self.assertIsInstance(entries, list)
        self.assertGreaterEqual(len(entries), 100)

        seen_words: set[str] = set()
        cet4_high_count = 0
        cet6_only_count = 0
        valid_cefr = {"B1", "B2", "C1"}
        valid_tiers = {"high", "mid", "base"}

        for entry in entries:
            word = entry.get("word")
            self.assertIsInstance(word, str)
            self.assertTrue(word and word == word.strip().lower(), f"Invalid word: {word!r}")
            self.assertNotIn(word, seen_words, f"Duplicate word: {word}")
            seen_words.add(word)

            gloss = entry.get("gloss_zh")
            self.assertIsInstance(gloss, str)
            self.assertTrue(0 < len(gloss.strip()) <= 20, f"Invalid gloss_zh for {word}: {gloss!r}")

            full_gloss = entry.get("full_gloss_zh")
            self.assertIsInstance(full_gloss, str)
            self.assertTrue(full_gloss.strip(), f"Empty full_gloss_zh for {word}")

            in_cet4 = entry.get("in_cet4")
            in_cet6 = entry.get("in_cet6")
            self.assertIn(in_cet4, (0, 1))
            self.assertIn(in_cet6, (0, 1))
            self.assertTrue(in_cet4 == 1 or in_cet6 == 1, f"{word} must belong to CET-4 or CET-6")

            self.assertIn(entry.get("cefr"), valid_cefr, f"Invalid CEFR for {word}")
            self.assertIn(entry.get("cet4_tier"), valid_tiers, f"Invalid tier for {word}")
            self.assertIsInstance(entry.get("cet4_freq"), int)
            self.assertGreaterEqual(entry["cet4_freq"], 0)
            self.assertIsInstance(entry.get("topics"), list)
            self.assertGreater(len(entry["topics"]), 0, f"Missing topics for {word}")

            if in_cet4 == 1 and entry["cet4_tier"] == "high":
                cet4_high_count += 1
            if in_cet4 == 0 and in_cet6 == 1:
                cet6_only_count += 1

        self.assertGreaterEqual(len(seen_words), 100)
        self.assertGreaterEqual(cet6_only_count, 15)
        self.assertGreaterEqual(cet4_high_count, 50)

    def test_stopwords_topics_and_custom_sample_csv(self) -> None:
        stopwords_path = self.repo_root / "data" / "builtin" / "cefr_stopwords.json"
        stopwords = json.loads(stopwords_path.read_text(encoding="utf-8"))
        self.assertIsInstance(stopwords, list)
        self.assertGreaterEqual(len(stopwords), 100)
        self.assertEqual(stopwords, sorted(set(stopwords)))
        for required in ("would", "work", "study", "time", "make", "get", "author", "student"):
            self.assertIn(required, stopwords)

        sample_words = {
            e["word"]
            for e in json.loads(
                (self.repo_root / "data" / "builtin" / "sample_cet.json").read_text(encoding="utf-8")
            )
        }
        self.assertEqual(set(stopwords) & sample_words, set())

        topics_path = self.repo_root / "data" / "builtin" / "topic_keywords.json"
        topics = json.loads(topics_path.read_text(encoding="utf-8"))
        self.assertIsInstance(topics, dict)
        self.assertEqual(len(topics), 12)
        for bucket, spec in topics.items():
            self.assertIsInstance(spec, dict, f"Topic bucket {bucket} must be dict")
            self.assertGreater(len(spec.get("triggers", [])), 0)
            concepts = spec.get("concepts", [])
            self.assertGreater(len(concepts), 0)
            for concept in concepts:
                self.assertIn(concept, sample_words, f"Topic {bucket} concept {concept!r} missing from sample_cet.json")

        csv_path = self.repo_root / "data" / "custom" / "sample_exam_items.csv"
        with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
            rows = list(csv.reader(fh))
        expected_headers = ["年份", "月份", "级别", "试卷套次", "题型", "题号", "题目", "选项", "答案", "解析"]
        self.assertEqual(rows[0], expected_headers)
        self.assertEqual(len(rows) - 1, 3)


WIN_USER_RE = re.compile(
    r"[A-Za-z]:[/\\]{1,2}Us" + r"ers[/\\]{1,2}([^\s\"'`\\/:*?|()[\],;]+)",
    re.IGNORECASE,
)
MAC_USER_RE = re.compile(r"(?<![A-Za-z0-9_])/Us" + r"ers/([^\s\"'`\\/:*?|()[\],;]+)")
LIN_USER_RE = re.compile(r"(?<![A-Za-z0-9_])/ho" + r"me/([^\s\"'`\\/:*?|()[\],;]+)")
SECRET_PATTERNS = (
    re.compile(r"\bsk" + r"-[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bgh" + r"p_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bAI" + r"za[0-9A-Za-z_-]{20,}\b"),
    re.compile(r"\bAK" + r"IA[0-9A-Z]{16}\b"),
)
PDF_FILENAME_RE = re.compile(r"[\w\u4e00-\u9fff-]+\.p" + r"df\b", re.IGNORECASE)
FORBIDDEN_LITERALS = (
    "工作" + "区",
    "星火" + "英语",
    "华研" + "外语",
    "真题" + "扫描",
)


def _scan_text_for_privacy_violations(rel: str, text: str) -> list[str]:
    violations: list[str] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for label, pattern in (
            ("Windows user path", WIN_USER_RE),
            ("macOS user path", MAC_USER_RE),
            ("Linux home path", LIN_USER_RE),
        ):
            for match in pattern.finditer(line):
                segment = match.group(1)
                if not _is_placeholder_segment(segment):
                    violations.append(f"{rel}:{lineno}: {label} ({match.group(0)})")

        for secret_re in SECRET_PATTERNS:
            for match in secret_re.finditer(line):
                violations.append(f"{rel}:{lineno}: potential secret ({match.group(0)[:10]}...)")

        for match in PDF_FILENAME_RE.finditer(line):
            violations.append(f"{rel}:{lineno}: PDF filename reference ({match.group(0)})")

        for literal in FORBIDDEN_LITERALS:
            if literal in line:
                violations.append(f"{rel}:{lineno}: forbidden local/commercial literal ({literal})")
    return violations


def _scan_file_for_privacy_violations(path: Path, rel: str) -> list[str]:
    suffix = path.suffix.lower()
    if suffix in {".pdf", ".sqlite", ".sqlite3"}:
        return [f"{rel}: forbidden file type ({suffix})"]
    if suffix in BINARY_EXTENSIONS:
        return []

    raw_bytes = path.read_bytes()
    if b"\x00" in raw_bytes:
        return []
    text = raw_bytes.decode("utf-8", errors="replace")

    return _scan_text_for_privacy_violations(rel, text)


class TestRepoPrivacyGuard(unittest.TestCase):
    def test_privacy_scanner_catches_real_leaks_and_allows_doc_placeholders(self) -> None:
        safe_doc = (
            "Examples: C:\\Us" + "ers\\..., <C:\\Us" + "ers\\...>, C:\\\\Us" + "ers\\\\<user>, "
            "/Us" + "ers/<user>, /ho" + "me/example, /Us" + "ers/{user}, /Us" + "ers/{{USER}}, prefix sk" + "-\n"
            "No commercial PDFs committed."
        )
        self.assertEqual(_scan_text_for_privacy_violations("doc.md", safe_doc), [])

        leaks = [
            "path = C:\\Us" + "ers\\alice\\Desktop",
            '{"exe": "C:\\\\Us' + 'ers\\\\alice\\\\python.exe"}',
            "lower = c:\\us" + "ers\\alice\\notes.txt",
            "angle_win = <C:\\Us" + "ers\\alice>",
            "angle_mac = </Us" + "ers/bob>",
            "angle_mixed = C:\\Us" + "ers\\<foo>alice",
            "brace_mac = {/Us" + "ers/bob}",
            "mac = /Us" + "ers/bob/notes.txt",
            "lin = /ho" + "me/charlie/project",
            "token = sk" + "-1234567890abcdef1234",
            "source = cet4_2025.p" + "df",
            "dir = 桌面\\" + "工作" + "区\\demo",
        ]
        for sample in leaks:
            found = _scan_text_for_privacy_violations("leak.txt", sample)
            self.assertGreater(len(found), 0, f"Scanner failed to catch synthetic leak: {sample!r}")

    def test_privacy_scanner_scans_non_utf8_text_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            gbk_file = Path(tmp_dir) / "notes_gbk.csv"
            gbk_bytes = ("备注,C:\\Us" + "ers\\alice\\Desktop\n").encode("gbk")
            gbk_file.write_bytes(gbk_bytes)
            gbk_violations = _scan_file_for_privacy_violations(gbk_file, "notes_gbk.csv")
            self.assertGreater(len(gbk_violations), 0)

            latin1_file = Path(tmp_dir) / "notes_latin1.txt"
            latin1_bytes = ("caf\xe9 token=sk" + "-1234567890abcdef1234\n").encode("latin-1")
            latin1_file.write_bytes(latin1_bytes)
            latin1_violations = _scan_file_for_privacy_violations(latin1_file, "notes_latin1.txt")
            self.assertGreater(len(latin1_violations), 0)

    def test_no_personal_paths_or_secrets_in_repo(self) -> None:
        repo_root = get_repo_root()
        repo_files = _iter_repo_files(repo_root)
        self.assertGreater(len(repo_files), 0)

        violations: list[str] = []
        for path in repo_files:
            rel = path.relative_to(repo_root).as_posix()
            violations.extend(_scan_file_for_privacy_violations(path, rel))

        self.assertEqual(violations, [], "Privacy/secret violations found:\n" + "\n".join(violations))


if __name__ == "__main__":
    unittest.main()
