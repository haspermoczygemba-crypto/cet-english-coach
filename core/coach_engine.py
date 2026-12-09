"""Deterministic CET-4/6 coach engine, Leitner spaced repetition, and CLI.

Zero external dependencies (Python 3.9+ stdlib only). Reads compiled content
from `<data_home>/cet_coach.sqlite` and persists user Leitner SRS progress and
conversation state in `<data_home>/progress.sqlite`.
"""

from __future__ import annotations

import argparse
import contextlib
import functools
import json
import re
import sqlite3
import sys
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional, Union

if __package__ in (None, ""):
    _REPO_ROOT = str(Path(__file__).resolve().parent.parent)
    if _REPO_ROOT not in sys.path:
        sys.path.insert(0, _REPO_ROOT)

from core.build_db import build_database
from core.paths import (
    get_content_db_path,
    get_data_home,
    get_progress_db_path,
    get_repo_root,
    load_config,
    save_config,
)

LEITNER_INTERVALS_DAYS: tuple[int, ...] = (0, 1, 3, 7, 14, 30)
RECENT_WORDS_WINDOW = 25
TURN_WORD_LINE_MAX_CHARS = 220
EXAM_REF_LINE_MAX_CHARS = 120
WARMUP_LINE_MAX_CHARS = 360

CEFR_RANK: dict[str, int] = {
    "A1": 1,
    "A2": 2,
    "B1": 3,
    "B2": 4,
    "C1": 5,
    "C2": 6,
}

VALID_EXAM_TRACKS = frozenset({"cet4-first", "cet4-only", "cet6-only", "cet4+6"})

TOPIC_MATCH_BONUS = 30.0
GLOSS_MATCH_BONUS = 16.0
DUE_REVIEW_BONUS = 26.0
UNSEEN_DUE_NUDGE = 4.0

FENCED_CODE_RE = re.compile(r"(```[\s\S]*?```|~~~[\s\S]*?~~~)")
UNCLOSED_FENCE_RE = re.compile(r"(```|~~~)[\s\S]*$")
INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
URL_RE = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)
WHITESPACE_RE = re.compile(r"\s+")
EN_WORD_RE = re.compile(r"[A-Za-z]{2,}(?:-[A-Za-z]{2,})*")
CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")
POS_PREFIX_RE = re.compile(
    r"^(?:(?:vt|vi|v|n|adj|adv|prep|conj|pron|num|int|art|aux|a)\.\s*(?:/\s*(?:vt|vi|v|n|adj|adv|prep|conj|pron|num|int|art|aux|a)\.\s*)*)+",
    re.IGNORECASE,
)
PAREN_RE = re.compile(r"[（(][^（）()]*[）)]")
GLOSS_SPLIT_RE = re.compile(r"[；;，,/、]+")

STACK_TRACE_LINE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^\s*Traceback\s+\(most recent call last\):"),
    re.compile(r'^\s*File\s+"[^"]+",\s+line\s+\d+'),
    re.compile(r"^\s+at\s+[\w.$<>:/\\-]+\s*\(.*:\d+"),
    re.compile(
        r"^\s*(?:[A-Z]\w*(?:Error|Exception|Warning)|"
        r"SyntaxError|TypeError|ValueError|RuntimeError|AttributeError|"
        r"KeyError|IndexError|OSError|ImportError|ModuleNotFoundError|"
        r"ZeroDivisionError|AssertionError|FileNotFoundError):\s*"
    ),
    re.compile(
        r"^\s*(?:"
        r"def\s+\w+\s*\(|"
        r"class\s+\w+\s*(?:\([^)]*\))?\s*[:{]|"
        r"import\s+[\w.]+(?:\s+as\s+\w+)?\s*;?\s*$|"
        r"from\s+[\w.]+\s+import\s+[\w.*]+(?:\s+as\s+\w+)?(?:\s*,\s*[\w.*]+)*\s*$|"
        r"function\s+\w+\s*\(|"
        r"const\s+\w+\s*=|let\s+\w+\s*=|var\s+\w+\s*=|"
        r"return\s+[^.!?\n]*[;()\[\]{}=]|"
        r"return\s+[\w.]+\s*$|"
        r"(?:public|private)\s+(?:static|final|abstract|async|class|interface|enum|struct|void|int|str|bool|def|function)\b|"
        r"#include\s*[<\"])"
    ),
)
INDENTED_CODE_PUNCT_RE = re.compile(r"[(){}\[\];=]|->|::|=>|\.\w+\(")

PAUSE_PHRASES_ZH: tuple[str, ...] = (
    "暂停四六级",
    "切回纯中文",
    "先用中文",
    "关闭四六级",
    "暂停英语陪练",
    "关闭英语陪练",
    "停止四六级",
    "先纯中文",
)
PAUSE_PATTERNS_EN: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bpause\s+cet\b", re.IGNORECASE),
    re.compile(r"\bstop\s+cet\b", re.IGNORECASE),
    re.compile(r"\bdisable\s+cet\b", re.IGNORECASE),
    re.compile(r"\bmute\s+cet\b", re.IGNORECASE),
    re.compile(r"\bpause\s+english\s+coach\b", re.IGNORECASE),
)

RESUME_PHRASES_ZH: tuple[str, ...] = (
    "恢复四六级",
    "继续英语陪练",
    "开启四六级",
    "打开四六级",
    "继续四六级",
    "恢复英语陪练",
    "重新开启四六级",
)
RESUME_PATTERNS_EN: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bresume\s+cet\b", re.IGNORECASE),
    re.compile(r"\benable\s+cet\b", re.IGNORECASE),
    re.compile(r"\bstart\s+cet\b", re.IGNORECASE),
    re.compile(r"\bunpause\s+cet\b", re.IGNORECASE),
    re.compile(r"\bresume\s+english\s+coach\b", re.IGNORECASE),
)

BASIC_EN_STOPWORDS: frozenset[str] = frozenset(
    {
        "about", "above", "across", "actually", "after", "again", "against", "all",
        "almost", "along", "already", "also", "although", "always", "am", "among",
        "an", "and", "another", "any", "anyone", "anything", "are", "around", "as",
        "at", "be", "because", "been", "before", "behind", "being", "below",
        "beside", "between", "beyond", "both", "but", "by", "can", "could", "did",
        "do", "does", "doing", "done", "down", "during", "each", "either", "every",
        "everyone", "everything", "few", "for", "from", "further", "get", "got",
        "had", "has", "have", "having", "he", "hello", "her", "here", "hers",
        "herself", "hey", "hi", "him", "himself", "his", "how", "however", "if",
        "in", "inside", "into", "is", "it", "its", "itself", "just", "let", "like",
        "make", "many", "may", "maybe", "me", "might", "more", "most", "much",
        "must", "my", "myself", "need", "neither", "never", "no", "nobody", "nor",
        "not", "nothing", "now", "of", "off", "often", "ok", "okay", "on", "once",
        "one", "only", "onto", "or", "other", "others", "our", "ours", "out",
        "outside", "over", "own", "perhaps", "please", "really", "same", "see",
        "she", "should", "since", "so", "some", "someone", "something", "sometimes",
        "still", "such", "than", "thank", "thanks", "that", "the", "their",
        "theirs", "them", "then", "there", "these", "they", "this", "those",
        "though", "through", "to", "today", "tomorrow", "too", "toward", "towards",
        "two", "under", "unless", "until", "up", "upon", "us", "use", "using",
        "usually", "very", "want", "was", "way", "we", "well", "were", "what",
        "when", "where", "whether", "which", "while", "who", "whom", "whose",
        "why", "will", "with", "within", "without", "would", "yeah", "yes",
        "yesterday", "yet", "you", "your", "yours",
    }
)

CODE_NOISE_TOKENS: frozenset[str] = frozenset(
    {
        "argc", "argv", "async", "await", "bool", "cls", "const", "def", "dict",
        "elif", "endif", "enum", "false", "func", "int", "kwargs", "lambda", "len",
        "localhost", "nan", "none", "null", "nullptr", "println", "self", "stderr",
        "stdin", "stdout", "str", "struct", "true", "tuple", "typeof", "undef",
        "undefined", "utf", "var", "void",
    }
)

