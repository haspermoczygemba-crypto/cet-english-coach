"""SQLite content compiler for CET-4/6 English Coach.

Compiles builtin MIT starter vocabulary (`data/builtin/sample_cet.json`),
persistent custom imports (`<data_home>/custom_imports/`), and optional
`extra_sources` (CSV/JSON) into `<data_home>/cet_coach.sqlite` atomically.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import re
import shutil
import sqlite3
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Union

if __package__ in (None, ""):
    _REPO_ROOT = str(Path(__file__).resolve().parent.parent)
    if _REPO_ROOT not in sys.path:
        sys.path.insert(0, _REPO_ROOT)

from core.paths import (
    get_content_db_path,
    get_custom_imports_dir,
    get_data_home,
    get_repo_root,
)

SCHEMA_VERSION = "1"
WORD_RE = re.compile(r"^[a-z](?:[a-z-]*[a-z])?$")
CEFR_RE = re.compile(r"(?<![A-Za-z0-9])(A1|A2|B1|B2|C1|C2)(?![A-Za-z0-9])")
INT_RE = re.compile(r"\d+")
WHITESPACE_RE = re.compile(r"\s+")
PAREN_RE = re.compile(r"[（(][^（）()]*[）)]")

TIER_BONUS = {
    "high": 20.0,
    "mid": 12.0,
    "low": 5.0,
    "base": 8.0,
    "zero": -15.0,
}

CEFR_BONUS = {
    "B2": 25.0,
    "C1": 22.0,
    "B1": 16.0,
    "C2": 12.0,
    "": 6.0,
    "A2": -20.0,
    "A1": -35.0,
}

WORDLIST_INDICATOR_KEYS = {
    "gloss_zh",
    "full_gloss_zh",
    "trans",
    "meaning",
    "in_cet4",
    "in_cet6",
    "cet4_freq",
    "cet4_tier",
    "cefr",
    "usphone",
    "ukphone",
}


@dataclass
class _WordRecord:
    word: str
    in_cet4: int = 0
    in_cet6: int = 0
    cet4_freq: int = 0
    cefr: str = ""
    in_syllabus: str = ""
    usphone: str = ""
    ukphone: str = ""
    gloss_zh: str = ""
    gloss_is_curated: bool = False
    full_gloss_zh: str = ""
    saw_primary_freq: bool = False
    explicit_zero: bool = False
    label_tier: str = ""


def _clean_text(value: Any) -> str:
    if value is None:
        return ""
    return WHITESPACE_RE.sub(" ", str(value)).strip()


def _normalize_word(raw: Any) -> str:
    if raw is None:
        return ""
    candidate = str(raw).lstrip("\ufeff").strip().lower()
    if not candidate or "--" in candidate:
        return ""
    if not WORD_RE.fullmatch(candidate):
        return ""
    return candidate


def _normalize_cefr(raw: Any) -> str:
    text = _clean_text(raw).upper()
    if not text:
        return ""
    match = CEFR_RE.search(text)
    return match.group(1) if match else ""


def _parse_optional_int(raw: Any) -> Optional[int]:
    if raw is None:
        return None
    if isinstance(raw, bool):
        return int(raw)
    if isinstance(raw, int):
        return raw if raw >= 0 else None
    text = _clean_text(raw)
    if not text:
        return None
    match = INT_RE.search(text)
    if not match:
        return None
    return int(match.group(0))


def _parse_flag(raw: Any) -> int:
    if isinstance(raw, bool):
        return 1 if raw else 0
    if isinstance(raw, (int, float)):
        return 1 if raw else 0
    text = _clean_text(raw).lower()
    if text in {"1", "true", "yes", "y", "是"}:
        return 1
    return 0


def _parse_tier_label(raw: Any) -> str:
    text = _clean_text(raw)
    if not text:
        return ""
    lower = text.lower()
    if "零" in text or "zero" in lower:
        return "zero"
    if "高" in text or "high" in lower:
        return "high"
    if "中" in text or "mid" in lower:
        return "mid"
    if "低" in text or "low" in lower:
        return "low"
    if "base" in lower:
        return "base"
    return ""


def _make_concise_gloss(raw: str, max_len: int = 40) -> str:
    text = _clean_text(raw).strip(" ；;，,、/|")
    if not text:
        return ""
    if len(text) <= max_len:
        return text

    no_parens = _clean_text(PAREN_RE.sub("", text)).strip(" ；;，,、/|")
    if no_parens and len(no_parens) <= max_len:
        return no_parens
    working = no_parens if no_parens else text

    major_parts = [p.strip(" ；;，,、/|") for p in re.split(r"[；;|\n]+", working) if p.strip(" ；;，,、/|")]
    if len(major_parts) > 1:
        acc: list[str] = []
        for part in major_parts:
            candidate = "；".join(acc + [part])
            if len(candidate) <= max_len:
                acc.append(part)
            else:
                break
        if acc:
            return "；".join(acc)

    first_clause = major_parts[0] if major_parts else working
    minor_parts = [p.strip(" ；;，,、/|") for p in re.split(r"[，,、/]+", first_clause) if p.strip(" ；;，,、/|")]
    if len(minor_parts) > 1:
        acc = []
        for part in minor_parts:
            candidate = "，".join(acc + [part])
            if len(candidate) <= max_len:
                acc.append(part)
            else:
                break
        if acc:
            return "，".join(acc)

    limit = max_len - 1
    if " " in first_clause:
        cut = first_clause.rfind(" ", 0, limit + 1)
        if cut >= max_len // 2:
            trimmed = first_clause[:cut].rstrip(" ；;，,、/.。-(")
            if trimmed:
                return trimmed + "…"
    trimmed = first_clause[:limit].rstrip(" ；;，,、/.。-(")
    return (trimmed + "…") if trimmed else first_clause[:max_len]


def _make_short_snippet(prompt: str, analysis: str, max_len: int = 80) -> str:
    text = _clean_text(prompt) or _clean_text(analysis)
    if not text:
        return ""
    if len(text) <= max_len:
        return text

    limit = max_len - 1
    for sep in ("。", "！", "？", ". ", "；", "; ", "，", ", "):
        idx = text.rfind(sep, max_len // 2, limit + 1)
        if idx != -1:
            end_pos = idx + (1 if sep in {"。", "！", "？"} else 0)
            candidate = text[:end_pos].rstrip(" ；;，,、/.。-(")
            if candidate and len(candidate) + 1 <= max_len:
                return candidate + ("…" if sep not in {"。", "！", "？"} else "")

    if " " in text:
        cut = text.rfind(" ", 0, limit + 1)
        if cut >= max_len // 2:
            trimmed = text[:cut].rstrip(" ；;，,、/.。-(")
            if trimmed:
                return trimmed + "…"

    trimmed = text[:limit].rstrip(" ；;，,、/.。-(")
    return (trimmed + "…") if trimmed else text[:max_len]


def detect_csv_kind(headers: list[str]) -> str:
    """Classify a CSV header row into one of the 4 supported schemas or `'unknown'`."""
    cleaned = [h.lstrip("\ufeff").strip() for h in headers if isinstance(h, str) and h.lstrip("\ufeff").strip()]
    if not cleaned:
        return "unknown"

    hs = set(cleaned)
    lower_hs = {h.lower() for h in cleaned}

    if (
        {"类别", "考点", "具体内容"}.issubset(hs)
        or {"类别", "标题", "内容"}.issubset(hs)
        or {"category", "title", "content"}.issubset(lower_hs)
    ):
        return "exam_points"

    if (
        ("题目" in hs and any(k in hs for k in ("题型", "解析", "答案")))
        or ("prompt" in lower_hs and any(k in lower_hs for k in ("qtype", "analysis", "answer")))
    ):
        return "exam_items"

    if "单词" in hs and any(k in hs for k in ("真题句频", "考频层级", "四级真题词频", "频次分级")):
        return "cet_freq"

    if "单词" in hs and any(k in hs for k in ("出现次数", "覆盖试卷数")) and "考频层级" not in hs:
        return "cet_freq_secondary"

    if "单词" in hs and "简明释义" in hs:
        return "cet_freq"

    if "word" in lower_hs and any(k in lower_hs for k in ("cet4_freq", "cet4_tier", "gloss_zh")):
        return "cet_freq"

    return "unknown"


def _row_get(row: dict[str, str], keys: tuple[str, ...]) -> str:
    for key in keys:
        val = row.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()
    lower_map = {k.lower(): v for k, v in row.items()}
    for key in keys:
        val = lower_map.get(key.lower())
        if val is not None and str(val).strip():
            return str(val).strip()
    return ""


def _read_csv_file(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.reader(fh)
            raw_headers = next(reader, None)
            if not raw_headers:
                return [], []
            headers = [h.lstrip("\ufeff").strip() for h in raw_headers]
            rows: list[dict[str, str]] = []
            for raw_row in reader:
                if not any(cell.strip() for cell in raw_row):
                    continue
                row_dict: dict[str, str] = {}
                for idx, header in enumerate(headers):
                    if not header:
                        continue
                    cell = raw_row[idx] if idx < len(raw_row) else ""
                    if header not in row_dict or (not row_dict[header].strip() and cell.strip()):
                        row_dict[header] = cell
                rows.append(row_dict)
            return headers, rows
    except (OSError, UnicodeDecodeError, csv.Error):
        return [], []


def _infer_tracks_from_filename(path: Path) -> tuple[int, int]:
    name = path.name.lower()
    has_cet6 = any(tok in name for tok in ("cet6", "cet-6", "cet_6", "六级"))
    has_cet4 = any(tok in name for tok in ("cet4", "cet-4", "cet_4", "四级"))
    if has_cet4 and has_cet6:
        return 1, 1
    if has_cet6:
        return 0, 1
    if has_cet4:
        return 1, 0
    return 1, 0


def _parse_json_wordlist(path: Path) -> Optional[list[dict[str, Any]]]:
    try:
        with path.open("r", encoding="utf-8-sig") as fh:
            data = json.load(fh)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None

    if not isinstance(data, list) or not data:
        return None

    valid_entries: list[dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        if "word" not in item and "name" not in item:
            continue
        if not any(k in item for k in WORDLIST_INDICATOR_KEYS):
            continue
        word = _normalize_word(item.get("word") if "word" in item else item.get("name"))
        if not word:
            continue
        valid_entries.append(item)

    return valid_entries if valid_entries else None


def _load_stopwords(repo_root: Path) -> set[str]:
    stop_path = repo_root / "data" / "builtin" / "cefr_stopwords.json"
    if not stop_path.is_file():
        return set()
    try:
        with stop_path.open("r", encoding="utf-8-sig") as fh:
            raw = json.load(fh)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return set()
    if not isinstance(raw, list):
        return set()
    result: set[str] = set()
    for item in raw:
        w = _normalize_word(item)
        if w:
            result.add(w)
    return result


def _merge_gloss(
    rec: _WordRecord,
    incoming_concise: str,
    incoming_full: str,
    curated: bool,
) -> None:
    full_clean = _clean_text(incoming_full) or _clean_text(incoming_concise)
    if full_clean and len(full_clean) > len(rec.full_gloss_zh):
        rec.full_gloss_zh = full_clean

    concise_source = _clean_text(incoming_concise) or full_clean
    concise_clean = _make_concise_gloss(concise_source) if concise_source else ""
    if not concise_clean:
        return
    if not rec.gloss_zh:
        rec.gloss_zh = concise_clean
        rec.gloss_is_curated = curated
    elif curated and not rec.gloss_is_curated:
        rec.gloss_zh = concise_clean
        rec.gloss_is_curated = True


def _merge_json_entries(
    words: dict[str, _WordRecord],
    entries: list[dict[str, Any]],
    source_path: Path,
    is_builtin: bool,
) -> None:
    default_cet4, default_cet6 = _infer_tracks_from_filename(source_path)

    for entry in entries:
        word = _normalize_word(entry.get("word") if "word" in entry else entry.get("name"))
        if not word:
            continue

        rec = words.get(word)
        if rec is None:
            rec = _WordRecord(word=word)
            words[word] = rec

        if "in_cet4" in entry or "in_cet6" in entry:
            in_cet4 = _parse_flag(entry.get("in_cet4", 0))
            in_cet6 = _parse_flag(entry.get("in_cet6", 0))
        else:
            in_cet4, in_cet6 = default_cet4, default_cet6

        if in_cet4:
            rec.in_cet4 = 1
        if in_cet6:
            rec.in_cet6 = 1

        parsed_freq = _parse_optional_int(entry.get("cet4_freq"))
        if parsed_freq is not None and parsed_freq > rec.cet4_freq:
            rec.cet4_freq = parsed_freq

        tier_label = _parse_tier_label(entry.get("cet4_tier"))
        if tier_label == "zero":
            rec.explicit_zero = True
        elif tier_label and not rec.label_tier and is_builtin and parsed_freq is None:
            rec.label_tier = tier_label

        cefr = _normalize_cefr(entry.get("cefr"))
        if cefr and not rec.cefr:
            rec.cefr = cefr

        in_syllabus = _clean_text(entry.get("in_syllabus"))
        if in_syllabus and not rec.in_syllabus:
            rec.in_syllabus = in_syllabus

        usphone = _clean_text(entry.get("usphone"))
        ukphone = _clean_text(entry.get("ukphone"))
        if usphone and not rec.usphone:
            rec.usphone = usphone
        if ukphone and not rec.ukphone:
            rec.ukphone = ukphone

        if "trans" in entry:
            raw_trans = entry.get("trans")
            if isinstance(raw_trans, list):
                joined = "；".join(_clean_text(t) for t in raw_trans if _clean_text(t))
            else:
                joined = _clean_text(raw_trans)
            _merge_gloss(rec, "", joined, curated=False)
        else:
            concise = _clean_text(entry.get("gloss_zh"))
            full = _clean_text(entry.get("full_gloss_zh")) or _clean_text(entry.get("meaning"))
            _merge_gloss(rec, concise, full, curated=bool(concise))


def _merge_csv_freq_rows(
    words: dict[str, _WordRecord],
    rows: list[dict[str, str]],
    source_path: Path,
    is_primary: bool,
) -> None:
    default_cet4, default_cet6 = _infer_tracks_from_filename(source_path)

    for row in rows:
        word = _normalize_word(_row_get(row, ("单词", "词汇", "word", "name")))
        if not word:
            continue

        rec = words.get(word)
        if rec is None:
            rec = _WordRecord(word=word)
            words[word] = rec

        if is_primary:
            freq_raw = _row_get(row, ("真题句频", "四级真题词频", "cet4_freq", "出现次数", "词频", "频次", "freq"))
        else:
            freq_raw = _row_get(row, ("出现次数", "真题句频", "四级真题词频", "cet4_freq", "词频", "频次", "freq"))

        parsed_freq = _parse_optional_int(freq_raw)
        if parsed_freq is not None:
            if parsed_freq > rec.cet4_freq:
                rec.cet4_freq = parsed_freq
            if is_primary:
                rec.saw_primary_freq = True

        raw_tier = _row_get(row, ("考频层级", "频次分级", "考频等级", "层级", "cet4_tier", "tier"))
        tier_label = _parse_tier_label(raw_tier)
        if tier_label == "zero":
            rec.explicit_zero = True
        elif tier_label and is_primary and parsed_freq is None and not rec.label_tier:
            rec.label_tier = tier_label

        in_syllabus = _row_get(row, ("是否考纲", "考纲归属", "考纲", "大纲", "是否在考纲", "大纲要求", "in_syllabus"))
        if not in_syllabus and "超纲" in raw_tier:
            in_syllabus = "超纲"
        if in_syllabus:
            if is_primary or not rec.in_syllabus:
                rec.in_syllabus = in_syllabus

        cefr = _normalize_cefr(_row_get(row, ("CEFR", "cefr", "CEFR等级", "欧标等级", "欧标")))
        if cefr:
            if is_primary or not rec.cefr:
                rec.cefr = cefr

        usphone = _row_get(row, ("usphone", "美音", "US"))
        ukphone = _row_get(row, ("ukphone", "英音", "UK"))
        if usphone and not rec.usphone:
            rec.usphone = usphone
        if ukphone and not rec.ukphone:
            rec.ukphone = ukphone

        explicit_c4 = _row_get(row, ("in_cet4", "是否四级"))
        explicit_c6 = _row_get(row, ("in_cet6", "是否六级"))
        is_out_of_syllabus = (
            "超纲" in rec.in_syllabus
            or rec.in_syllabus.lower() in {"no", "false", "0"}
            or rec.in_syllabus == "否"
            or "out" in rec.in_syllabus.lower()
        )

        if explicit_c4 or explicit_c6:
            if explicit_c4 and _parse_flag(explicit_c4):
                rec.in_cet4 = 1
            if explicit_c6 and _parse_flag(explicit_c6):
                rec.in_cet6 = 1
        elif is_out_of_syllabus:
            if rec.cet4_freq >= 8:
                rec.in_cet4 = 1
        else:
            if default_cet6 and not default_cet4:
                rec.in_cet6 = 1
            else:
                rec.in_cet4 = 1

        # Guarantee high-frequency out-of-syllabus real-exam words (freq >= 8) stay in CET-4.
        if is_out_of_syllabus and rec.cet4_freq >= 8:
            rec.in_cet4 = 1

        concise_gloss = _row_get(row, ("简明释义", "gloss_zh", "核心释义", "释义", "中文释义", "meaning"))
        full_gloss = _row_get(row, ("完整释义", "详细释义", "full_gloss_zh", "释义", "简明释义", "中文释义", "meaning"))
        pos = _row_get(row, ("词性", "pos"))
        if pos and full_gloss and not full_gloss.lower().startswith(pos.lower()):
            full_gloss = f"{pos} {full_gloss}"
        _merge_gloss(rec, concise_gloss, full_gloss, curated=bool(concise_gloss))


def _derive_cet4_tier(rec: _WordRecord) -> str:
    if rec.cet4_freq >= 15:
        return "high"
    if rec.cet4_freq >= 10:
        return "mid"
    if rec.cet4_freq >= 1:
        return "low"
    if rec.explicit_zero or rec.saw_primary_freq:
        return "zero"
    if rec.label_tier in {"high", "mid", "low", "zero"}:
        return rec.label_tier
    return "base"


def _compute_priority_score(
    rec: _WordRecord,
    tier: str,
    is_stopword: int,
    has_gloss: Optional[bool] = None,
) -> float:
    if has_gloss is None:
        has_gloss = bool(_make_concise_gloss(rec.gloss_zh or rec.full_gloss_zh))
    score = math.log1p(max(rec.cet4_freq, 0)) * 10.0
    score += TIER_BONUS.get(tier, 0.0)
    score += CEFR_BONUS.get(rec.cefr, 0.0)
    if rec.in_cet4:
        score += 5.0
    if rec.in_cet6:
        score += 2.0
    if is_stopword:
        score -= 80.0
    if not has_gloss:
        score -= 150.0
    return round(score, 2)


def _merge_exam_points(
    points: dict[tuple[str, str, str], dict[str, str]],
    rows: list[dict[str, str]],
) -> None:
    for row in rows:
        category = _clean_text(_row_get(row, ("类别", "分类", "模块", "category")))
        title = _clean_text(_row_get(row, ("考点", "标题", "知识点", "名称", "title")))
        content = _clean_text(_row_get(row, ("具体内容", "内容", "说明", "详情", "content")))
        quant_note = _clean_text(_row_get(row, ("量化说明", "量化", "考频", "频次说明", "权重", "备注", "quant_note")))
        source = _clean_text(_row_get(row, ("来源", "出处", "真题来源", "source")))

        if not (category or title or content):
            continue

        key = (category, title, content)
        existing = points.get(key)
        if existing is None:
            points[key] = {
                "category": category,
                "title": title,
                "content": content,
                "quant_note": quant_note,
                "source": source,
            }
        else:
            if quant_note and len(quant_note) > len(existing["quant_note"]):
                existing["quant_note"] = quant_note
            if source and len(source) > len(existing["source"]):
                existing["source"] = source


def _merge_exam_items(
    items: dict[tuple[str, ...], dict[str, str]],
    rows: list[dict[str, str]],
) -> None:
    for row in rows:
        year = _clean_text(_row_get(row, ("年份", "year")))
        month = _clean_text(_row_get(row, ("月份", "month")))
        level = _clean_text(_row_get(row, ("级别", "等级", "level")))
        paper = _clean_text(_row_get(row, ("试卷套次", "套次", "试卷", "卷次", "paper")))
        qtype = _clean_text(_row_get(row, ("题型", "类型", "qtype")))
        qnum = _clean_text(_row_get(row, ("题号", "编号", "序号", "qnum")))
        prompt = _clean_text(_row_get(row, ("题目", "题干", "内容", "prompt")))
        options = _clean_text(_row_get(row, ("选项", "options")))
        answer = _clean_text(_row_get(row, ("答案", "参考答案", "answer")))
        analysis = _clean_text(_row_get(row, ("解析", "详解", "考点解析", "analysis")))

        if not (prompt or answer or analysis):
            continue

        if any((year, month, paper, qnum)):
            key: tuple[str, ...] = (year, month, level, paper, qtype, qnum)
        else:
            key = ("__prompt__", level, qtype, prompt)

        existing = items.get(key)
        if existing is None:
            items[key] = {
                "year": year,
                "month": month,
                "level": level,
                "paper": paper,
                "qtype": qtype,
                "qnum": qnum,
                "prompt": prompt,
                "options": options,
                "answer": answer,
                "analysis": analysis,
            }
        else:
            for field, val in (
                ("prompt", prompt),
                ("options", options),
                ("answer", answer),
                ("analysis", analysis),
            ):
                if val and len(val) > len(existing[field]):
                    existing[field] = val


def _collect_candidate_files(source: Path) -> list[Path]:
    if not source.exists():
        raise FileNotFoundError(f"Import source not found: {source}")
    if source.is_file():
        if source.suffix.lower() in {".csv", ".json"}:
            return [source]
        return []
    found: list[Path] = []
    for path in source.rglob("*"):
        if not path.is_file():
            continue
        if path.name.startswith("."):
            continue
        if path.suffix.lower() in {".csv", ".json"}:
            found.append(path)
    found.sort(key=lambda p: p.relative_to(source).as_posix().lower())
    return found


def _is_within_dir(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _is_valid_import_file(path: Path) -> bool:
    suffix = path.suffix.lower()
    if suffix == ".json":
        return _parse_json_wordlist(path) is not None
    if suffix == ".csv":
        headers, _ = _read_csv_file(path)
        return detect_csv_kind(headers) != "unknown"
    return False


def _copy_valid_sources(extra_files: list[Path], custom_dir: Path) -> list[Path]:
    copied: list[Path] = []
    written_dests: set[Path] = set()
    for src in extra_files:
        if not _is_valid_import_file(src):
            continue
        if custom_dir.exists() and _is_within_dir(src, custom_dir):
            written_dests.add(src.resolve())
            copied.append(src)
            continue

        custom_dir.mkdir(parents=True, exist_ok=True)
        dest = custom_dir / src.name
        if dest.resolve() in written_dests:
            idx = 2
            while True:
                candidate = custom_dir / f"{src.stem}__{idx}{src.suffix}"
                if candidate.resolve() not in written_dests:
                    dest = candidate
                    break
                idx += 1
        shutil.copy2(src, dest)
        written_dests.add(dest.resolve())
        copied.append(dest)
    return copied


def _build_fts_indexes(conn: sqlite3.Connection) -> bool:
    try:
        conn.execute("CREATE VIRTUAL TABLE words_fts USING fts5(word, gloss_zh, full_gloss_zh)")
        conn.execute(
            "INSERT INTO words_fts (word, gloss_zh, full_gloss_zh) "
            "SELECT word, gloss_zh, full_gloss_zh FROM words"
        )
        conn.execute(
            "CREATE VIRTUAL TABLE exam_items_fts USING fts5(item_id UNINDEXED, prompt, analysis, qtype, level)"
        )
        conn.execute(
            "INSERT INTO exam_items_fts (item_id, prompt, analysis, qtype, level) "
            "SELECT id, prompt, analysis, qtype, level FROM exam_items"
        )
        return True
    except sqlite3.OperationalError:
        conn.execute("DROP TABLE IF EXISTS words_fts")
        conn.execute("DROP TABLE IF EXISTS exam_items_fts")
        return False


def build_database(
    data_home: Optional[Union[str, Path]] = None,
    extra_sources: Optional[list[Union[str, Path]]] = None,
    copy_to_custom: bool = False,
) -> dict[str, Any]:
    """Compile builtin and custom CET-4/6 datasets into `cet_coach.sqlite` atomically."""
    repo_root = get_repo_root()
    resolved_home = get_data_home(override=data_home)
    db_path = get_content_db_path(resolved_home)
    custom_dir = get_custom_imports_dir(resolved_home)

    extra_files: list[Path] = []
    if extra_sources:
        for raw_src in extra_sources:
            src_path = Path(raw_src).expanduser()
            extra_files.extend(_collect_candidate_files(src_path))

    if copy_to_custom and extra_files:
        _copy_valid_sources(extra_files, custom_dir)

    discovered: list[Path] = []
    seen_resolved: set[Path] = set()

    if custom_dir.is_dir():
        for path in _collect_candidate_files(custom_dir):
            rp = path.resolve()
            if rp not in seen_resolved:
                seen_resolved.add(rp)
                discovered.append(path)

    if not copy_to_custom:
        for path in extra_files:
            rp = path.resolve()
            if rp not in seen_resolved:
                seen_resolved.add(rp)
                discovered.append(path)

    json_wordlists: list[tuple[Path, list[dict[str, Any]]]] = []
    csv_primary: list[tuple[Path, list[dict[str, str]]]] = []
    csv_secondary: list[tuple[Path, list[dict[str, str]]]] = []
    csv_points: list[tuple[Path, list[dict[str, str]]]] = []
    csv_items: list[tuple[Path, list[dict[str, str]]]] = []

    for path in discovered:
        suffix = path.suffix.lower()
        if suffix == ".json":
            entries = _parse_json_wordlist(path)
            if entries:
                json_wordlists.append((path, entries))
        elif suffix == ".csv":
            headers, rows = _read_csv_file(path)
            kind = detect_csv_kind(headers)
            if kind == "cet_freq":
                csv_primary.append((path, rows))
            elif kind == "cet_freq_secondary":
                csv_secondary.append((path, rows))
            elif kind == "exam_points":
                csv_points.append((path, rows))
            elif kind == "exam_items":
                csv_items.append((path, rows))

    sort_key = lambda item: (item[0].name.lower(), str(item[0]).lower())
    json_wordlists.sort(key=sort_key)
    csv_primary.sort(key=sort_key)
    csv_secondary.sort(key=sort_key)
    csv_points.sort(key=sort_key)
    csv_items.sort(key=sort_key)

    stopwords = _load_stopwords(repo_root)
    words: dict[str, _WordRecord] = {}
    exam_points: dict[tuple[str, str, str], dict[str, str]] = {}
    exam_items: dict[tuple[str, ...], dict[str, str]] = {}

    # 1. Builtin sample_cet.json
    builtin_sample = repo_root / "data" / "builtin" / "sample_cet.json"
    if builtin_sample.is_file():
        builtin_entries = _parse_json_wordlist(builtin_sample)
        if builtin_entries:
            _merge_json_entries(words, builtin_entries, builtin_sample, is_builtin=True)

    # 2. Custom JSON wordlists
    for path, entries in json_wordlists:
        _merge_json_entries(words, entries, path, is_builtin=False)

    # 3. Primary cet_freq CSVs
    for path, rows in csv_primary:
        _merge_csv_freq_rows(words, rows, path, is_primary=True)

    # 4. Secondary cet_freq_secondary CSVs
    for path, rows in csv_secondary:
        _merge_csv_freq_rows(words, rows, path, is_primary=False)

    # 5. Exam points CSVs
    for _, rows in csv_points:
        _merge_exam_points(exam_points, rows)

    # 6. Exam items CSVs
    for _, rows in csv_items:
        _merge_exam_items(exam_items, rows)

    db_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".cet_coach.", suffix=".sqlite.tmp", dir=str(db_path.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)

    high_freq_words = 0
    fts_enabled = False
    conn: Optional[sqlite3.Connection] = None
    try:
        conn = sqlite3.connect(str(tmp_path))
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.execute("PRAGMA synchronous=OFF")

        conn.executescript(
            """
            CREATE TABLE meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE words (
                word TEXT PRIMARY KEY,
                in_cet4 INTEGER NOT NULL DEFAULT 0,
                in_cet6 INTEGER NOT NULL DEFAULT 0,
                cet4_freq INTEGER NOT NULL DEFAULT 0,
                cet4_tier TEXT NOT NULL DEFAULT 'base',
                cefr TEXT NOT NULL DEFAULT '',
                in_syllabus TEXT NOT NULL DEFAULT '',
                usphone TEXT NOT NULL DEFAULT '',
                ukphone TEXT NOT NULL DEFAULT '',
                gloss_zh TEXT NOT NULL,
                full_gloss_zh TEXT NOT NULL DEFAULT '',
                priority_score REAL NOT NULL,
                is_stopword INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE exam_points (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                category TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL DEFAULT '',
                content TEXT NOT NULL DEFAULT '',
                quant_note TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT ''
            );

            CREATE TABLE exam_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                year TEXT NOT NULL DEFAULT '',
                month TEXT NOT NULL DEFAULT '',
                level TEXT NOT NULL DEFAULT '',
                paper TEXT NOT NULL DEFAULT '',
                qtype TEXT NOT NULL DEFAULT '',
                qnum TEXT NOT NULL DEFAULT '',
                prompt TEXT NOT NULL DEFAULT '',
                options TEXT NOT NULL DEFAULT '',
                answer TEXT NOT NULL DEFAULT '',
                analysis TEXT NOT NULL DEFAULT '',
                short_snippet TEXT NOT NULL DEFAULT ''
            );
            """
        )

        word_rows: list[tuple[Any, ...]] = []
        for word_key in sorted(words):
            rec = words[word_key]
            tier = _derive_cet4_tier(rec)
            if tier == "high":
                high_freq_words += 1
            is_stop = 1 if rec.word in stopwords else 0
            gloss_zh = _make_concise_gloss(rec.gloss_zh or rec.full_gloss_zh)
            full_gloss_zh = rec.full_gloss_zh or gloss_zh
            priority = _compute_priority_score(rec, tier, is_stop, has_gloss=bool(gloss_zh))
            word_rows.append(
                (
                    rec.word,
                    rec.in_cet4,
                    rec.in_cet6,
                    rec.cet4_freq,
                    tier,
                    rec.cefr,
                    rec.in_syllabus,
                    rec.usphone,
                    rec.ukphone,
                    gloss_zh,
                    full_gloss_zh,
                    priority,
                    is_stop,
                )
            )

        conn.executemany(
            """
            INSERT INTO words (
                word, in_cet4, in_cet6, cet4_freq, cet4_tier, cefr,
                in_syllabus, usphone, ukphone, gloss_zh, full_gloss_zh,
                priority_score, is_stopword
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            word_rows,
        )

        conn.executemany(
            """
            INSERT INTO exam_points (category, title, content, quant_note, source)
            VALUES (?, ?, ?, ?, ?)
            """,
            [
                (
                    pt["category"],
                    pt["title"],
                    pt["content"],
                    pt["quant_note"],
                    pt["source"],
                )
                for pt in exam_points.values()
            ],
        )

        conn.executemany(
            """
            INSERT INTO exam_items (
                year, month, level, paper, qtype, qnum,
                prompt, options, answer, analysis, short_snippet
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    it["year"],
                    it["month"],
                    it["level"],
                    it["paper"],
                    it["qtype"],
                    it["qnum"],
                    it["prompt"],
                    it["options"],
                    it["answer"],
                    it["analysis"],
                    _make_short_snippet(it["prompt"], it["analysis"]),
                )
                for it in exam_items.values()
            ],
        )

        conn.execute("CREATE INDEX idx_words_priority ON words(is_stopword, cet4_tier, priority_score DESC)")
        conn.execute("CREATE INDEX idx_words_tracks ON words(in_cet4, in_cet6, cefr, priority_score DESC)")
        conn.execute("CREATE INDEX idx_exam_items_level_qtype ON exam_items(level, qtype, year)")

        fts_enabled = _build_fts_indexes(conn)

        built_at = datetime.now(timezone.utc).isoformat()
        conn.executemany(
            "INSERT INTO meta (key, value) VALUES (?, ?)",
            [
                ("fts_enabled", "1" if fts_enabled else "0"),
                ("built_at", built_at),
                ("schema_version", SCHEMA_VERSION),
            ],
        )
        conn.commit()
        conn.close()
        conn = None

        os.replace(tmp_path, db_path)
    except Exception:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise

    return {
        "words": len(words),
        "high_freq_words": high_freq_words,
        "exam_points": len(exam_points),
        "exam_items": len(exam_items),
        "fts_enabled": fts_enabled,
        "db_path": str(db_path),
    }


def _reconfigure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def main(argv: Optional[list[str]] = None) -> int:
    _reconfigure_utf8_stdio()
    parser = argparse.ArgumentParser(
        description="Compile CET-4/6 starter and custom CSV/JSON datasets into cet_coach.sqlite."
    )
    parser.add_argument(
        "--data-home",
        default=None,
        help="Override persistent data directory (defaults to CET_COACH_HOME or ~/.cet-english-coach).",
    )
    parser.add_argument(
        "--import",
        action="append",
        dest="imports",
        default=[],
        metavar="PATH",
        help="CSV/JSON file or directory to import (repeatable).",
    )
    parser.add_argument(
        "--copy-imports",
        action="store_true",
        help="Copy valid imported CSV/JSON files into <data_home>/custom_imports/.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit build summary as JSON.",
    )
    args = parser.parse_args(argv)

    summary = build_database(
        data_home=args.data_home,
        extra_sources=args.imports or None,
        copy_to_custom=args.copy_imports,
    )
    if args.as_json:
        print(json.dumps(summary, ensure_ascii=False))
    else:
        print(
            f"Built {summary['db_path']}: words={summary['words']} "
            f"(high_freq={summary['high_freq_words']}), "
            f"exam_points={summary['exam_points']}, "
            f"exam_items={summary['exam_items']}, "
            f"fts={summary['fts_enabled']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
