"""Unit tests for Task 3: Deterministic Coach Engine, Spaced Repetition & CLI."""

from __future__ import annotations

import contextlib
import csv
import io
import json
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import core.coach_engine as coach_engine
from core.build_db import build_database
from core.coach_engine import (
    build_session_warmup,
    build_turn_pack,
    classify_input,
    get_study_stats,
    init_progress_db,
    lookup_word,
    main,
    search_exam,
)
from core.paths import (
    get_content_db_path,
    get_progress_db_path,
    load_config,
    save_config,
)

CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _write_csv(path: Path, headers: list[str], rows: list[list[str]]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(headers)
        writer.writerows(rows)


def _write_json(path: Path, payload: object) -> None:
    with path.open("w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)


class TestClassifyInput(unittest.TestCase):
    def test_pause_resume_code_heavy_and_language_classification(self) -> None:
        paused = classify_input("暂停四六级")
        self.assertEqual(paused["intent"], "pause")

        paused_en = classify_input("Please pause cet for now")
        self.assertEqual(paused_en["intent"], "pause")

        resumed = classify_input("恢复四六级")
        self.assertEqual(resumed["intent"], "resume")

        resumed_en = classify_input("resume cet please")
        self.assertEqual(resumed_en["intent"], "resume")

        pure_zh = classify_input("帮我看一下这个接口的报错原因")
        self.assertEqual(pure_zh["kind"], "pure_chinese")
        self.assertIsNone(pure_zh["intent"])
        self.assertTrue(any(term in pure_zh["zh_terms"] for term in ("接口", "报错")))

        mixed = classify_input("Please help me refactor this Python module and verify behavior")
        self.assertEqual(mixed["kind"], "english_or_mixed")
        self.assertIn("refactor", mixed["en_tokens"])
        self.assertIn("verify", mixed["en_tokens"])

        code_heavy_msg = (
            "Fix:\n```python\n"
            + "\n".join(f"value_{i} = compute_metric(item_{i}, threshold={i})" for i in range(12))
            + "\n```"
        )
        code_res = classify_input(code_heavy_msg)
        self.assertEqual(code_res["kind"], "code_heavy")
        self.assertIsNone(code_res["intent"])

        stack_trace = "\n".join(
            [
                "Error:",
                "Traceback (most recent call last):",
                '  File "/workspace/app/pipeline.py", line 42, in run_job',
                "    result = processor.execute(payload, retries=3)",
                '  File "/workspace/app/worker.py", line 108, in execute',
                "    return self._client.send_request(endpoint, timeout=30)",
                "RuntimeError: connection reset by peer during handshake",
            ]
        )
        trace_res = classify_input(stack_trace)
        self.assertEqual(trace_res["kind"], "code_heavy")

    def test_prose_starting_with_code_keywords_not_classified_code_heavy(self) -> None:
        prose_samples = [
            "public transport improves urban efficiency",
            "private companies invest in clean infrastructure",
            "import tariffs affect international trade balances",
            "class discussion was insightful and coherent",
            "return this book to the campus library tomorrow",
            "from campus research we observed clear trends",
        ]
        for sentence in prose_samples:
            with self.subTest(sentence=sentence):
                cls = classify_input(sentence)
                self.assertEqual(cls["kind"], "english_or_mixed")
                self.assertIsNone(cls["intent"])

        # Unmistakable multi-line code without fences still classifies as code_heavy
        raw_code = "\n".join(
            [
                "import sqlite3 as db",
                "class MetricsRunner(BaseRunner):",
                "    public static void main(String[] args) {",
                "    return self.compute_score(items)",
            ]
        )
        self.assertEqual(classify_input(raw_code)["kind"], "code_heavy")

        # End-to-end check: prose starting with 'public '/'import '/'class '/'return ' is NOT skipped
        with tempfile.TemporaryDirectory() as tmp_dir:
            home = Path(tmp_dir) / "coach_home"
            build_database(data_home=home)
            for idx, sentence in enumerate(prose_samples[:5]):
                pack = build_turn_pack(sentence, conversation_id=f"conv-prose-{idx}", data_home=home)
                self.assertFalse(pack["skipped"], msg=f"Unexpected skip for: {sentence}")
                self.assertEqual(pack["reason"], "ok")
                self.assertTrue(pack["text"].startswith("[CET lang=zh-CN] "))


class TestCoachEngineCore(unittest.TestCase):
    def test_turn_pack_selects_b1_b2_and_skips_a1_stopwords_and_zero_tier(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            home = root / "coach_home"
            src_dir = root / "sources"
            src_dir.mkdir()

            _write_csv(
                src_dir / "cet4_primary.csv",
                ["单词", "真题句频", "考频层级", "CEFR", "是否考纲", "简明释义"],
                [
                    ["would", "260", "高频词", "A1", "考纲内", "将；会"],
                    ["work", "220", "高频词", "A1", "考纲内", "工作"],
                    ["zeroexamword", "0", "零考频", "B2", "考纲内", "零频测试词"],
                    ["alowcefrword", "80", "高频词", "A2", "考纲内", "低阶测试词"],
                ],
            )
            _write_csv(
                src_dir / "secondary_freq.csv",
                ["单词", "出现次数", "覆盖试卷数"],
                [
                    ["glosslessalpha", "99", "20"],
                    ["glosslessbeta", "88", "18"],
                ],
            )

            build_database(data_home=home, extra_sources=[src_dir], copy_to_custom=True)

            forbidden = {"would", "work", "zeroexamword", "alowcefrword", "glosslessalpha", "glosslessbeta"}
            t0 = time.perf_counter()
            pack = build_turn_pack(
                "Let us refactor this Python module and verify the API config",
                conversation_id="conv-filter",
                data_home=home,
            )
            elapsed_ms = (time.perf_counter() - t0) * 1000.0

            self.assertFalse(pack["skipped"])
            self.assertEqual(pack["reason"], "ok")
            self.assertLess(elapsed_ms, 100.0)
            self.assertEqual(len(pack["words"]), 4)
            self.assertIsNone(pack["exam_ref"])

            text = pack["text"]
            self.assertNotIn("\n", text)
            self.assertTrue(text.startswith("[CET lang=zh-CN] "))
            self.assertLessEqual(len(text), 220)

            selected = {item["word"] for item in pack["words"]}
            self.assertTrue(selected.isdisjoint(forbidden))
            for item in pack["words"]:
                self.assertNotIn(item["cefr"], {"A1", "A2"})
                self.assertNotEqual(item["cet4_tier"], "zero")
                self.assertEqual(item["is_stopword"], 0)
                self.assertNotEqual(item["gloss_zh"], "")

    def test_cet6_unlabeled_words_pass_min_cefr_b2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            home = root / "coach_home"
            src_dir = root / "sources"
            src_dir.mkdir()

            _write_json(
                src_dir / "cet6_unlabeled.json",
                [
                    {"word": "obfuscate", "gloss_zh": "使模糊；混淆", "in_cet4": 0, "in_cet6": 1, "cefr": ""},
                    {"word": "corroborate", "gloss_zh": "证实；确证", "in_cet4": 0, "in_cet6": 1, "cefr": ""},
                    {"word": "ubiquitous", "gloss_zh": "无处不在的", "in_cet4": 0, "in_cet6": 1, "cefr": ""},
                    {"word": "ameliorate", "gloss_zh": "改善；减轻", "in_cet4": 0, "in_cet6": 1, "cefr": ""},
                    {"word": "b1excluded", "gloss_zh": "被排除的B1词", "in_cet4": 0, "in_cet6": 1, "cefr": "B1"},
                    {"word": "a2excluded", "gloss_zh": "被排除的A2词", "in_cet4": 0, "in_cet6": 1, "cefr": "A2"},
                ],
            )
            build_database(data_home=home, extra_sources=[src_dir], copy_to_custom=True)

            # Remove labeled B2/C1/C2 CET-6 words to prove unlabeled CEFR="" alone succeeds.
            with contextlib.closing(sqlite3.connect(str(get_content_db_path(home)))) as conn:
                conn.execute("DELETE FROM words WHERE in_cet6 = 1 AND cefr IN ('B2', 'C1', 'C2')")
                conn.commit()

            cfg = load_config(home)
            cfg["exam_track"] = "cet6-only"
            cfg["min_cefr"] = "B2"
            save_config(cfg, home)

            pack = build_turn_pack(
                "Please explain these advanced academic verbs in detail",
                conversation_id="conv-cet6",
                data_home=home,
            )
            self.assertFalse(pack["skipped"])
            self.assertEqual(len(pack["words"]), 4)
            selected = {w["word"] for w in pack["words"]}
            self.assertEqual(selected, {"obfuscate", "corroborate", "ubiquitous", "ameliorate"})
            self.assertNotIn("b1excluded", selected)
            self.assertNotIn("a2excluded", selected)

            warmup = build_session_warmup("conv-cet6-warm", data_home=home, count=4)
            self.assertEqual(len(warmup["words"]), 4)
            self.assertNotIn("b1excluded", {w["word"] for w in warmup["words"]})

    def test_user_vocab_usage_and_spaced_repetition(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            home = Path(tmp_dir) / "coach_home"
            build_database(data_home=home)

            pack1 = build_turn_pack(
                "We need to consolidate and implement this compatible module while verifying results",
                conversation_id="conv-srs",
                data_home=home,
            )
            self.assertFalse(pack1["skipped"])
            for expected in ("compatible", "consolidate", "implement", "verify"):
                self.assertIn(expected, pack1["used_words"])

            with contextlib.closing(init_progress_db(get_progress_db_path(home))) as pconn:
                for word in ("compatible", "consolidate", "implement", "verify"):
                    row = pconn.execute(
                        "SELECT used_count, stage, last_used_at, next_due_at FROM word_progress WHERE word = ?",
                        (word,),
                    ).fetchone()
                    self.assertIsNotNone(row)
                    self.assertGreaterEqual(row["used_count"], 1)
                    self.assertGreaterEqual(row["stage"], 1)
                    self.assertTrue(row["last_used_at"])
                    self.assertGreater(row["next_due_at"], row["last_used_at"])

                state_row = pconn.execute(
                    "SELECT turn_count, recent_words_json FROM conversation_state WHERE conversation_id = ?",
                    ("conv-srs",),
                ).fetchone()
                self.assertEqual(state_row["turn_count"], 1)
                recent_after_1 = json.loads(state_row["recent_words_json"])

            turn1_words = {w["word"] for w in pack1["words"]}
            self.assertEqual(set(recent_after_1), turn1_words)
            # Newly used words must not be echoed right back in the same turn.
            self.assertTrue(turn1_words.isdisjoint(set(pack1["used_words"])))

            pack2 = build_turn_pack(
                "Now let us optimize the pipeline and eliminate redundant operations",
                conversation_id="conv-srs",
                data_home=home,
            )
            self.assertFalse(pack2["skipped"])
            turn2_words = {w["word"] for w in pack2["words"]}
            self.assertTrue(turn1_words.isdisjoint(turn2_words))

            # Verify due review priority when a previously seen word becomes overdue.
            past_iso = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
            with contextlib.closing(init_progress_db(get_progress_db_path(home))) as pconn:
                pconn.execute(
                    """
                    INSERT INTO word_progress (word, seen_count, used_count, stage, last_seen_at, last_used_at, next_due_at)
                    VALUES ('hypothesis', 2, 0, 1, ?, '', ?)
                    ON CONFLICT(word) DO UPDATE SET seen_count=2, used_count=0, stage=1, next_due_at=excluded.next_due_at
                    """,
                    (past_iso, past_iso),
                )
                pconn.commit()

            pack_due = build_turn_pack(
                "Let us review general topics today in English",
                conversation_id="conv-due-check",
                data_home=home,
            )
            self.assertIn("hypothesis", {w["word"] for w in pack_due["words"]})

    def test_pause_resume_and_pure_chinese_and_code_heavy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            home = Path(tmp_dir) / "coach_home"
            build_database(data_home=home)

            p = build_turn_pack("暂停四六级", conversation_id="conv-pr", data_home=home)
            self.assertTrue(p["skipped"])
            self.assertEqual(p["reason"], "paused")
            self.assertEqual(p["text"], "")

            with contextlib.closing(init_progress_db(get_progress_db_path(home))) as pconn:
                row = pconn.execute(
                    "SELECT paused FROM conversation_state WHERE conversation_id = ?",
                    ("conv-pr",),
                ).fetchone()
                self.assertEqual(row["paused"], 1)

            still_paused = build_turn_pack(
                "Please help me refactor this module and verify results",
                conversation_id="conv-pr",
                data_home=home,
            )
            self.assertTrue(still_paused["skipped"])
            self.assertEqual(still_paused["reason"], "paused")
            self.assertEqual(still_paused["text"], "")

            resumed = build_turn_pack("恢复四六级", conversation_id="conv-pr", data_home=home)
            self.assertFalse(resumed["skipped"])
            self.assertEqual(resumed["reason"], "resumed")
            self.assertTrue(resumed["text"].startswith("[CET lang=zh-CN] "))
            self.assertEqual(len(resumed["words"]), 4)

            with contextlib.closing(init_progress_db(get_progress_db_path(home))) as pconn:
                row = pconn.execute(
                    "SELECT paused FROM conversation_state WHERE conversation_id = ?",
                    ("conv-pr",),
                ).fetchone()
                self.assertEqual(row["paused"], 0)

            pure_zh = build_turn_pack(
                "帮我总结一下今天的会议纪要和后续安排",
                conversation_id="conv-pr",
                data_home=home,
            )
            self.assertTrue(pure_zh["skipped"])
            self.assertEqual(pure_zh["reason"], "pure_chinese")
            self.assertEqual(pure_zh["text"], "")

            code_msg = (
                "Check:\n```python\n"
                + "\n".join(f"def helper_{i}(x): return x * {i} + 1" for i in range(15))
                + "\n```"
            )
            code_pack = build_turn_pack(code_msg, conversation_id="conv-pr", data_home=home)
            self.assertTrue(code_pack["skipped"])
            self.assertEqual(code_pack["reason"], "code_heavy")
            self.assertEqual(code_pack["text"], "")

            # Disable quiet_on_pure_chinese -> pure Chinese yields a normal pack.
            cfg = load_config(home)
            cfg["quiet_on_pure_chinese"] = False
            save_config(cfg, home)

            non_quiet = build_turn_pack(
                "帮我总结一下今天的会议纪要和后续安排",
                conversation_id="conv-pr",
                data_home=home,
            )
            self.assertFalse(non_quiet["skipped"])
            self.assertEqual(non_quiet["reason"], "ok")
            self.assertTrue(non_quiet["text"].startswith("[CET lang=zh-CN] "))

    def test_non_chinese_native_language_omits_gloss_zh(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            home = Path(tmp_dir) / "coach_home"
            build_database(data_home=home)

            cfg = load_config(home)
            cfg["native_language"] = "ja"
            save_config(cfg, home)

            warmup = build_session_warmup("conv-ja", data_home=home)
            self.assertTrue(warmup["text"].startswith("[CET-Pool lang=ja] "))
            self.assertLessEqual(len(warmup["text"]), 360)
            self.assertIsNone(CJK_RE.search(warmup["text"]))
            self.assertNotIn("(", warmup["text"])

            turn = build_turn_pack(
                "Let us optimize this algorithm and evaluate performance",
                conversation_id="conv-ja",
                data_home=home,
            )
            self.assertFalse(turn["skipped"])
            self.assertTrue(turn["text"].startswith("[CET lang=ja] "))
            self.assertLessEqual(len(turn["text"]), 220)
            self.assertIsNone(CJK_RE.search(turn["text"]))
            self.assertNotIn("(", turn["text"])

    def test_exam_snippet_threshold_prevents_irrelevant_quotes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            home = root / "coach_home"
            src_dir = root / "sources"
            src_dir.mkdir()

            _write_csv(
                src_dir / "exam_items.csv",
                ["年份", "月份", "级别", "试卷套次", "题型", "题号", "题目", "选项", "答案", "解析"],
                [
                    [
                        "2024",
                        "06",
                        "CET4",
                        "1",
                        "Reading",
                        "46",
                        "Renewable solar energy storage transforms coastal power grid resilience across urban regions.",
                        "A) ... B) ...",
                        "A",
                        "Focus on renewable energy storage and power grid transformation in reading comprehension.",
                    ]
                ],
            )
            build_database(data_home=home, extra_sources=[src_dir], copy_to_custom=True)

            # 0 matching keywords -> None
            unrelated = build_turn_pack(
                "We should organize our campus library reading club this weekend",
                conversation_id="conv-exam-0",
                data_home=home,
            )
            self.assertIsNone(unrelated["exam_ref"])
            self.assertNotIn("\n", unrelated["text"])

            # Only 1 matching distinct keyword ("energy") -> None (threshold=2)
            single_hit = build_turn_pack(
                "Please check how much energy this laptop consumes during sleep",
                conversation_id="conv-exam-1",
                data_home=home,
            )
            self.assertIsNone(single_hit["exam_ref"])
            self.assertNotIn("\n", single_hit["text"])

            # Single-keyword repeated in inflected forms ("solar" / "energy" alone, e.g. "energy and energies") -> still 1 distinct keyword -> None
            inflected_single = build_turn_pack(
                "Please compare energy and energies across different laptops",
                conversation_id="conv-exam-1b",
                data_home=home,
            )
            self.assertIsNone(inflected_single["exam_ref"])
            self.assertNotIn("\n", inflected_single["text"])

            # >= 2 matching distinct keywords ("renewable", "solar", "energy", "grid") -> exam_ref returned!
            multi_hit = build_turn_pack(
                "How does renewable solar energy improve power grid stability?",
                conversation_id="conv-exam-2",
                data_home=home,
            )
            self.assertIsNotNone(multi_hit["exam_ref"])
            lines = multi_hit["text"].splitlines()
            self.assertEqual(len(lines), 2)
            self.assertLessEqual(len(lines[0]), 220)
            self.assertTrue(lines[1].startswith("[CET-Ref CET4-2024.06] "))
            self.assertLessEqual(len(lines[1]), 120)

            # include_exam_snippet=False suppresses exam_ref even with >=2 matches.
            cfg = load_config(home)
            cfg["include_exam_snippet"] = False
            save_config(cfg, home)

            disabled = build_turn_pack(
                "How does renewable solar energy improve power grid stability?",
                conversation_id="conv-exam-3",
                data_home=home,
            )
            self.assertIsNone(disabled["exam_ref"])
            self.assertNotIn("\n", disabled["text"])

    def test_session_warmup_and_no_turn1_repeat(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            home = root / "coach_home"
            src_dir = root / "sources"
            src_dir.mkdir()

            _write_csv(
                src_dir / "exam_points.csv",
                ["类别", "考点", "具体内容", "量化说明", "来源"],
                [
                    ["阅读", "主旨大意", "关注首尾段转折词与重复核心概念", "高频", "四级真题"],
                    ["听力", "同义替换", "选项常使用词性或近义动词替换原词", "高频", "四级真题"],
                ],
            )
            build_database(data_home=home, extra_sources=[src_dir], copy_to_custom=True)

            warmup = build_session_warmup(
                conversation_id="conv-warm-1",
                data_home=home,
                topic="coding python refactor",
            )
            self.assertEqual(len(warmup["words"]), 12)
            self.assertGreaterEqual(len(warmup["exam_points"]), 2)
            self.assertNotIn("\n", warmup["text"])
            self.assertTrue(warmup["text"].startswith("[CET-Pool lang=zh-CN] "))
            self.assertLessEqual(len(warmup["text"]), 360)

            warmup_words = {w["word"] for w in warmup["words"]}
            with contextlib.closing(init_progress_db(get_progress_db_path(home))) as pconn:
                row = pconn.execute(
                    "SELECT recent_words_json FROM conversation_state WHERE conversation_id = ?",
                    ("conv-warm-1",),
                ).fetchone()
                self.assertEqual(set(json.loads(row["recent_words_json"])), warmup_words)

            turn1 = build_turn_pack(
                "Please help me refactor this Python config plugin safely",
                conversation_id="conv-warm-1",
                data_home=home,
            )
            self.assertFalse(turn1["skipped"])
            turn1_words = {w["word"] for w in turn1["words"]}
            self.assertTrue(warmup_words.isdisjoint(turn1_words))

    def test_lookup_word_search_exam_and_study_stats(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            home = root / "coach_home"
            src_dir = root / "sources"
            src_dir.mkdir()

            _write_csv(
                src_dir / "exam_items.csv",
                ["年份", "月份", "级别", "试卷套次", "题型", "题号", "题目", "选项", "答案", "解析"],
                [
                    [
                        "2023",
                        "12",
                        "CET4",
                        "2",
                        "Translation",
                        "1",
                        "Digital infrastructure accelerates rural commerce and modern logistics.",
                        "",
                        "数字基础设施加速了农村商业与现代物流的发展。",
                        "重点考查 accelerate 与 infrastructure 的搭配翻译。",
                    ],
                    [
                        "2024",
                        "12",
                        "CET6",
                        "1",
                        "Reading",
                        "51",
                        "Artificial intelligence augments clinical diagnostics with rigorous validation.",
                        "",
                        "C",
                        "考查 augment 与 rigorous 在学术阅读中的语境含义。",
                    ],
                ],
            )
            build_database(data_home=home, extra_sources=[src_dir], copy_to_custom=True)

            found = lookup_word("implement", data_home=home)
            self.assertIsNotNone(found)
            self.assertEqual(found["word"], "implement")
            self.assertIn("progress", found)

            found_lemma = lookup_word("implementing", data_home=home)
            self.assertIsNotNone(found_lemma)
            self.assertEqual(found_lemma["word"], "implement")

            self.assertIsNone(lookup_word("notarealcetwordxyz", data_home=home))

            # FTS search
            fts_hits = search_exam("digital infrastructure logistics", limit=3, data_home=home)
            self.assertGreaterEqual(len(fts_hits), 1)
            self.assertEqual(fts_hits[0]["year"], "2023")

            # Fallback LIKE search when fts_enabled == '0'
            with contextlib.closing(sqlite3.connect(str(get_content_db_path(home)))) as conn:
                conn.execute("UPDATE meta SET value = '0' WHERE key = 'fts_enabled'")
                conn.commit()
            like_hits = search_exam("rigorous validation", limit=3, data_home=home)
            self.assertGreaterEqual(len(like_hits), 1)
            self.assertEqual(like_hits[0]["level"], "CET6")

            # Study stats after activity
            build_session_warmup("conv-stats", data_home=home, count=6)
            build_turn_pack(
                "We should consolidate and optimize this reliable workflow",
                conversation_id="conv-stats",
                data_home=home,
            )
            stats = get_study_stats(data_home=home)
            self.assertGreaterEqual(stats["total_words"], 100)
            self.assertGreaterEqual(stats["seen_words"], 6)
            self.assertGreaterEqual(stats["used_words"], 2)
            self.assertEqual(stats["exam_items"], 2)
            self.assertGreaterEqual(stats["conversations"], 1)

    def test_latency_with_5000_plus_words(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            home = root / "coach_home"
            src_dir = root / "sources"
            src_dir.mkdir()

            synthetic_words = [
                {
                    "word": f"synthword{chr(97 + (i // 676) % 26)}{chr(97 + (i // 26) % 26)}{chr(97 + i % 26)}",
                    "gloss_zh": f"测试词义{i % 97}",
                    "in_cet4": 1 if i % 3 != 0 else 0,
                    "in_cet6": 1 if i % 2 == 0 else 0,
                    "cet4_freq": i % 40,
                    "cefr": ("B1", "B2", "C1", "")[i % 4],
                }
                for i in range(5200)
            ]
            _write_json(src_dir / "bulk_cet4_cet6.json", synthetic_words)
            summary = build_database(data_home=home, extra_sources=[src_dir], copy_to_custom=True)
            self.assertGreaterEqual(summary["words"], 5200)

            t0 = time.perf_counter()
            warmup = build_session_warmup("conv-perf", data_home=home, topic="engineering robot")
            warmup_ms = (time.perf_counter() - t0) * 1000.0

            t1 = time.perf_counter()
            turn = build_turn_pack(
                "We need to calibrate this durable prototype and verify precision",
                conversation_id="conv-perf",
                data_home=home,
            )
            turn_ms = (time.perf_counter() - t1) * 1000.0

            self.assertEqual(len(warmup["words"]), 12)
            self.assertEqual(len(turn["words"]), 4)
            self.assertLess(warmup_ms, 100.0)
            self.assertLess(turn_ms, 100.0)

    def test_fts5_active_skips_english_like_scan_and_keeps_latency_under_100ms(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            home = root / "coach_home"
            src_dir = root / "sources"
            src_dir.mkdir()

            exam_rows = [
                [
                    "2022",
                    "06",
                    "CET4",
                    str((i % 3) + 1),
                    "Reading",
                    str(i + 1),
                    f"Synthetic passage number {i} examining maritime architecture and archival preservation.",
                    "",
                    "A",
                    f"Detailed commentary on archival topic {i}.",
                ]
                for i in range(550)
            ]
            exam_rows.append(
                [
                    "2024",
                    "06",
                    "CET4",
                    "1",
                    "Reading",
                    "46",
                    "Renewable solar energy storage transforms coastal power grid resilience.",
                    "",
                    "A",
                    "考点解析：重点掌握新能源电网与可再生能源阅读词汇。",
                ]
            )
            _write_csv(
                src_dir / "bulk_exam_items.csv",
                ["年份", "月份", "级别", "试卷套次", "题型", "题号", "题目", "选项", "答案", "解析"],
                exam_rows,
            )
            summary = build_database(data_home=home, extra_sources=[src_dir], copy_to_custom=True)
            self.assertTrue(summary["fts_enabled"])
            self.assertGreaterEqual(summary["exam_items"], 551)

            sql_log: list[str] = []
            real_open = coach_engine._open_content_db

            def _traced_open(data_home_arg: object = None) -> sqlite3.Connection:
                conn = real_open(data_home_arg)  # type: ignore[arg-type]
                conn.set_trace_callback(sql_log.append)
                return conn

            with mock.patch.object(coach_engine, "_open_content_db", side_effect=_traced_open):
                # 1. Matching English turn (< 20 FTS hits) must use FTS5 and NEVER LIKE-scan exam_items
                t0 = time.perf_counter()
                matched_pack = build_turn_pack(
                    "How does renewable solar energy improve power grid resilience?",
                    conversation_id="conv-fts-1",
                    data_home=home,
                )
                matched_ms = (time.perf_counter() - t0) * 1000.0

                # 2. Unrelated English turn (0 FTS hits) must ALSO never LIKE-scan exam_items
                t1 = time.perf_counter()
                unmatched_pack = build_turn_pack(
                    "Let us schedule our weekly campus library book club meeting",
                    conversation_id="conv-fts-2",
                    data_home=home,
                )
                unmatched_ms = (time.perf_counter() - t1) * 1000.0

            self.assertIsNotNone(matched_pack["exam_ref"])
            self.assertIsNone(unmatched_pack["exam_ref"])
            self.assertLess(matched_ms, 100.0)
            self.assertLess(unmatched_ms, 100.0)

            fts_queries = [q for q in sql_log if "exam_items_fts" in q and "MATCH" in q]
            exam_like_queries = [q for q in sql_log if "FROM exam_items" in q and "LIKE" in q]
            self.assertGreaterEqual(len(fts_queries), 2)
            self.assertEqual(exam_like_queries, [], msg=f"Unexpected LIKE scan when FTS5 active: {exam_like_queries}")

            # 3. CJK zh_terms supplement still works under active FTS5 when quiet_on_pure_chinese=False
            cfg = load_config(home)
            cfg["quiet_on_pure_chinese"] = False
            save_config(cfg, home)
            zh_pack = build_turn_pack(
                "我想复习可再生能源和新能源电网相关的阅读考点",
                conversation_id="conv-fts-zh",
                data_home=home,
            )
            self.assertIsNotNone(zh_pack["exam_ref"])

    def test_inflected_keywords_match_base_lemma_exam_items_via_fts5(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            home = root / "coach_home"
            src_dir = root / "sources"
            src_dir.mkdir()

            _write_csv(
                src_dir / "lemma_exam.csv",
                ["年份", "月份", "级别", "试卷套次", "题型", "题号", "题目", "选项", "答案", "解析"],
                [
                    [
                        "2025",
                        "12",
                        "CET4",
                        "1",
                        "Translation",
                        "1",
                        "Cities accelerate clean energy adoption for sustainable transit.",
                        "",
                        "城市正在加速清洁能源的普及以支持可持续交通。",
                        "重点考查 accelerate 与 energy 的核心搭配。",
                    ]
                ],
            )
            summary = build_database(data_home=home, extra_sources=[src_dir], copy_to_custom=True)
            self.assertTrue(summary["fts_enabled"])

            # User supplies ONLY inflected forms ("accelerating", "energies") with zero exact-token overlap;
            # exam row only contains base lemmas ("accelerate", "energy").
            pack = build_turn_pack(
                "We are accelerating renewable energies this quarter",
                conversation_id="conv-lemma-fts",
                data_home=home,
            )
            self.assertFalse(pack["skipped"])
            self.assertIsNotNone(pack["exam_ref"])
            self.assertGreaterEqual(pack["exam_ref"]["match_count"], 2)
            self.assertIn("accelerating", pack["exam_ref"]["matched_keywords"])
            self.assertIn("energies", pack["exam_ref"]["matched_keywords"])
            lines = pack["text"].splitlines()
            self.assertEqual(len(lines), 2)
            self.assertTrue(lines[1].startswith("[CET-Ref CET4-2025.12] "))
            self.assertLessEqual(len(lines[1]), 120)


class TestCoachEngineCLI(unittest.TestCase):
    def _run_cli(self, argv: list[str]) -> tuple[int, str]:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(argv)
        return code, buf.getvalue().strip()

    def test_cli_all_subcommands(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            home = root / "coach_home"
            build_database(data_home=home)

            # 1. session-pack
            code, out = self._run_cli(
                ["session-pack", "--conversation-id", "cli-1", "--topic", "coding", "--count", "8", "--data-home", str(home), "--json"]
            )
            self.assertEqual(code, 0)
            warm_data = json.loads(out)
            self.assertEqual(len(warm_data["words"]), 8)
            self.assertLessEqual(len(warm_data["text"]), 360)

            # 2. turn
            code, out = self._run_cli(
                [
                    "turn",
                    "--text",
                    "Let us implement a compatible module and verify the workflow",
                    "--conversation-id",
                    "cli-1",
                    "--data-home",
                    str(home),
                    "--json",
                ]
            )
            self.assertEqual(code, 0)
            turn_data = json.loads(out)
            self.assertFalse(turn_data["skipped"])
            self.assertIn("implement", turn_data["used_words"])

            # 3. lookup
            code, out = self._run_cli(["lookup", "compatible", "--data-home", str(home), "--json"])
            self.assertEqual(code, 0)
            look_data = json.loads(out)
            self.assertEqual(look_data["word"], "compatible")

            # 4. import (adds new word + exam item)
            extra_dir = root / "extra"
            extra_dir.mkdir()
            _write_csv(
                extra_dir / "extra_vocab.csv",
                ["单词", "真题句频", "考频层级", "CEFR", "简明释义"],
                [["cliimportedword", "25", "高频词", "B2", "命令行导入词"]],
            )
            _write_csv(
                extra_dir / "extra_exam.csv",
                ["年份", "月份", "级别", "试卷套次", "题型", "题号", "题目", "选项", "答案", "解析"],
                [["2025", "06", "CET4", "1", "Reading", "47", "Autonomous delivery drones optimize campus parcel logistics.", "", "B", "考点：autonomous 与 optimize"]],
            )
            code, out = self._run_cli(["import", str(extra_dir), "--data-home", str(home), "--json"])
            self.assertEqual(code, 0)
            imp_data = json.loads(out)
            self.assertGreaterEqual(imp_data["exam_items"], 1)
            self.assertIsNotNone(lookup_word("cliimportedword", data_home=home))

            # 5. search-exam
            code, out = self._run_cli(
                ["search-exam", "autonomous drones logistics", "--limit", "2", "--data-home", str(home), "--json"]
            )
            self.assertEqual(code, 0)
            exam_hits = json.loads(out)
            self.assertEqual(len(exam_hits), 1)
            self.assertEqual(exam_hits[0]["year"], "2025")

            # 6. quiz
            code, out = self._run_cli(
                ["quiz", "--count", "5", "--track", "cet4-only", "--data-home", str(home), "--json"]
            )
            self.assertEqual(code, 0)
            quiz_data = json.loads(out)
            self.assertEqual(len(quiz_data["words"]), 5)
            for item in quiz_data["words"]:
                self.assertEqual(item["in_cet4"], 1)

            # 7. stats
            code, out = self._run_cli(["stats", "--data-home", str(home), "--json"])
            self.assertEqual(code, 0)
            stats_data = json.loads(out)
            self.assertGreaterEqual(stats_data["seen_words"], 8)
            self.assertGreaterEqual(stats_data["exam_items"], 1)

            # 8. config (--set with bool/int/str + --show)
            code, out = self._run_cli(
                [
                    "config",
                    "--set",
                    "min_cefr=B2",
                    "words_per_turn=5",
                    "quiet_on_pure_chinese=false",
                    "--data-home",
                    str(home),
                    "--json",
                ]
            )
            self.assertEqual(code, 0)
            cfg_data = json.loads(out)
            self.assertEqual(cfg_data["min_cefr"], "B2")
            self.assertEqual(cfg_data["words_per_turn"], 5)
            self.assertIs(cfg_data["quiet_on_pure_chinese"], False)

            code, out = self._run_cli(["config", "--show", "--data-home", str(home), "--json"])
            self.assertEqual(code, 0)
            shown = json.loads(out)
            self.assertEqual(shown["words_per_turn"], 5)

            # Plain text output sanity check
            code, plain = self._run_cli(["turn", "--text", "Let us review this concise summary", "--conversation-id", "cli-2", "--data-home", str(home)])
            self.assertEqual(code, 0)
            self.assertTrue(plain.startswith("[CET lang=zh-CN] "))

            # Error paths: missing word -> exit 1; invalid config key -> exit 2
            code_miss, miss_out = self._run_cli(["lookup", "totallymissingcetword", "--data-home", str(home), "--json"])
            self.assertEqual(code_miss, 1)
            self.assertFalse(json.loads(miss_out)["found"])

            err_buf = io.StringIO()
            with contextlib.redirect_stderr(err_buf):
                code_bad_cfg, _ = self._run_cli(["config", "--set", "unknown_option=1", "--data-home", str(home)])
            self.assertEqual(code_bad_cfg, 2)

            # Real subprocess execution verifying UTF-8 stdio reconfigure & module entrypoint
            proc = subprocess.run(
                [sys.executable, "-m", "core.coach_engine", "stats", "--data-home", str(home), "--json"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            sub_stats = json.loads(proc.stdout)
            self.assertGreaterEqual(sub_stats["total_words"], 100)


if __name__ == "__main__":
    unittest.main()
