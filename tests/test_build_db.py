"""Unit tests for Task 2: SQLite Content Compiler (core/build_db.py)."""

from __future__ import annotations

import csv
import io
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from core.build_db import build_database, detect_csv_kind, main
from core.paths import get_content_db_path, get_custom_imports_dir, get_repo_root


def _write_bom_csv(path: Path, headers: list[str], rows: list[list[str]]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(headers)
        writer.writerows(rows)


class TestDetectCsvKind(unittest.TestCase):
    def test_detect_all_five_csv_kinds(self) -> None:
        self.assertEqual(
            detect_csv_kind(["\ufeff单词", "真题句频", "考频层级", "CEFR", "是否考纲", "简明释义"]),
            "cet_freq",
        )
        self.assertEqual(
            detect_csv_kind([" 单词 ", "简明释义"]),
            "cet_freq",
        )
        self.assertEqual(
            detect_csv_kind(["单词", "考频层级", "出现次数", "覆盖试卷数"]),
            "cet_freq",
        )
        self.assertEqual(
            detect_csv_kind(["单词", "出现次数", "覆盖试卷数"]),
            "cet_freq_secondary",
        )
        self.assertEqual(
            detect_csv_kind(["单词", "出现次数", "覆盖试卷数", "简明释义"]),
            "cet_freq_secondary",
        )
        self.assertEqual(
            detect_csv_kind(["类别", "考点", "具体内容", "量化说明", "来源"]),
            "exam_points",
        )
        self.assertEqual(
            detect_csv_kind(["年份", "月份", "级别", "试卷套次", "题型", "题号", "题目", "选项", "答案", "解析"]),
            "exam_items",
        )
        self.assertEqual(
            detect_csv_kind(["题目", "解析"]),
            "exam_items",
        )
        self.assertEqual(
            detect_csv_kind(["foo", "bar", "baz"]),
            "unknown",
        )
        self.assertEqual(
            detect_csv_kind(["单词", "备注"]),
            "unknown",
        )
        self.assertEqual(detect_csv_kind([]), "unknown")


class TestBuildDatabase(unittest.TestCase):
    def test_builtin_only_build(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            home = Path(tmp_dir) / "coach_home"
            summary = build_database(data_home=home)

            db_path = get_content_db_path(home)
            self.assertTrue(db_path.is_file())
            self.assertEqual(summary["db_path"], str(db_path))
            self.assertGreaterEqual(summary["words"], 100)
            self.assertGreater(summary["high_freq_words"], 0)
            # Ruling 1: repo data/custom/sample_exam_items.csv must NOT be auto-imported.
            self.assertEqual(summary["exam_items"], 0)
            self.assertEqual(summary["exam_points"], 0)
            self.assertIsInstance(summary["fts_enabled"], bool)

            conn = sqlite3.connect(str(db_path))
            try:
                meta = dict(conn.execute("SELECT key, value FROM meta").fetchall())
                self.assertEqual(meta.get("schema_version"), "1")
                self.assertEqual(meta.get("fts_enabled"), "1" if summary["fts_enabled"] else "0")
                self.assertTrue(meta.get("built_at"))

                word_cols = {row[1] for row in conn.execute("PRAGMA table_info(words)").fetchall()}
                expected_word_cols = {
                    "word",
                    "in_cet4",
                    "in_cet6",
                    "cet4_freq",
                    "cet4_tier",
                    "cefr",
                    "in_syllabus",
                    "usphone",
                    "ukphone",
                    "gloss_zh",
                    "full_gloss_zh",
                    "priority_score",
                    "is_stopword",
                }
                self.assertEqual(word_cols, expected_word_cols)

                # All concise glosses must stay within <= 40 chars.
                max_gloss_len = conn.execute("SELECT MAX(LENGTH(gloss_zh)) FROM words").fetchone()[0]
                self.assertLessEqual(max_gloss_len, 40)

                # Builtin B2 high-freq word has high priority and is_stopword == 0.
                impl = conn.execute(
                    "SELECT cet4_tier, cefr, is_stopword, priority_score FROM words WHERE word = 'implement'"
                ).fetchone()
                self.assertIsNotNone(impl)
                self.assertEqual(impl[0], "high")
                self.assertEqual(impl[1], "B2")
                self.assertEqual(impl[2], 0)

                # Builtin CET-6 only word keeps cet4_tier == 'base'.
                scrutinize = conn.execute(
                    "SELECT in_cet4, in_cet6, cet4_tier FROM words WHERE word = 'scrutinize'"
                ).fetchone()
                self.assertEqual(scrutinize, (0, 1, "base"))
            finally:
                conn.close()

            # Repeated builds must be idempotent.
            summary_again = build_database(data_home=home)
            self.assertEqual(summary_again["words"], summary["words"])
            self.assertEqual(summary_again["high_freq_words"], summary["high_freq_words"])
            self.assertEqual(summary_again["exam_points"], summary["exam_points"])
            self.assertEqual(summary_again["exam_items"], summary["exam_items"])
            self.assertEqual(summary_again["fts_enabled"], summary["fts_enabled"])

            # Verify stopword flagging and penalty when a stopword enters the corpus.
            stop_dir = Path(tmp_dir) / "stop_src"
            stop_dir.mkdir()
            _write_bom_csv(
                stop_dir / "freq_with_stopword.csv",
                ["单词", "真题句频", "考频层级", "CEFR", "是否考纲", "简明释义"],
                [["would", "95", "高频", "A1", "考纲内", "将；会"]],
            )
            build_database(data_home=home, extra_sources=[stop_dir])
            conn = sqlite3.connect(str(db_path))
            try:
                would_row = conn.execute(
                    "SELECT is_stopword, priority_score FROM words WHERE word = 'would'"
                ).fetchone()
                impl_row = conn.execute(
                    "SELECT is_stopword, priority_score FROM words WHERE word = 'implement'"
                ).fetchone()
                self.assertEqual(would_row[0], 1)
                self.assertEqual(impl_row[0], 0)
                self.assertLess(would_row[1], impl_row[1])
            finally:
                conn.close()

    def test_utf8_bom_csv_and_subset_dedup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            home = root / "coach_home"
            src = root / "imports"
            src.mkdir()

            long_gloss = (
                "n. 算法，计算步骤，规则集合；用于解决复杂计算、数据处理与自动推理问题的精确有限指令序列（计算机核心术语）"
            )

            # 01: Primary CET frequency CSV (with UTF-8 BOM)
            _write_bom_csv(
                src / "01_cet4_full.csv",
                ["单词", "真题句频", "考频层级", "CEFR", "是否考纲", "简明释义"],
                [
                    ["would", "80", "高频", "A1", "考纲内", "将会；可能"],
                    ["apple", "25", "高频", "A1", "考纲内", "苹果"],
                    ["algorithm", "20", "高频", "B2", "超纲", long_gloss],
                    ["heuristic", "8", "低频", "C1", "超纲", "启发式的；探索方法"],
                    ["esoteric", "3", "低频", "C2", "超纲", "深奥难懂的"],
                    ["abacus", "0", "零真题", "B2", "考纲内", "算盘"],
                    ["obscure", "0", "", "C1", "考纲内", "晦涩的；不著名的"],
                    ["abandon", "18", "高频", "B2", "考纲内", "放弃；抛弃"],
                    ["implement", "45", "高频", "B2", "考纲内", "实施；贯彻执行"],
                    ["in spite of", "12", "中频", "B1", "考纲内", "尽管"],
                    ["123bad", "5", "低频", "", "考纲内", "无效词条"],
                ],
            )

            # 02: Overlapping subset of 01 (lower freq on abandon must not overwrite max 18)
            _write_bom_csv(
                src / "02_cet4_subset.csv",
                ["单词", "真题句频", "考频层级", "CEFR", "是否考纲", "简明释义"],
                [
                    ["abandon", "12", "中频", "B2", "考纲内", "放弃"],
                    ["algorithm", "20", "高频", "B2", "超纲", "算法"],
                ],
            )

            # 03: Secondary frequency CSV
            _write_bom_csv(
                src / "03_cet4_secondary.csv",
                ["单词", "出现次数", "覆盖试卷数"],
                [
                    ["abandon", "10", "5"],
                    ["calibrate", "12", "6"],
                ],
            )

            # 04: Exam points CSV (with duplicate entry to test dedup)
            _write_bom_csv(
                src / "04_exam_points.csv",
                ["类别", "考点", "具体内容", "量化说明", "来源"],
                [
                    ["阅读", "转折定位", "but/however/yet 后常出答案句", "高频出现", "真题统计"],
                    ["阅读", "转折定位", "but/however/yet 后常出答案句", "高频出现", "真题统计"],
                    ["翻译", "无灵主语", "用抽象名词作主语增强地道感", "常考技巧", "真题统计"],
                ],
            )

            long_prompt = (
                "Directions: Write a short essay discussing how digital libraries consolidate academic journals "
                "and help university students verify research findings efficiently across disciplines."
            )

            # 05: Exam items combined table (two different years sharing paper='第1套')
            _write_bom_csv(
                src / "05_exam_all.csv",
                ["年份", "月份", "级别", "试卷套次", "题型", "题号", "题目", "选项", "答案", "解析"],
                [
                    [
                        "2023",
                        "06",
                        "CET-4",
                        "第1套",
                        "翻译",
                        "1",
                        "随着校园数字化图书馆的发展，学生可以高效检索学术资料。",
                        "",
                        "With the development of digital campus libraries, students can retrieve academic resources efficiently.",
                        "高频考点：retrieve、academic resources、efficiently。",
                    ],
                    [
                        "2024",
                        "12",
                        "CET-4",
                        "第1套",
                        "翻译",
                        "1",
                        long_prompt,
                        "",
                        "Sample answer for 2024 paper 1.",
                        "重点词：consolidate、verify、disciplines。",
                    ],
                ],
            )

            # 06: Overlapping CET-4-only subset repeating 2023/06 第1套
            _write_bom_csv(
                src / "06_exam_cet4_only.csv",
                ["年份", "月份", "级别", "试卷套次", "题型", "题号", "题目", "选项", "答案", "解析"],
                [
                    [
                        "2023",
                        "06",
                        "CET-4",
                        "第1套",
                        "翻译",
                        "1",
                        "随着校园数字化图书馆的发展，学生可以高效检索学术资料。",
                        "",
                        "With the development of digital campus libraries, students can retrieve academic resources efficiently.",
                        "高频考点：retrieve、academic resources、efficiently。",
                    ],
                ],
            )

            # Community JSON wordlists (CET4_T.json & CET6_T.json)
            (src / "CET4_T.json").write_text(
                json.dumps(
                    [
                        {
                            "name": "abandon",
                            "trans": ["vt. 放弃，遗弃，抛弃", "n. 放任，狂热"],
                            "usphone": "əˈbændən",
                            "ukphone": "əˈbændən",
                        },
                        {
                            "name": "zephyr",
                            "trans": ["n. 和风，微风"],
                            "usphone": "ˈzefər",
                            "ukphone": "ˈzefə",
                        },
                        {
                            "name": "  Well-Known ",
                            "trans": "adj. 众所周知的，著名的",
                            "usphone": "ˌwel ˈnoʊn",
                            "ukphone": "ˌwel ˈnəʊn",
                        },
                    ],
                    ensure_ascii=False,
                ),
                encoding="utf-8-sig",
            )
            (src / "CET6_T.json").write_text(
                json.dumps(
                    [
                        {
                            "name": "ubiquitous",
                            "trans": ["adj. 无所不在的，普遍存在的"],
                            "usphone": "juːˈbɪkwɪtəs",
                            "ukphone": "juːˈbɪkwɪtəs",
                        }
                    ],
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            # Ignorable files: README.md, non-wordlist JSON object, unknown CSV
            (src / "README.md").write_text("# Notes\nDo not parse markdown.\n", encoding="utf-8")
            (src / "metadata.json").write_text(json.dumps({"note": "not a wordlist"}), encoding="utf-8")
            _write_bom_csv(src / "unknown_table.csv", ["col_a", "col_b"], [["x", "y"]])

            summary = build_database(data_home=home, extra_sources=[src], copy_to_custom=True)

            self.assertEqual(summary["exam_points"], 2)
            self.assertEqual(summary["exam_items"], 2)

            db_path = get_content_db_path(home)
            conn = sqlite3.connect(str(db_path))
            conn.row_factory = sqlite3.Row
            try:
                # 超纲 freq=20 word
                algo = conn.execute("SELECT * FROM words WHERE word = 'algorithm'").fetchone()
                self.assertIsNotNone(algo)
                self.assertEqual(algo["in_cet4"], 1)
                self.assertEqual(algo["in_syllabus"], "超纲")
                self.assertEqual(algo["cet4_freq"], 20)
                self.assertEqual(algo["cet4_tier"], "high")
                self.assertLessEqual(len(algo["gloss_zh"]), 40)
                self.assertGreater(len(algo["full_gloss_zh"]), 40)

                # 超纲 freq=8 boundary -> in_cet4=1, low tier
                heur = conn.execute("SELECT * FROM words WHERE word = 'heuristic'").fetchone()
                self.assertEqual(heur["in_cet4"], 1)
                self.assertEqual(heur["in_syllabus"], "超纲")
                self.assertEqual(heur["cet4_tier"], "low")

                # 超纲 freq=3 -> not forced into in_cet4
                eso = conn.execute("SELECT * FROM words WHERE word = 'esoteric'").fetchone()
                self.assertEqual(eso["in_cet4"], 0)
                self.assertEqual(eso["in_syllabus"], "超纲")

                # 零真题 word and primary-table freq=0 word -> cet4_tier == 'zero'
                abacus = conn.execute("SELECT * FROM words WHERE word = 'abacus'").fetchone()
                self.assertEqual(abacus["cet4_freq"], 0)
                self.assertEqual(abacus["cet4_tier"], "zero")

                obscure = conn.execute("SELECT * FROM words WHERE word = 'obscure'").fetchone()
                self.assertEqual(obscure["cet4_freq"], 0)
                self.assertEqual(obscure["cet4_tier"], "zero")

                # Hyphenated word with string trans normalized cleanly
                well_known = conn.execute("SELECT * FROM words WHERE word = 'well-known'").fetchone()
                self.assertIsNotNone(well_known)
                self.assertEqual(well_known["in_cet4"], 1)
                self.assertEqual(well_known["cet4_tier"], "base")
                self.assertIn("众所周知", well_known["gloss_zh"])

                # JSON-only CET-4 & CET-6 words keep cet4_tier == 'base'
                zephyr = conn.execute("SELECT * FROM words WHERE word = 'zephyr'").fetchone()
                self.assertEqual(zephyr["in_cet4"], 1)
                self.assertEqual(zephyr["in_cet6"], 0)
                self.assertEqual(zephyr["cet4_tier"], "base")

                ubiq = conn.execute("SELECT * FROM words WHERE word = 'ubiquitous'").fetchone()
                self.assertEqual(ubiq["in_cet4"], 0)
                self.assertEqual(ubiq["in_cet6"], 1)
                self.assertEqual(ubiq["cet4_tier"], "base")

                # JSON phonetics merge onto CSV word without overwriting freq/tier/cefr/syllabus
                abandon = conn.execute("SELECT * FROM words WHERE word = 'abandon'").fetchone()
                self.assertEqual(abandon["usphone"], "əˈbændən")
                self.assertEqual(abandon["ukphone"], "əˈbændən")
                self.assertEqual(abandon["cet4_freq"], 18)
                self.assertEqual(abandon["cet4_tier"], "high")
                self.assertEqual(abandon["cefr"], "B2")
                self.assertEqual(abandon["in_syllabus"], "考纲内")

                # Max freq merge across sample_cet.json (34) and CSV (45)
                impl = conn.execute("SELECT * FROM words WHERE word = 'implement'").fetchone()
                self.assertEqual(impl["cet4_freq"], 45)
                self.assertEqual(impl["cet4_tier"], "high")

                # Secondary freq word merges onto builtin gloss cleanly (mid tier, freq=12)
                cal = conn.execute("SELECT * FROM words WHERE word = 'calibrate'").fetchone()
                self.assertEqual(cal["cet4_freq"], 12)
                self.assertEqual(cal["cet4_tier"], "mid")
                self.assertTrue(cal["gloss_zh"])

                # Stopword & A1 penalty vs B2 high-freq word
                would = conn.execute("SELECT * FROM words WHERE word = 'would'").fetchone()
                apple = conn.execute("SELECT * FROM words WHERE word = 'apple'").fetchone()
                self.assertEqual(would["is_stopword"], 1)
                self.assertLess(would["priority_score"], abandon["priority_score"])
                self.assertLess(apple["priority_score"], abandon["priority_score"])

                # Invalid words skipped
                self.assertIsNone(conn.execute("SELECT 1 FROM words WHERE word = 'in spite of'").fetchone())
                self.assertIsNone(conn.execute("SELECT 1 FROM words WHERE word = '123bad'").fetchone())

                # Exam items: both 2023 and 2024 第1套 preserved, duplicate 2023 deduplicated
                items = conn.execute(
                    "SELECT year, month, paper, short_snippet FROM exam_items ORDER BY year"
                ).fetchall()
                self.assertEqual(len(items), 2)
                self.assertEqual([r["year"] for r in items], ["2023", "2024"])
                for r in items:
                    self.assertTrue(r["short_snippet"])
                    self.assertLessEqual(len(r["short_snippet"]), 80)

                # FTS5 or fallback lookup finds inserted words and exam items
                if summary["fts_enabled"]:
                    fts_word = conn.execute(
                        "SELECT word FROM words_fts WHERE words_fts MATCH 'abandon'"
                    ).fetchall()
                    self.assertEqual([r[0] for r in fts_word], ["abandon"])

                    fts_item = conn.execute(
                        "SELECT item_id FROM exam_items_fts WHERE exam_items_fts MATCH 'consolidate'"
                    ).fetchall()
                    self.assertEqual(len(fts_item), 1)
                else:
                    like_word = conn.execute(
                        "SELECT word FROM words WHERE word LIKE '%abandon%'"
                    ).fetchall()
                    self.assertEqual([r[0] for r in like_word], ["abandon"])
            finally:
                conn.close()

            # copy_to_custom=True copies valid CSV/JSON and skips README.md / non-wordlist JSON / unknown CSV
            custom_dir = get_custom_imports_dir(home)
            copied_names = {p.name for p in custom_dir.iterdir() if p.is_file()}
            self.assertIn("01_cet4_full.csv", copied_names)
            self.assertIn("05_exam_all.csv", copied_names)
            self.assertIn("CET4_T.json", copied_names)
            self.assertIn("CET6_T.json", copied_names)
            self.assertNotIn("README.md", copied_names)
            self.assertNotIn("metadata.json", copied_names)
            self.assertNotIn("unknown_table.csv", copied_names)

            # Rebuilding from persisted custom_imports without extra_sources yields identical counts
            rebuilt = build_database(data_home=home)
            self.assertEqual(rebuilt["words"], summary["words"])
            self.assertEqual(rebuilt["high_freq_words"], summary["high_freq_words"])
            self.assertEqual(rebuilt["exam_points"], summary["exam_points"])
            self.assertEqual(rebuilt["exam_items"], summary["exam_items"])

            # Passing custom_imports itself with copy_to_custom=True must not error (no self-copy)
            self_copy = build_database(data_home=home, extra_sources=[custom_dir], copy_to_custom=True)
            self.assertEqual(self_copy["words"], summary["words"])

    def test_fts5_unavailable_graceful_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            home = Path(tmp_dir) / "no_fts_home"
            with mock.patch("core.build_db._build_fts_indexes", return_value=False):
                summary = build_database(data_home=home)
            self.assertFalse(summary["fts_enabled"])
            conn = sqlite3.connect(str(get_content_db_path(home)))
            try:
                meta = dict(conn.execute("SELECT key, value FROM meta").fetchall())
                self.assertEqual(meta["fts_enabled"], "0")
            finally:
                conn.close()

    def test_cli_main_and_json_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            home = root / "cli_home"
            src = root / "cli_import"
            src.mkdir()
            _write_bom_csv(
                src / "points.csv",
                ["类别", "考点", "具体内容", "量化说明", "来源"],
                [["写作", "主题句", "每段首句点明核心观点", "必考", "测试"]],
            )

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = main(["--data-home", str(home), "--import", str(src), "--copy-imports", "--json"])
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertGreaterEqual(payload["words"], 100)
            self.assertEqual(payload["exam_points"], 1)
            self.assertEqual(payload["db_path"], str(get_content_db_path(home)))
            self.assertTrue((get_custom_imports_dir(home) / "points.csv").is_file())

            # Also verify plain human-readable output exits 0
            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                rc2 = main(["--data-home", str(home)])
            self.assertEqual(rc2, 0)
            self.assertIn("words=", buf2.getvalue())

            # Direct script invocation (python core/build_db.py) must work cleanly
            script_path = get_repo_root() / "core" / "build_db.py"
            proc = subprocess.run(
                [sys.executable, str(script_path), "--data-home", str(home), "--json"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            sub_payload = json.loads(proc.stdout)
            self.assertEqual(sub_payload["exam_points"], 1)

    def test_secondary_glossless_word_heavily_penalized(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            home = root / "secondary_home"
            src = root / "secondary_src"
            src.mkdir()

            # Secondary freq CSV only (no gloss column) with high-frequency unseen inflections/tokens
            _write_bom_csv(
                src / "03_secondary_only.csv",
                ["单词", "出现次数", "覆盖试卷数"],
                [
                    ["implemented", "35", "18"],
                    ["unseenword", "18", "10"],
                ],
            )
            # Low-frequency glossed word in primary CSV for direct comparison
            _write_bom_csv(
                src / "01_primary_low.csv",
                ["单词", "真题句频", "考频层级", "CEFR", "是否考纲", "简明释义"],
                [["modest", "2", "低频", "B1", "考纲内", "谦虚的；适度的"]],
            )

            build_database(data_home=home, extra_sources=[src])
            conn = sqlite3.connect(str(get_content_db_path(home)))
            conn.row_factory = sqlite3.Row
            try:
                glossed_low = conn.execute("SELECT * FROM words WHERE word = 'modest'").fetchone()
                glossed_base = conn.execute("SELECT * FROM words WHERE word = 'scrutinize'").fetchone()
                glossed_high = conn.execute("SELECT * FROM words WHERE word = 'implement'").fetchone()

                for raw_word, expected_freq in (("implemented", 35), ("unseenword", 18)):
                    row = conn.execute("SELECT * FROM words WHERE word = ?", (raw_word,)).fetchone()
                    self.assertIsNotNone(row)
                    self.assertEqual(row["cet4_freq"], expected_freq)
                    self.assertEqual(row["cet4_tier"], "high")
                    self.assertEqual(row["gloss_zh"], "")
                    self.assertEqual(row["full_gloss_zh"], "")
                    # Stored for lookup/audit, but strongly penalized below every normal glossed candidate.
                    self.assertLess(row["priority_score"], 0.0)
                    self.assertLess(row["priority_score"], glossed_low["priority_score"])
                    self.assertLess(row["priority_score"], glossed_base["priority_score"])
                    self.assertLess(row["priority_score"], glossed_high["priority_score"])
            finally:
                conn.close()

    def test_atomic_build_cleans_temp_file_on_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            home = Path(tmp_dir) / "err_home"
            with mock.patch("core.build_db._build_fts_indexes", side_effect=RuntimeError("boom")):
                with self.assertRaises(RuntimeError):
                    build_database(data_home=home)
            self.assertFalse(get_content_db_path(home).exists())
            leftover = list(home.glob("*.tmp")) if home.exists() else []
            self.assertEqual(leftover, [])


if __name__ == "__main__":
    unittest.main()