ZH_GENERIC_STOPWORDS: frozenset[str] = frozenset(
    {
        "我们", "你们", "他们", "这个", "那个", "什么", "怎么", "如何", "可以",
        "一下", "帮我", "请问", "一个", "没有", "因为", "所以", "如果", "但是",
        "就是", "还是", "已经", "需要", "应该", "非常", "比较", "主要", "问题",
        "东西", "时候", "自己", "知道", "觉得", "现在", "今天", "明天", "昨天",
        "这里", "那里", "这样", "那样", "一些", "所有", "大家", "然后", "或者",
    }
)


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _parse_iso_dt(value: str) -> Optional[datetime]:
    raw = (value or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _reconfigure_utf8_stdio() -> None:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


@functools.lru_cache(maxsize=4)
def _load_topic_keywords(repo_root_str: str) -> dict[str, dict[str, tuple[str, ...]]]:
    path = Path(repo_root_str) / "data" / "builtin" / "topic_keywords.json"
    if not path.is_file():
        return {}
    try:
        with path.open("r", encoding="utf-8-sig") as fh:
            raw = json.load(fh)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    result: dict[str, dict[str, tuple[str, ...]]] = {}
    for topic, spec in raw.items():
        if not isinstance(spec, dict):
            continue
        triggers = tuple(
            str(item).strip().lower()
            for item in spec.get("triggers", [])
            if str(item).strip()
        )
        concepts = tuple(
            str(item).strip().lower()
            for item in spec.get("concepts", [])
            if str(item).strip()
        )
        result[str(topic)] = {"triggers": triggers, "concepts": concepts}
    return result


@functools.lru_cache(maxsize=4)
def _load_topic_cn_triggers(repo_root_str: str) -> tuple[str, ...]:
    topics = _load_topic_keywords(repo_root_str)
    cn_triggers: list[str] = []
    seen: set[str] = set()
    for spec in topics.values():
        for trig in spec["triggers"]:
            if CJK_CHAR_RE.search(trig) and trig not in seen:
                seen.add(trig)
                cn_triggers.append(trig)
    cn_triggers.sort(key=lambda s: (-len(s), s))
    return tuple(cn_triggers)


@functools.lru_cache(maxsize=4)
def _load_stopwords(repo_root_str: str) -> frozenset[str]:
    path = Path(repo_root_str) / "data" / "builtin" / "cefr_stopwords.json"
    if not path.is_file():
        return frozenset()
    try:
        with path.open("r", encoding="utf-8-sig") as fh:
            raw = json.load(fh)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return frozenset()
    if not isinstance(raw, list):
        return frozenset()
    return frozenset(str(item).strip().lower() for item in raw if str(item).strip())


def init_progress_db(progress_db: Union[str, Path]) -> sqlite3.Connection:
    """Create or open `progress.sqlite` with required schema and busy_timeout."""
    db_path = Path(progress_db)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 3000")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS word_progress (
                word TEXT PRIMARY KEY,
                seen_count INTEGER NOT NULL DEFAULT 0,
                used_count INTEGER NOT NULL DEFAULT 0,
                stage INTEGER NOT NULL DEFAULT 0,
                last_seen_at TEXT NOT NULL DEFAULT '',
                last_used_at TEXT NOT NULL DEFAULT '',
                next_due_at TEXT NOT NULL DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS conversation_state (
                conversation_id TEXT PRIMARY KEY,
                paused INTEGER NOT NULL DEFAULT 0,
                turn_count INTEGER NOT NULL DEFAULT 0,
                recent_words_json TEXT NOT NULL DEFAULT '[]',
                updated_at TEXT NOT NULL DEFAULT ''
            );

            CREATE INDEX IF NOT EXISTS idx_word_progress_due
                ON word_progress(next_due_at, seen_count);
            """
        )
        conn.commit()
    except Exception:
        conn.close()
        raise
    return conn


def _open_content_db(data_home: Optional[Union[str, Path]] = None) -> sqlite3.Connection:
    resolved_home = get_data_home(override=data_home)
    db_path = get_content_db_path(resolved_home)
    if not db_path.is_file():
        build_database(data_home=resolved_home)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 3000")
    conn.execute("PRAGMA query_only = ON")
    return conn


def _detect_intent(text: str) -> Optional[str]:
    pause_pos = -1
    for phrase in PAUSE_PHRASES_ZH:
        idx = text.rfind(phrase)
        if idx > pause_pos:
            pause_pos = idx
    for pat in PAUSE_PATTERNS_EN:
        for m in pat.finditer(text):
            if m.start() > pause_pos:
                pause_pos = m.start()

    resume_pos = -1
    for phrase in RESUME_PHRASES_ZH:
        idx = text.rfind(phrase)
        if idx > resume_pos:
            resume_pos = idx
    for pat in RESUME_PATTERNS_EN:
        for m in pat.finditer(text):
            if m.start() > resume_pos:
                resume_pos = m.start()

    if pause_pos < 0 and resume_pos < 0:
        return None
    if resume_pos >= pause_pos:
        return "resume"
    return "pause"


def _is_code_or_trace_line(line: str) -> bool:
    for pat in STACK_TRACE_LINE_PATTERNS:
        if pat.search(line):
            return True
    if (line.startswith("    ") or line.startswith("\t")) and INDENTED_CODE_PUNCT_RE.search(line):
        return True
    return False


def _strip_code_and_measure(text: str) -> tuple[str, int, int]:
    """Return `(prose_text, code_non_ws_chars, total_non_ws_chars)`."""
    total_non_ws = len(WHITESPACE_RE.sub("", text))
    code_chars = 0

    def _count_fence(match: re.Match[str]) -> str:
        nonlocal code_chars
        code_chars += len(WHITESPACE_RE.sub("", match.group(0)))
        return "\n"

    without_fences = FENCED_CODE_RE.sub(_count_fence, text)
    if "```" in without_fences or "~~~" in without_fences:
        without_fences = UNCLOSED_FENCE_RE.sub(_count_fence, without_fences)

    prose_lines: list[str] = []
    for line in without_fences.splitlines():
        if _is_code_or_trace_line(line):
            code_chars += len(WHITESPACE_RE.sub("", line))
        else:
            prose_lines.append(line)

    prose = "\n".join(prose_lines)
    prose = INLINE_CODE_RE.sub(" ", prose)
    prose = URL_RE.sub(" ", prose)
    return prose, code_chars, total_non_ws


def classify_input(text: str) -> dict[str, Any]:
    """Classify user text into language/code kind, pause/resume intent, and tokens."""
    raw_text = "" if text is None else str(text)
    intent = _detect_intent(raw_text)
    prose, code_chars, total_non_ws = _strip_code_and_measure(raw_text)

    is_code_heavy = (
        intent is None
        and total_non_ws > 0
        and (code_chars / float(total_non_ws)) > 0.65
    )

    raw_en_words = [m.lower() for m in EN_WORD_RE.findall(prose)]
    en_tokens: list[str] = []
    seen_en: set[str] = set()
    for word in raw_en_words:
        if word in BASIC_EN_STOPWORDS or word in CODE_NOISE_TOKENS:
            continue
        if word not in seen_en:
            seen_en.add(word)
            en_tokens.append(word)

    repo_root_str = str(get_repo_root())
    cn_triggers = _load_topic_cn_triggers(repo_root_str)
    zh_terms: list[str] = []
    seen_zh: set[str] = set()

    for trig in cn_triggers:
        if trig in prose and trig not in seen_zh:
            seen_zh.add(trig)
            zh_terms.append(trig)

    cjk_runs = CJK_RUN_RE.findall(prose)
    for run in cjk_runs:
        if len(run) < 2:
            continue
        for idx in range(len(run) - 1):
            bigram = run[idx : idx + 2]
            if bigram not in seen_zh:
                seen_zh.add(bigram)
                zh_terms.append(bigram)
                if len(zh_terms) >= 64:
                    break
        if len(zh_terms) >= 64:
            break

    has_cjk = bool(cjk_runs)
    if is_code_heavy:
        kind = "code_heavy"
    elif len(raw_en_words) >= 3:
        kind = "english_or_mixed"
    elif has_cjk:
        kind = "pure_chinese"
    else:
        kind = "english_or_mixed"

    return {
        "kind": kind,
        "intent": intent,
        "en_tokens": en_tokens,
        "zh_terms": zh_terms,
    }


def _generate_lemma_candidates(token: str) -> list[str]:
    """Generate ordered lightweight English lemma candidates for a lowercased token."""
    tok = token.strip().lower()
    if len(tok) < 2:
        return []

    candidates: list[str] = [tok]

    def _add(cand: str) -> None:
        if len(cand) >= 2 and cand not in candidates:
            candidates.append(cand)

    if len(tok) > 4 and tok.endswith("ies"):
        _add(tok[:-3] + "y")
    if len(tok) > 4 and tok.endswith("ied"):
        _add(tok[:-3] + "y")
    if len(tok) > 4 and tok.endswith("ves"):
        _add(tok[:-3] + "f")
        _add(tok[:-3] + "fe")
    if len(tok) > 4 and tok.endswith("ing"):
        stem = tok[:-3]
        _add(stem)
        _add(stem + "e")
        if len(stem) >= 3 and stem[-1] == stem[-2]:
            _add(stem[:-1])
        if stem.endswith("y"):
            _add(stem[:-1] + "ie")
    if len(tok) > 3 and tok.endswith("ed"):
        stem = tok[:-2]
        _add(stem)
        _add(tok[:-1])  # stem + "e" (handles -d on silent-e verbs)
        if len(stem) >= 3 and stem[-1] == stem[-2]:
            _add(stem[:-1])
    if len(tok) > 3 and tok.endswith("es"):
        _add(tok[:-1])
        _add(tok[:-2])
    if len(tok) > 3 and tok.endswith("s") and not tok.endswith("ss"):
        _add(tok[:-1])

    return candidates


def _log_user_vocab_usage(
    content_conn: sqlite3.Connection,
    progress_conn: sqlite3.Connection,
    en_tokens: list[str],
    stopwords: frozenset[str],
    now: datetime,
) -> list[str]:
    """Intersect lemmatized user tokens with CET words and advance Leitner SRS."""
    if not en_tokens:
        return []

    token_candidates: list[list[str]] = []
    all_candidates: list[str] = []
    seen_cands: set[str] = set()
    for tok in en_tokens[:80]:
        cands = _generate_lemma_candidates(tok)
        if not cands:
            continue
        token_candidates.append(cands)
        for cand in cands:
            if cand not in seen_cands and cand not in stopwords:
                seen_cands.add(cand)
                all_candidates.append(cand)

    if not all_candidates:
        return []

    placeholders = ",".join("?" for _ in all_candidates)
    rows = content_conn.execute(
        f"""
        SELECT word FROM words
        WHERE word IN ({placeholders})
          AND is_stopword = 0
          AND cefr NOT IN ('A1', 'A2')
        """,
        all_candidates,
    ).fetchall()
    valid_words = {str(row["word"]) for row in rows if str(row["word"]) not in stopwords}
    if not valid_words:
        return []

    matched: set[str] = set()
    for cands in token_candidates:
        for cand in cands:
            if cand in valid_words:
                matched.add(cand)
                break

    if not matched:
        return []

    sorted_matched = sorted(matched)
    now_iso = now.isoformat()
    ph_m = ",".join("?" for _ in sorted_matched)
    existing_rows = progress_conn.execute(
        f"SELECT word, seen_count, used_count, stage, last_seen_at FROM word_progress WHERE word IN ({ph_m})",
        sorted_matched,
    ).fetchall()
    existing_map = {str(r["word"]): r for r in existing_rows}

    upsert_params: list[tuple[Any, ...]] = []
    for word in sorted_matched:
        prev = existing_map.get(word)
        seen_count = int(prev["seen_count"]) if prev is not None else 0
        used_count = (int(prev["used_count"]) if prev is not None else 0) + 1
        prev_stage = int(prev["stage"]) if prev is not None else 0
        last_seen_at = str(prev["last_seen_at"]) if prev is not None else ""
        new_stage = max(1, min(prev_stage + 1, len(LEITNER_INTERVALS_DAYS) - 1))
        next_due_iso = (now + timedelta(days=LEITNER_INTERVALS_DAYS[new_stage])).isoformat()
        upsert_params.append(
            (word, seen_count, used_count, new_stage, last_seen_at, now_iso, next_due_iso)
        )

    progress_conn.executemany(
        """
        INSERT INTO word_progress (
            word, seen_count, used_count, stage, last_seen_at, last_used_at, next_due_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(word) DO UPDATE SET
            used_count = excluded.used_count,
            stage = excluded.stage,
            last_used_at = excluded.last_used_at,
            next_due_at = excluded.next_due_at
        """,
        upsert_params,
    )
    return sorted_matched


def _load_conversation_state(
    progress_conn: sqlite3.Connection,
    conversation_id: str,
) -> tuple[int, int, list[str]]:
    row = progress_conn.execute(
        """
        SELECT paused, turn_count, recent_words_json
        FROM conversation_state
        WHERE conversation_id = ?
        """,
        (conversation_id,),
    ).fetchone()
    if row is None:
        return 0, 0, []

    paused = int(row["paused"])
    turn_count = int(row["turn_count"])
    recent: list[str] = []
    try:
        parsed = json.loads(row["recent_words_json"] or "[]")
        if isinstance(parsed, list):
            recent = [str(w).strip().lower() for w in parsed if str(w).strip()]
    except json.JSONDecodeError:
        recent = []
    return paused, turn_count, recent[-RECENT_WORDS_WINDOW:]


def _save_conversation_state(
    progress_conn: sqlite3.Connection,
    conversation_id: str,
    paused: int,
    turn_count: int,
    recent_words: list[str],
    now_iso: str,
) -> None:
    # Keep last RECENT_WORDS_WINDOW unique words preserving most-recent order.
    dedup_rev: list[str] = []
    seen: set[str] = set()
    for word in reversed(recent_words):
        if word and word not in seen:
            seen.add(word)
            dedup_rev.append(word)
            if len(dedup_rev) >= RECENT_WORDS_WINDOW:
                break
    trimmed = list(reversed(dedup_rev))
    progress_conn.execute(
        """
        INSERT INTO conversation_state (
            conversation_id, paused, turn_count, recent_words_json, updated_at
        ) VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(conversation_id) DO UPDATE SET
            paused = excluded.paused,
            turn_count = excluded.turn_count,
            recent_words_json = excluded.recent_words_json,
            updated_at = excluded.updated_at
        """,
        (conversation_id, paused, turn_count, json.dumps(trimmed, ensure_ascii=False), now_iso),
    )


def _expand_topic_concepts(
    en_tokens: list[str],
    zh_terms: list[str],
    raw_text: str,
) -> tuple[set[str], list[str]]:
    """Return `(matched_concepts, matched_topic_names)` via topic_keywords.json."""
    topics = _load_topic_keywords(str(get_repo_root()))
    if not topics:
        return set(), []

    en_set = set(en_tokens)
    for tok in en_tokens:
        en_set.update(_generate_lemma_candidates(tok))
    zh_set = set(zh_terms)
    lower_raw = raw_text.lower()

    matched_concepts: set[str] = set()
    matched_topics: list[str] = []
    for topic_name, spec in topics.items():
        hit = False
        for trig in spec["triggers"]:
            if CJK_CHAR_RE.search(trig):
                if trig in zh_set or trig in raw_text:
                    hit = True
                    break
            else:
                if trig in en_set:
                    hit = True
                    break
                if len(trig) >= 3 and re.search(rf"(?<![a-z0-9]){re.escape(trig)}(?![a-z0-9])", lower_raw):
                    hit = True
                    break
        if hit:
            matched_topics.append(topic_name)
            matched_concepts.update(spec["concepts"])
    return matched_concepts, matched_topics


def _build_eligibility_clause(
    cfg: dict[str, Any],
    track_override: Optional[str] = None,
) -> tuple[str, list[Any]]:
    clauses: list[str] = ["is_stopword = 0"]
    params: list[Any] = []

    min_cefr = str(cfg.get("min_cefr", "B1") or "B1").strip().upper()
    min_rank = CEFR_RANK.get(min_cefr, CEFR_RANK["B1"])
    excluded_cefr = [lvl for lvl, rank in CEFR_RANK.items() if rank < min_rank]
    if excluded_cefr:
        # Unlabeled words (cefr == '') are intentionally NOT in excluded_cefr and PASS!
        ph = ",".join("?" for _ in excluded_cefr)
        clauses.append(f"cefr NOT IN ({ph})")
        params.extend(excluded_cefr)

    if not bool(cfg.get("allow_zero_exam", False)):
        clauses.append("cet4_tier != 'zero'")

    native_lang = str(cfg.get("native_language", "zh-CN") or "zh-CN").strip()
    if native_lang.lower().startswith("zh"):
        clauses.append("gloss_zh != ''")

    track = str(track_override or cfg.get("exam_track", "cet4-first") or "cet4-first").strip().lower()
    if track == "cet4-only":
        clauses.append("in_cet4 = 1")
    elif track == "cet6-only":
        clauses.append("in_cet6 = 1")
    elif track == "cet4+6":
        clauses.append("(in_cet4 = 1 OR in_cet6 = 1)")
    else:
        # cet4-first default: include CET-4 and CET-6 words (ranking prefers CET-4 + CET-6 stretch)
        clauses.append("(in_cet4 = 1 OR in_cet6 = 1)")

    return " AND ".join(clauses), params


def _deterministic_jitter(conversation_id: str, turn_count: int, word: str) -> float:
    seed = f"{conversation_id}:{turn_count}:{word}".encode("utf-8")
    crc = zlib.crc32(seed) & 0xFFFFFFFF
    return (crc / 4294967295.0) * 2.0


def _row_to_word_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "word": str(row["word"]),
        "in_cet4": int(row["in_cet4"]),
        "in_cet6": int(row["in_cet6"]),
        "cet4_freq": int(row["cet4_freq"]),
        "cet4_tier": str(row["cet4_tier"]),
        "cefr": str(row["cefr"]),
        "in_syllabus": str(row["in_syllabus"]),
        "usphone": str(row["usphone"]),
        "ukphone": str(row["ukphone"]),
        "gloss_zh": str(row["gloss_zh"]),
        "full_gloss_zh": str(row["full_gloss_zh"]),
        "priority_score": float(row["priority_score"]),
        "is_stopword": int(row["is_stopword"]),
    }


def _select_candidate_words(
    content_conn: sqlite3.Connection,
    progress_conn: sqlite3.Connection,
    cfg: dict[str, Any],
    count: int,
    conversation_id: str,
    turn_count: int,
    recent_words: list[str],
    exclude_words: set[str],
    topic_concepts: set[str],
    zh_terms: list[str],
    now: datetime,
    track_override: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Fast indexed candidate fetch + scoring + CET-6 stretch selection."""
    count = max(1, int(count))
    stopwords = _load_stopwords(str(get_repo_root()))
    where_sql, where_params = _build_eligibility_clause(cfg, track_override=track_override)
    track = str(track_override or cfg.get("exam_track", "cet4-first") or "cet4-first").strip().lower()
    now_iso = now.isoformat()

    candidates: dict[str, dict[str, Any]] = {}
    gloss_hits: set[str] = set()

    def _ingest_rows(rows: list[sqlite3.Row], mark_gloss_hit: bool = False) -> None:
        for row in rows:
            word = str(row["word"])
            if word in stopwords:
                continue
            if word not in candidates:
                candidates[word] = _row_to_word_dict(row)
            if mark_gloss_hit:
                gloss_hits.add(word)

    # 1. Topic-matched concepts (primary-key lookup)
    if topic_concepts:
        concept_list = sorted(topic_concepts)
        ph = ",".join("?" for _ in concept_list)
        rows = content_conn.execute(
            f"SELECT * FROM words WHERE word IN ({ph}) AND {where_sql}",
            concept_list + where_params,
        ).fetchall()
        _ingest_rows(rows)

    # 2. Due spaced-repetition words (primary-key lookup)
    due_rows = progress_conn.execute(
        """
        SELECT word FROM word_progress
        WHERE seen_count > 0 AND next_due_at != '' AND next_due_at <= ?
        ORDER BY next_due_at ASC
        LIMIT 64
        """,
        (now_iso,),
    ).fetchall()
    due_word_list = [str(r["word"]) for r in due_rows]
    if due_word_list:
        ph = ",".join("?" for _ in due_word_list)
        rows = content_conn.execute(
            f"SELECT * FROM words WHERE word IN ({ph}) AND {where_sql}",
            due_word_list + where_params,
        ).fetchall()
        _ingest_rows(rows)

    # 3. Optional lightweight Chinese gloss matching when topic_concepts had few hits
    useful_zh = [t for t in zh_terms if t not in ZH_GENERIC_STOPWORDS][:4]
    if useful_zh and len(candidates) < count * 3:
        like_parts = " OR ".join("gloss_zh LIKE ? ESCAPE '\\'" for _ in useful_zh)
        like_params = [f"%{t.replace('%', '\\%').replace('_', '\\_')}%" for t in useful_zh]
        rows = content_conn.execute(
            f"SELECT * FROM words WHERE ({like_parts}) AND {where_sql} ORDER BY priority_score DESC LIMIT 24",
            like_params + where_params,
        ).fetchall()
        _ingest_rows(rows, mark_gloss_hit=True)

    # 4. Top-priority indexed pool
    pool_limit = max(180, count * 12)
    top_rows = content_conn.execute(
        f"SELECT * FROM words WHERE {where_sql} ORDER BY priority_score DESC LIMIT ?",
        where_params + [pool_limit],
    ).fetchall()
    _ingest_rows(top_rows)

    # 5. For cet4-first, ensure pure CET-6 stretch words are also represented in pool
    if track == "cet4-first":
        stretch_rows = content_conn.execute(
            f"SELECT * FROM words WHERE in_cet6 = 1 AND in_cet4 = 0 AND {where_sql} ORDER BY priority_score DESC LIMIT 40",
            where_params,
        ).fetchall()
        _ingest_rows(stretch_rows)

    if not candidates:
        return []

    recent_set = set(recent_words)
    hard_exclude = set(exclude_words)

    cand_keys = list(candidates.keys())
    prog_map: dict[str, sqlite3.Row] = {}
    if cand_keys:
        ph = ",".join("?" for _ in cand_keys)
        p_rows = progress_conn.execute(
            f"""
            SELECT word, seen_count, used_count, stage, last_seen_at, last_used_at, next_due_at
            FROM word_progress
            WHERE word IN ({ph})
            """,
            cand_keys,
        ).fetchall()
        prog_map = {str(r["word"]): r for r in p_rows}

    scored: list[tuple[float, dict[str, Any]]] = []
    fallback_recent: list[tuple[int, float, dict[str, Any]]] = []
    recent_rank = {w: idx for idx, w in enumerate(recent_words)}

    for word, item in candidates.items():
        if word in hard_exclude:
            continue

        score = float(item["priority_score"])
        if track == "cet4-first":
            if item["in_cet4"]:
                score += 12.0
                if item["cet4_tier"] == "high":
                    score += 6.0

        if word in topic_concepts:
            score += TOPIC_MATCH_BONUS
        elif word in gloss_hits:
            score += GLOSS_MATCH_BONUS

        prog = prog_map.get(word)
        is_due = False
        if prog is not None:
            seen_count = int(prog["seen_count"])
            used_count = int(prog["used_count"])
            stage = int(prog["stage"])
            next_due = str(prog["next_due_at"])
            last_seen = str(prog["last_seen_at"])
            if seen_count > 0 and next_due and next_due <= now_iso:
                last_seen_dt = _parse_iso_dt(last_seen)
                next_due_dt = _parse_iso_dt(next_due)
                since_seen_s = (now - last_seen_dt).total_seconds() if last_seen_dt is not None else 86400.0
                overdue_h = max(0.0, (now - next_due_dt).total_seconds() / 3600.0) if next_due_dt is not None else 0.0
                if since_seen_s < 300.0 and overdue_h < 0.08:
                    # Just shown moments ago at stage 0; avoid immediately echoing across sessions.
                    score -= 6.0
                else:
                    is_due = True
                    score += DUE_REVIEW_BONUS + min(18.0, overdue_h * 0.5)
                    if used_count == 0:
                        score += UNSEEN_DUE_NUDGE
            elif seen_count > 0 and next_due > now_iso:
                score -= 18.0 + 4.0 * stage

        score += _deterministic_jitter(conversation_id, turn_count, word)

        enriched = dict(item)
        enriched["score"] = round(score, 3)
        enriched["due"] = is_due
        enriched["stage"] = int(prog["stage"]) if prog is not None else 0

        if word in recent_set:
            # Keep as fallback only if strict non-recent pool is exhausted (tiny DBs)
            fallback_recent.append((recent_rank.get(word, 0), score, enriched))
        else:
            scored.append((score, enriched))

    scored.sort(key=lambda pair: (-pair[0], -pair[1]["priority_score"], pair[1]["word"]))
    selected = [pair[1] for pair in scored[:count]]

    # Occasional pure CET-6 stretch slot in cet4-first when available
    if track == "cet4-first" and len(selected) >= 4 and (count >= 8 or turn_count % 2 == 1):
        has_pure_cet6 = any(item["in_cet6"] == 1 and item["in_cet4"] == 0 for item in selected)
        if not has_pure_cet6:
            stretch_pool = [
                pair[1]
                for pair in scored[count:]
                if pair[1]["in_cet6"] == 1 and pair[1]["in_cet4"] == 0
            ]
            if stretch_pool:
                selected[-1] = stretch_pool[0]

    # Tiny-DB graceful fallback if fewer than `count` non-recent candidates existed
    if len(selected) < count and fallback_recent:
        fallback_recent.sort(key=lambda tup: (tup[0], -tup[1], tup[2]["word"]))
        selected_names = {item["word"] for item in selected}
        for _, _, item in fallback_recent:
            if item["word"] not in selected_names:
                selected.append(item)
                selected_names.add(item["word"])
                if len(selected) >= count:
                    break

    return selected


def _record_injected_words(
    progress_conn: sqlite3.Connection,
    selected_words: list[dict[str, Any]],
    now: datetime,
) -> None:
    if not selected_words:
        return
    names = [item["word"] for item in selected_words]
    ph = ",".join("?" for _ in names)
    existing_rows = progress_conn.execute(
        f"SELECT word, seen_count, used_count, stage, last_used_at FROM word_progress WHERE word IN ({ph})",
        names,
    ).fetchall()
    existing_map = {str(r["word"]): r for r in existing_rows}

    now_iso = now.isoformat()
    params: list[tuple[Any, ...]] = []
    for word in names:
        prev = existing_map.get(word)
        seen_count = (int(prev["seen_count"]) if prev is not None else 0) + 1
        used_count = int(prev["used_count"]) if prev is not None else 0
        stage = int(prev["stage"]) if prev is not None else 0
        last_used_at = str(prev["last_used_at"]) if prev is not None else ""
        interval_days = LEITNER_INTERVALS_DAYS[min(max(stage, 0), len(LEITNER_INTERVALS_DAYS) - 1)]
        next_due_iso = (now + timedelta(days=interval_days)).isoformat()
        params.append((word, seen_count, used_count, stage, now_iso, last_used_at, next_due_iso))

    progress_conn.executemany(
        """
        INSERT INTO word_progress (
            word, seen_count, used_count, stage, last_seen_at, last_used_at, next_due_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(word) DO UPDATE SET
            seen_count = excluded.seen_count,
            last_seen_at = excluded.last_seen_at,
            next_due_at = excluded.next_due_at
        """,
        params,
    )


def _format_short_gloss(gloss_zh: str, max_chars: int = 10) -> str:
    text = WHITESPACE_RE.sub(" ", str(gloss_zh or "")).strip()
    if not text:
        return ""
    text = POS_PREFIX_RE.sub("", text).strip()
    text = PAREN_RE.sub("", text).strip()
    parts = [p.strip() for p in GLOSS_SPLIT_RE.split(text) if p.strip()]
    first = parts[0] if parts else text
    first = POS_PREFIX_RE.sub("", first).strip()
    if len(first) > max_chars:
        first = first[:max_chars].rstrip("，,；;、 ")
    return first


def _format_word_line(
    prefix_tag: str,
    native_language: str,
    words: list[dict[str, Any]],
    max_chars: int,
    gloss_max_chars: int = 10,
) -> tuple[str, list[dict[str, Any]]]:
    lang = str(native_language or "zh-CN").strip() or "zh-CN"
    use_zh = lang.lower().startswith("zh")
    prefix = f"[{prefix_tag} lang={lang}] "

    entries: list[str] = []
    emitted_words: list[dict[str, Any]] = []
    current_len = len(prefix)

    for item in words:
        word = item["word"]
        if use_zh:
            short = _format_short_gloss(item.get("gloss_zh", ""), max_chars=gloss_max_chars)
            piece = f"{word}({short})" if short else word
        else:
            piece = word

        sep_len = 1 if entries else 0
        if current_len + sep_len + len(piece) <= max_chars:
            entries.append(piece)
            emitted_words.append(item)
            current_len += sep_len + len(piece)
        elif use_zh and short and len(short) > 4:
            # Try a tighter gloss before dropping the word
            tight = _format_short_gloss(item.get("gloss_zh", ""), max_chars=4)
            tight_piece = f"{word}({tight})" if tight else word
            if current_len + sep_len + len(tight_piece) <= max_chars:
                entries.append(tight_piece)
                emitted_words.append(item)
                current_len += sep_len + len(tight_piece)

    if not entries and words:
        fallback_piece = words[0]["word"]
        avail = max(0, max_chars - len(prefix))
        entries.append(fallback_piece[:avail])
        emitted_words.append(words[0])

    line = prefix + "|".join(entries)
    if len(line) > max_chars:
        line = line[:max_chars]
    return line, emitted_words


def _is_fts_enabled(content_conn: sqlite3.Connection) -> bool:
    row = content_conn.execute("SELECT value FROM meta WHERE key = 'fts_enabled'").fetchone()
    return row is not None and str(row["value"]) == "1"


def _extract_exam_query_terms(query: str) -> tuple[list[str], list[str]]:
    """Return `(en_terms, zh_terms)` cleaned for exam search."""
    en_terms: list[str] = []
    seen_en: set[str] = set()
    for match in re.findall(r"[A-Za-z0-9]{2,}", query or ""):
        low = match.lower()
        if low in BASIC_EN_STOPWORDS or low in CODE_NOISE_TOKENS:
            continue
        if low not in seen_en:
            seen_en.add(low)
            en_terms.append(low)

    zh_terms: list[str] = []
    seen_zh: set[str] = set()
    for run in CJK_RUN_RE.findall(query or ""):
        if len(run) >= 2 and run not in seen_zh and run not in ZH_GENERIC_STOPWORDS:
            seen_zh.add(run)
            zh_terms.append(run)
        if len(run) > 2:
            for idx in range(len(run) - 1):
                bg = run[idx : idx + 2]
                if bg not in seen_zh and bg not in ZH_GENERIC_STOPWORDS:
                    seen_zh.add(bg)
                    zh_terms.append(bg)
                    if len(zh_terms) >= 16:
                        break
        if len(zh_terms) >= 16:
            break

    return en_terms[:16], zh_terms[:16]


def _query_exam_candidates(
    content_conn: sqlite3.Connection,
    en_terms: list[str],
    zh_terms: list[str],
    fetch_limit: int = 20,
) -> list[sqlite3.Row]:
    results: dict[int, sqlite3.Row] = {}
    fts_enabled = _is_fts_enabled(content_conn)
    fts_ok = False

    if fts_enabled and (en_terms or zh_terms):
        fts_tokens = (en_terms + zh_terms)[:24]
        safe_clauses = []
        for tok in fts_tokens:
            cleaned = tok.replace('"', "").strip()
            if cleaned:
                safe_clauses.append(f'"{cleaned}"')
        if safe_clauses:
            fts_query = " OR ".join(safe_clauses)
            try:
                rows = content_conn.execute(
                    """
                    SELECT e.id, e.year, e.month, e.level, e.paper, e.qtype, e.qnum,
                           e.prompt, e.options, e.answer, e.analysis, e.short_snippet
                    FROM exam_items_fts f
                    JOIN exam_items e ON e.id = f.item_id
                    WHERE exam_items_fts MATCH ?
                    ORDER BY bm25(exam_items_fts) ASC
                    LIMIT ?
                    """,
                    (fts_query, fetch_limit),
                ).fetchall()
                fts_ok = True
                for row in rows:
                    results[int(row["id"])] = row
            except sqlite3.OperationalError:
                fts_ok = False

    # When FTS5 is active and succeeded, only run LIKE supplement for unsegmented CJK zh_terms;
    # never full-table-scan English terms via LIKE unless FTS5 is disabled or failed.
    if fts_enabled and fts_ok:
        like_terms = zh_terms[:6] if len(results) < fetch_limit else []
    else:
        like_terms = (en_terms[:8] + zh_terms[:6])[:10]

    if like_terms:
        where_parts: list[str] = []
        params: list[Any] = []
        for term in like_terms:
            esc = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            pat = f"%{esc}%"
            where_parts.append(
                "(LOWER(prompt) LIKE ? ESCAPE '\\' OR LOWER(analysis) LIKE ? ESCAPE '\\' "
                "OR LOWER(qtype) LIKE ? ESCAPE '\\' OR LOWER(level) LIKE ? ESCAPE '\\')"
            )
            params.extend([pat, pat, pat, pat])
        if where_parts:
            sql = (
                "SELECT id, year, month, level, paper, qtype, qnum, "
                "prompt, options, answer, analysis, short_snippet "
                f"FROM exam_items WHERE {' OR '.join(where_parts)} LIMIT ?"
            )
            params.append(fetch_limit)
            rows = content_conn.execute(sql, params).fetchall()
            for row in rows:
                results.setdefault(int(row["id"]), row)

    return list(results.values())


def _format_exam_ref_line(item: sqlite3.Row) -> str:
    level = str(item["level"] or "").strip()
    year = str(item["year"] or "").strip()
    month = str(item["month"] or "").strip()

    if level and year and month:
        ref_tag = f"{level}-{year}.{month}"
    elif level and year:
        ref_tag = f"{level}-{year}"
    elif year and month:
        ref_tag = f"CET-{year}.{month}"
    elif level:
        ref_tag = level
    else:
        ref_tag = "CET"

    prefix = f"[CET-Ref {ref_tag}] "
    raw_snippet = (
        str(item["short_snippet"] or "").strip()
        or str(item["prompt"] or "").strip()
        or str(item["analysis"] or "").strip()
    )
    snippet = WHITESPACE_RE.sub(" ", raw_snippet).strip()
    max_body = EXAM_REF_LINE_MAX_CHARS - len(prefix)
    if max_body <= 0:
        return prefix[:EXAM_REF_LINE_MAX_CHARS]
    if len(snippet) > max_body:
        if max_body == 1:
            snippet = snippet[:1]
        else:
            snippet = snippet[: max_body - 1].rstrip(" ,;:.，；：、") + "…"
    return prefix + snippet


def _find_conditional_exam_ref(
    content_conn: sqlite3.Connection,
    en_tokens: list[str],
    zh_terms: list[str],
    topic_concepts: set[str],
    stopwords: frozenset[str],
    threshold: int,
) -> Optional[dict[str, Any]]:
    has_any = content_conn.execute("SELECT 1 FROM exam_items LIMIT 1").fetchone()
    if has_any is None:
        return None

    threshold = max(1, int(threshold))

    # Build distinct content keyword groups (direct tokens + topic concepts)
    en_groups: list[tuple[str, tuple[str, ...], bool]] = []
    seen_forms: set[str] = set()

    for tok in en_tokens:
        if len(tok) < 4 or tok in stopwords or tok in BASIC_EN_STOPWORDS:
            continue
        forms = tuple(c for c in _generate_lemma_candidates(tok) if len(c) >= 4 and c not in stopwords)
        if not forms:
            continue
        if any(f in seen_forms for f in forms):
            continue
        seen_forms.update(forms)
        en_groups.append((tok, forms, True))

    for concept in sorted(topic_concepts):
        if len(concept) < 4 or concept in stopwords or concept in BASIC_EN_STOPWORDS:
            continue
        concept_forms = tuple(c for c in _generate_lemma_candidates(concept) if len(c) >= 4 and c not in stopwords)
        if not concept_forms or any(f in seen_forms for f in concept_forms):
            continue
        seen_forms.update(concept_forms)
        en_groups.append((concept, concept_forms, False))

    zh_keywords: list[str] = []
    seen_zh: set[str] = set()
    for term in zh_terms:
        if len(term) >= 2 and term not in ZH_GENERIC_STOPWORDS and term not in seen_zh:
            seen_zh.add(term)
            zh_keywords.append(term)

    if len(en_groups) + len(zh_keywords) < threshold:
        return None

    query_en: list[str] = []
    seen_query_en: set[str] = set()
    for _, forms, _ in en_groups[:10]:
        for form in forms:
            if form not in seen_query_en:
                seen_query_en.add(form)
                query_en.append(form)
                if len(query_en) >= 24:
                    break
        if len(query_en) >= 24:
            break
    query_zh = zh_keywords[:6]
    candidates = _query_exam_candidates(content_conn, query_en, query_zh, fetch_limit=20)
    if not candidates:
        return None

    best_rank: Optional[tuple[int, int, str, str, int]] = None
    best_payload: Optional[dict[str, Any]] = None

    for row in candidates:
        haystack = f"{row['prompt']} {row['analysis']} {row['qtype']}".lower()
        matched_kws: list[str] = []
        direct_hits = 0

        for label, forms, is_direct in en_groups:
            hit = False
            for form in forms:
                if re.search(rf"(?<![a-z]){re.escape(form)}(?:s|es|ed|d|ing)?(?![a-z])", haystack):
                    hit = True
                    break
            if hit:
                matched_kws.append(label)
                if is_direct:
                    direct_hits += 1

        # Match non-overlapping CJK keywords to prevent sliding-bigram double counting
        occupied_spans: list[tuple[int, int]] = []
        for kw in sorted(zh_keywords, key=lambda s: (-len(s), s)):
            start = haystack.find(kw)
            while start != -1:
                end = start + len(kw)
                overlaps = any(not (end <= a or start >= b) for a, b in occupied_spans)
                if not overlaps:
                    occupied_spans.append((start, end))
                    matched_kws.append(kw)
                    direct_hits += 1
                    break
                start = haystack.find(kw, start + 1)

        total_hits = len(matched_kws)
        if total_hits < threshold:
            continue

        rank = (direct_hits, total_hits, str(row["year"]), str(row["month"]), -int(row["id"]))
        if best_rank is None or rank > best_rank:
            best_rank = rank
            ref_line = _format_exam_ref_line(row)
            best_payload = {
                "id": int(row["id"]),
                "year": str(row["year"]),
                "month": str(row["month"]),
                "level": str(row["level"]),
                "paper": str(row["paper"]),
                "qtype": str(row["qtype"]),
                "qnum": str(row["qnum"]),
                "short_snippet": str(row["short_snippet"]),
                "matched_keywords": matched_kws,
                "match_count": total_hits,
                "line": ref_line,
            }

    return best_payload


def _fetch_warmup_exam_points(
    content_conn: sqlite3.Connection,
    topic: str,
    limit: int = 3,
) -> list[dict[str, Any]]:
    rows = content_conn.execute(
        "SELECT id, category, title, content, quant_note, source FROM exam_points LIMIT 32"
    ).fetchall()
    if not rows:
        return []

    topic_lower = (topic or "").strip().lower()
    en_terms, zh_terms = _extract_exam_query_terms(topic_lower)
    scored: list[tuple[int, int, dict[str, Any]]] = []
    for row in rows:
        item = {
            "id": int(row["id"]),
            "category": str(row["category"]),
            "title": str(row["title"]),
            "content": str(row["content"]),
            "quant_note": str(row["quant_note"]),
            "source": str(row["source"]),
        }
        hay = f"{item['category']} {item['title']} {item['content']}".lower()
        hits = sum(1 for t in en_terms if t in hay) + sum(1 for t in zh_terms if t in hay)
        scored.append((hits, -item["id"], item))

    scored.sort(key=lambda tup: (-tup[0], -tup[1]))
    return [tup[2] for tup in scored[:limit]]


def build_session_warmup(
    conversation_id: str,
    data_home: Optional[Union[str, Path]] = None,
    topic: str = "",
    count: Optional[int] = None,
) -> dict[str, Any]:
    """Build a compact SessionStart vocabulary pool and seed conversation recent_words."""
    resolved_home = get_data_home(override=data_home)
    cfg = load_config(resolved_home)
    target_count = int(count) if count is not None else int(cfg.get("session_warmup_words", 12))
    target_count = max(1, target_count)
    conv_id = str(conversation_id or "default")
    now = _now_utc()
    now_iso = now.isoformat()

    cls = classify_input(topic)
    topic_concepts, _ = _expand_topic_concepts(cls["en_tokens"], cls["zh_terms"], topic or "")

    with contextlib.closing(_open_content_db(resolved_home)) as content_conn:
        with contextlib.closing(init_progress_db(get_progress_db_path(resolved_home))) as progress_conn:
            paused, turn_count, recent_words = _load_conversation_state(progress_conn, conv_id)
            selected = _select_candidate_words(
                content_conn=content_conn,
                progress_conn=progress_conn,
                cfg=cfg,
                count=target_count,
                conversation_id=conv_id,
                turn_count=turn_count,
                recent_words=recent_words,
                exclude_words=set(),
                topic_concepts=topic_concepts,
                zh_terms=cls["zh_terms"],
                now=now,
            )
            text, emitted_words = _format_word_line(
                prefix_tag="CET-Pool",
                native_language=str(cfg.get("native_language", "zh-CN")),
                words=selected,
                max_chars=WARMUP_LINE_MAX_CHARS,
                gloss_max_chars=8,
            )
            _record_injected_words(progress_conn, emitted_words, now)
            updated_recent = recent_words + [w["word"] for w in emitted_words]
            _save_conversation_state(progress_conn, conv_id, paused, turn_count, updated_recent, now_iso)
            progress_conn.commit()
            exam_points = _fetch_warmup_exam_points(content_conn, topic, limit=3)

    return {
        "text": text if emitted_words else "",
        "words": emitted_words,
        "exam_points": exam_points,
    }


def build_turn_pack(
    user_text: str,
    conversation_id: str,
    data_home: Optional[Union[str, Path]] = None,
) -> dict[str, Any]:
    """Build per-turn CET vocabulary injection + optional conditional exam ref."""
    resolved_home = get_data_home(override=data_home)
    cfg = load_config(resolved_home)
    conv_id = str(conversation_id or "default")
    raw_text = "" if user_text is None else str(user_text)
    now = _now_utc()
    now_iso = now.isoformat()
    stopwords = _load_stopwords(str(get_repo_root()))

    cls = classify_input(raw_text)
    intent = cls["intent"]
    kind = cls["kind"]

    with contextlib.closing(_open_content_db(resolved_home)) as content_conn:
        with contextlib.closing(init_progress_db(get_progress_db_path(resolved_home))) as progress_conn:
            paused, turn_count, recent_words = _load_conversation_state(progress_conn, conv_id)

            if intent == "pause":
                _save_conversation_state(progress_conn, conv_id, 1, turn_count, recent_words, now_iso)
                progress_conn.commit()
                return {
                    "text": "",
                    "skipped": True,
                    "reason": "paused",
                    "words": [],
                    "used_words": [],
                    "exam_ref": None,
                }

            if intent == "resume":
                paused = 0
            elif paused == 1:
                return {
                    "text": "",
                    "skipped": True,
                    "reason": "paused",
                    "words": [],
                    "used_words": [],
                    "exam_ref": None,
                }
            elif kind == "code_heavy":
                return {
                    "text": "",
                    "skipped": True,
                    "reason": "code_heavy",
                    "words": [],
                    "used_words": [],
                    "exam_ref": None,
                }

            # Log user vocabulary production for non-paused, non-code-heavy messages
            used_words = _log_user_vocab_usage(
                content_conn=content_conn,
                progress_conn=progress_conn,
                en_tokens=cls["en_tokens"],
                stopwords=stopwords,
                now=now,
            )

            if intent != "resume" and kind == "pure_chinese" and bool(cfg.get("quiet_on_pure_chinese", True)):
                if used_words:
                    progress_conn.commit()
                return {
                    "text": "",
                    "skipped": True,
                    "reason": "pure_chinese",
                    "words": [],
                    "used_words": used_words,
                    "exam_ref": None,
                }

            topic_concepts, _ = _expand_topic_concepts(cls["en_tokens"], cls["zh_terms"], raw_text)
            words_per_turn = max(1, int(cfg.get("words_per_turn", 4)))

            selected = _select_candidate_words(
                content_conn=content_conn,
                progress_conn=progress_conn,
                cfg=cfg,
                count=words_per_turn,
                conversation_id=conv_id,
                turn_count=turn_count,
                recent_words=recent_words,
                exclude_words=set(used_words),
                topic_concepts=topic_concepts,
                zh_terms=cls["zh_terms"],
                now=now,
            )

            if not selected:
                _save_conversation_state(progress_conn, conv_id, paused, turn_count, recent_words, now_iso)
                progress_conn.commit()
                return {
                    "text": "",
                    "skipped": True,
                    "reason": "no_candidates",
                    "words": [],
                    "used_words": used_words,
                    "exam_ref": None,
                }

            word_line, emitted_words = _format_word_line(
                prefix_tag="CET",
                native_language=str(cfg.get("native_language", "zh-CN")),
                words=selected,
                max_chars=TURN_WORD_LINE_MAX_CHARS,
                gloss_max_chars=10,
            )

            _record_injected_words(progress_conn, emitted_words, now)
            updated_recent = recent_words + [w["word"] for w in emitted_words]
            _save_conversation_state(
                progress_conn,
                conv_id,
                0,
                turn_count + 1,
                updated_recent,
                now_iso,
            )
            progress_conn.commit()

            exam_ref: Optional[dict[str, Any]] = None
            if bool(cfg.get("include_exam_snippet", True)):
                threshold = max(1, int(cfg.get("exam_match_threshold", 2)))
                exam_ref = _find_conditional_exam_ref(
                    content_conn=content_conn,
                    en_tokens=cls["en_tokens"],
                    zh_terms=cls["zh_terms"],
                    topic_concepts=topic_concepts,
                    stopwords=stopwords,
                    threshold=threshold,
                )

            text = f"{word_line}\n{exam_ref['line']}" if exam_ref is not None else word_line

    return {
        "text": text,
        "skipped": False,
        "reason": "resumed" if intent == "resume" else "ok",
        "words": emitted_words,
        "used_words": used_words,
        "exam_ref": exam_ref,
    }


def search_exam(
    query: str,
    limit: int = 3,
    data_home: Optional[Union[str, Path]] = None,
) -> list[dict[str, Any]]:
    """Search `exam_items` via FTS5 when available with LIKE fallback."""
    clean_query = (query or "").strip()
    if not clean_query:
        return []

    resolved_home = get_data_home(override=data_home)
    limit = max(1, int(limit))
    en_terms, zh_terms = _extract_exam_query_terms(clean_query)
    if not en_terms and not zh_terms:
        en_terms = [clean_query.lower()]

    with contextlib.closing(_open_content_db(resolved_home)) as content_conn:
        rows = _query_exam_candidates(content_conn, en_terms, zh_terms, fetch_limit=max(20, limit * 5))
        scored: list[tuple[int, str, str, int, dict[str, Any]]] = []
        for row in rows:
            hay = f"{row['prompt']} {row['analysis']} {row['qtype']} {row['level']}".lower()
            matched: list[str] = []
            for t in en_terms:
                if t in hay:
                    matched.append(t)
            for t in zh_terms:
                if t in hay:
                    matched.append(t)
            item = {
                "id": int(row["id"]),
                "year": str(row["year"]),
                "month": str(row["month"]),
                "level": str(row["level"]),
                "paper": str(row["paper"]),
                "qtype": str(row["qtype"]),
                "qnum": str(row["qnum"]),
                "prompt": str(row["prompt"]),
                "options": str(row["options"]),
                "answer": str(row["answer"]),
                "analysis": str(row["analysis"]),
                "short_snippet": str(row["short_snippet"]),
                "matched_keywords": matched,
                "match_count": len(matched),
            }
            scored.append((len(matched), str(row["year"]), str(row["month"]), -int(row["id"]), item))

    # Sort descending by match count, then newest year/month first, then lowest id.
    scored.sort(key=lambda tup: (tup[0], tup[1], tup[2], tup[3]), reverse=True)
    return [tup[4] for tup in scored[:limit]]


def lookup_word(
    word: str,
    data_home: Optional[Union[str, Path]] = None,
) -> Optional[dict[str, Any]]:
    """Look up a CET word (with lightweight lemma fallback) and its SRS progress."""
    raw = (word or "").strip().lower()
    if not raw:
        return None

    resolved_home = get_data_home(override=data_home)
    candidates = _generate_lemma_candidates(raw) or [raw]

    with contextlib.closing(_open_content_db(resolved_home)) as content_conn:
        ph = ",".join("?" for _ in candidates)
        rows = content_conn.execute(f"SELECT * FROM words WHERE word IN ({ph})", candidates).fetchall()
        if not rows:
            return None
        row_map = {str(r["word"]): r for r in rows}
        chosen: Optional[sqlite3.Row] = None
        for cand in candidates:
            if cand in row_map:
                chosen = row_map[cand]
                break
        if chosen is None:
            return None
        payload = _row_to_word_dict(chosen)

    progress_data = {
        "seen_count": 0,
        "used_count": 0,
        "stage": 0,
        "last_seen_at": "",
        "last_used_at": "",
        "next_due_at": "",
    }
    progress_path = get_progress_db_path(resolved_home)
    if progress_path.is_file():
        with contextlib.closing(init_progress_db(progress_path)) as progress_conn:
            prow = progress_conn.execute(
                """
                SELECT seen_count, used_count, stage, last_seen_at, last_used_at, next_due_at
                FROM word_progress
                WHERE word = ?
                """,
                (payload["word"],),
            ).fetchone()
            if prow is not None:
                progress_data = {
                    "seen_count": int(prow["seen_count"]),
                    "used_count": int(prow["used_count"]),
                    "stage": int(prow["stage"]),
                    "last_seen_at": str(prow["last_seen_at"]),
                    "last_used_at": str(prow["last_used_at"]),
                    "next_due_at": str(prow["next_due_at"]),
                }

    payload["progress"] = progress_data
    return payload


def get_study_stats(data_home: Optional[Union[str, Path]] = None) -> dict[str, Any]:
    """Return content database and spaced-repetition progress statistics."""
    resolved_home = get_data_home(override=data_home)
    cfg = load_config(resolved_home)
    now_iso = _now_utc().isoformat()

    with contextlib.closing(_open_content_db(resolved_home)) as content_conn:
        total_words = int(content_conn.execute("SELECT COUNT(*) FROM words").fetchone()[0])
        cet4_words = int(content_conn.execute("SELECT COUNT(*) FROM words WHERE in_cet4 = 1").fetchone()[0])
        cet6_words = int(content_conn.execute("SELECT COUNT(*) FROM words WHERE in_cet6 = 1").fetchone()[0])
        high_freq_words = int(
            content_conn.execute("SELECT COUNT(*) FROM words WHERE cet4_tier = 'high'").fetchone()[0]
        )
        exam_points = int(content_conn.execute("SELECT COUNT(*) FROM exam_points").fetchone()[0])
        exam_items = int(content_conn.execute("SELECT COUNT(*) FROM exam_items").fetchone()[0])
        fts_enabled = _is_fts_enabled(content_conn)

    seen_words = 0
    used_words = 0
    mastered_words = 0
    due_words = 0
    total_seen_events = 0
    total_used_events = 0
    conversations = 0
    paused_conversations = 0
    stages = {str(s): 0 for s in range(len(LEITNER_INTERVALS_DAYS))}

    with contextlib.closing(init_progress_db(get_progress_db_path(resolved_home))) as progress_conn:
        agg = progress_conn.execute(
            """
            SELECT
                SUM(CASE WHEN seen_count > 0 THEN 1 ELSE 0 END) AS seen_words,
                SUM(CASE WHEN used_count > 0 THEN 1 ELSE 0 END) AS used_words,
                SUM(CASE WHEN stage >= 4 THEN 1 ELSE 0 END) AS mastered_words,
                SUM(CASE WHEN seen_count > 0 AND next_due_at != '' AND next_due_at <= ? THEN 1 ELSE 0 END) AS due_words,
                COALESCE(SUM(seen_count), 0) AS total_seen,
                COALESCE(SUM(used_count), 0) AS total_used
            FROM word_progress
            """,
            (now_iso,),
        ).fetchone()
        if agg is not None:
            seen_words = int(agg["seen_words"] or 0)
            used_words = int(agg["used_words"] or 0)
            mastered_words = int(agg["mastered_words"] or 0)
            due_words = int(agg["due_words"] or 0)
            total_seen_events = int(agg["total_seen"] or 0)
            total_used_events = int(agg["total_used"] or 0)

        for row in progress_conn.execute("SELECT stage, COUNT(*) AS cnt FROM word_progress GROUP BY stage"):
            stages[str(int(row["stage"]))] = int(row["cnt"])

        c_agg = progress_conn.execute(
            """
            SELECT
                COUNT(*) AS convs,
                SUM(CASE WHEN paused = 1 THEN 1 ELSE 0 END) AS paused_convs
            FROM conversation_state
            """
        ).fetchone()
        if c_agg is not None:
            conversations = int(c_agg["convs"] or 0)
            paused_conversations = int(c_agg["paused_convs"] or 0)

    return {
        "data_home": str(resolved_home),
        "total_words": total_words,
        "cet4_words": cet4_words,
        "cet6_words": cet6_words,
        "high_freq_words": high_freq_words,
        "exam_points": exam_points,
        "exam_items": exam_items,
        "fts_enabled": fts_enabled,
        "seen_words": seen_words,
        "used_words": used_words,
        "mastered_words": mastered_words,
        "due_words": due_words,
        "total_seen_events": total_seen_events,
        "total_used_events": total_used_events,
        "stages": stages,
        "conversations": conversations,
        "paused_conversations": paused_conversations,
        "config": {
            "exam_track": cfg.get("exam_track"),
            "native_language": cfg.get("native_language"),
            "min_cefr": cfg.get("min_cefr"),
        },
    }


def _build_quiz(
    count: int = 5,
    track: Optional[str] = None,
    data_home: Optional[Union[str, Path]] = None,
) -> dict[str, Any]:
    resolved_home = get_data_home(override=data_home)
    cfg = load_config(resolved_home)
    active_track = str(track or cfg.get("exam_track", "cet4-first")).strip().lower()
    now = _now_utc()

    with contextlib.closing(_open_content_db(resolved_home)) as content_conn:
        with contextlib.closing(init_progress_db(get_progress_db_path(resolved_home))) as progress_conn:
            words = _select_candidate_words(
                content_conn=content_conn,
                progress_conn=progress_conn,
                cfg=cfg,
                count=max(1, int(count)),
                conversation_id="quiz",
                turn_count=int(now.timestamp()) // 60,
                recent_words=[],
                exclude_words=set(),
                topic_concepts=set(),
                zh_terms=[],
                now=now,
                track_override=active_track,
            )

    return {
        "track": active_track,
        "native_language": str(cfg.get("native_language", "zh-CN")),
        "count": len(words),
        "words": words,
    }


def _parse_bool(raw: str) -> bool:
    low = raw.strip().lower()
    if low in {"true", "1", "yes", "on"}:
        return True
    if low in {"false", "0", "no", "off"}:
        return False
    raise ValueError(f"Invalid boolean value: {raw!r}")


def _apply_config_updates(cfg: dict[str, Any], pairs: list[str]) -> dict[str, Any]:
    # Read strictly from config.default.json via repo root for canonical types
    default_path = get_repo_root() / "config.default.json"
    with default_path.open("r", encoding="utf-8-sig") as fh:
        canonical_defaults = json.load(fh)
    if not isinstance(canonical_defaults, dict):
        raise ValueError("config.default.json must contain a JSON object")

    updated = dict(cfg)
    for pair in pairs:
        if "=" not in pair:
            raise ValueError(f"Expected KEY=VALUE, got {pair!r}")
        key, raw_val = pair.split("=", 1)
        key = key.strip()
        raw_val = raw_val.strip()
        if key not in canonical_defaults:
            raise ValueError(f"Unknown config key: {key!r}")

        template_val = canonical_defaults[key]
        if isinstance(template_val, bool):
            val: Any = _parse_bool(raw_val)
        elif isinstance(template_val, int):
            val = int(raw_val)
            if val < 1:
                raise ValueError(f"{key} must be >= 1, got {val}")
        else:
            val = raw_val
            if key == "exam_track":
                val = val.lower()
                if val not in VALID_EXAM_TRACKS:
                    raise ValueError(f"exam_track must be one of {sorted(VALID_EXAM_TRACKS)}")
            elif key == "min_cefr":
                val = val.upper()
                if val not in CEFR_RANK:
                    raise ValueError(f"min_cefr must be one of {sorted(CEFR_RANK)}")
            elif not val:
                raise ValueError(f"{key} must be non-empty")

        updated[key] = val
    return updated


def main(argv: Optional[list[str]] = None) -> int:
    _reconfigure_utf8_stdio()

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--data-home",
        default=argparse.SUPPRESS,
        help="Override persistent data directory (defaults to CET_COACH_HOME or ~/.cet-english-coach).",
    )
    common.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        default=argparse.SUPPRESS,
        help="Emit machine-readable JSON output.",
    )

    parser = argparse.ArgumentParser(
        prog="coach_engine",
        description="Deterministic CET-4/6 English Coach engine, SRS tracker, and CLI.",
    )
    parser.add_argument("--data-home", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--json", action="store_true", dest="as_json", default=False, help=argparse.SUPPRESS)

    subparsers = parser.add_subparsers(dest="command", required=True)

    p_session = subparsers.add_parser("session-pack", parents=[common], help="Build SessionStart warmup pool.")
    p_session.add_argument("--conversation-id", default="default")
    p_session.add_argument("--topic", default="")
    p_session.add_argument("--count", type=int, default=None)

    p_turn = subparsers.add_parser("turn", parents=[common], help="Build per-turn vocabulary pack.")
    p_turn.add_argument("--text", default=None)
    p_turn.add_argument("--conversation-id", default="default")

    p_lookup = subparsers.add_parser("lookup", parents=[common], help="Look up a CET word and progress.")
    p_lookup.add_argument("word")

    p_search = subparsers.add_parser("search-exam", parents=[common], help="Search imported CET exam items.")
    p_search.add_argument("query")
    p_search.add_argument("--limit", type=int, default=3)

    p_quiz = subparsers.add_parser("quiz", parents=[common], help="Generate a quick CET drill.")
    p_quiz.add_argument("--count", type=int, default=5)
    p_quiz.add_argument("--track", default=None)

    subparsers.add_parser("stats", parents=[common], help="Show database and spaced-repetition stats.")

    p_config = subparsers.add_parser("config", parents=[common], help="Show or update configuration.")
    p_config.add_argument("--show", action="store_true")
    p_config.add_argument("--set", dest="set_pairs", action="extend", nargs="+", default=[], metavar="KEY=VALUE")

    p_import = subparsers.add_parser("import", parents=[common], help="Import custom CSV/JSON datasets.")
    p_import.add_argument("paths", nargs="+", metavar="PATH")

    args = parser.parse_args(argv)
    data_home = getattr(args, "data_home", None)
    as_json = bool(getattr(args, "as_json", False))

    if args.command == "session-pack":
        res = build_session_warmup(
            conversation_id=args.conversation_id,
            data_home=data_home,
            topic=args.topic,
            count=args.count,
        )
        if as_json:
            print(json.dumps(res, ensure_ascii=False))
        elif res["text"]:
            print(res["text"])
        return 0

    if args.command == "turn":
        user_text = args.text
        if user_text is None:
            user_text = sys.stdin.read() if not sys.stdin.isatty() else ""
        res = build_turn_pack(
            user_text=user_text,
            conversation_id=args.conversation_id,
            data_home=data_home,
        )
        if as_json:
            print(json.dumps(res, ensure_ascii=False))
        elif res["text"]:
            print(res["text"])
        return 0

    if args.command == "lookup":
        res = lookup_word(args.word, data_home=data_home)
        if res is None:
            if as_json:
                print(json.dumps({"found": False, "word": args.word}, ensure_ascii=False))
            else:
                print(f"Word not found: {args.word}")
            return 1
        if as_json:
            print(json.dumps(res, ensure_ascii=False))
        else:
            phone = f" /{res['usphone']}/" if res.get("usphone") else ""
            cefr = f" [{res['cefr']}]" if res.get("cefr") else ""
            prog = res["progress"]
            print(
                f"{res['word']}{phone}{cefr} - {res['full_gloss_zh'] or res['gloss_zh']} "
                f"(seen={prog['seen_count']}, used={prog['used_count']}, stage={prog['stage']})"
            )
        return 0

    if args.command == "search-exam":
        hits = search_exam(args.query, limit=args.limit, data_home=data_home)
        if as_json:
            print(json.dumps(hits, ensure_ascii=False))
        elif not hits:
            print("No matching exam items found.")
        else:
            for idx, item in enumerate(hits, 1):
                tag = f"{item['level']}-{item['year']}.{item['month']}".strip("-.")
                print(f"{idx}. [{tag}] {item['short_snippet'] or item['prompt']}")
        return 0

    if args.command == "quiz":
        res = _build_quiz(count=args.count, track=args.track, data_home=data_home)
        if as_json:
            print(json.dumps(res, ensure_ascii=False))
        else:
            use_zh = res["native_language"].lower().startswith("zh")
            for idx, item in enumerate(res["words"], 1):
                cefr = f" [{item['cefr']}]" if item.get("cefr") else ""
                if use_zh:
                    gloss = _format_short_gloss(item.get("gloss_zh", ""), max_chars=12)
                    print(f"{idx}. {item['word']}{cefr} - {gloss}")
                else:
                    print(f"{idx}. {item['word']}{cefr}")
        return 0

    if args.command == "stats":
        res = get_study_stats(data_home=data_home)
        if as_json:
            print(json.dumps(res, ensure_ascii=False))
        else:
            print(
                f"Words: {res['total_words']} (CET4={res['cet4_words']}, CET6={res['cet6_words']}, "
                f"high_freq={res['high_freq_words']}) | Exam items: {res['exam_items']}\n"
                f"Progress: seen={res['seen_words']}, used={res['used_words']}, "
                f"due={res['due_words']}, mastered={res['mastered_words']} | "
                f"Conversations: {res['conversations']} (paused={res['paused_conversations']})"
            )
        return 0

    if args.command == "config":
        cfg = load_config(data_home)
        if args.set_pairs:
            try:
                cfg = _apply_config_updates(cfg, args.set_pairs)
            except ValueError as exc:
                print(f"Config error: {exc}", file=sys.stderr)
                return 2
            save_config(cfg, data_home)
        if as_json:
            print(json.dumps(cfg, ensure_ascii=False))
        else:
            for k, v in cfg.items():
                print(f"{k}={json.dumps(v, ensure_ascii=False)}")
        return 0

    if args.command == "import":
        summary = build_database(
            data_home=data_home,
            extra_sources=args.paths,
            copy_to_custom=True,
        )
        if as_json:
            print(json.dumps(summary, ensure_ascii=False))
        else:
            print(
                f"Imported into {summary['db_path']}: words={summary['words']} "
                f"(high_freq={summary['high_freq_words']}), "
                f"exam_points={summary['exam_points']}, exam_items={summary['exam_items']}"
            )
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
