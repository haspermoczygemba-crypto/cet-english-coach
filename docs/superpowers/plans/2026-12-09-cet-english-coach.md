# CET-4/6 English Coach Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a privacy-clean, MIT-licensed, zero-dependency Python + SQLite CET-4/6 English coaching repository (`cet-english-coach/`) with native adapters for Antigravity (text + live Voice Mode), Claude Code, and Codex / Universal Agents, plus a one-command cross-platform installer and full local data deployment.

**Architecture:** One pure-Python standard-library core (`core/`) compiles builtin starter data and user-imported CSV/JSON datasets into `~/.cet-english-coach/cet_coach.sqlite` and tracks spaced-repetition progress in `~/.cet-english-coach/progress.sqlite`. Thin agent adapters under `adapters/` deliver ultra-low-token context (~80–120 tokens/turn via Antigravity `PreInvocation` + `SessionStart` hooks and Claude Code `UserPromptSubmit` hook; 1-call `session-pack` + optional stdio MCP for Codex/Universal), while a dynamic language-agnostic `AGENTS.md` lets the LLM handle natural 2–4 word weaving, Voice Mode spoken formatting, grammar tips, and native-language translation of hard phrases/long sentences.

**Tech Stack:** Python 3.9+ standard library (`sqlite3`, `json`, `csv`, `re`, `pathlib`, `argparse`, `urllib.request`, `unittest`), SQLite FTS5 (with `LIKE` fallback), Antigravity Plugin/Hook protojson contract, JSON-RPC 2.0 stdio MCP.

**Spec:** `docs/superpowers/specs/2026-12-09-cet-english-coach-design.md`

## Global Constraints

- **Runtime:** Python 3.9+ stdlib only; zero external `pip` dependencies (including tests via `python -m unittest`).
- **Latency & Fail-Open:** Hook commands must finish in `< 100ms` (target 20–40ms) and always emit valid JSON (default `{}`) with exit code `0` on unexpected errors; force UTF-8 stdio on Windows.
- **Token Budgets ("Small & Sharp"):** Always-on `rules/AGENTS.md` ≤ ~160 tokens (≤ 750 chars, plain Markdown with NO YAML frontmatter); `SessionStart` warm-up ≤ ~90 tokens (1 compact line, 12 words); `PreInvocation` turn pack ≤ ~55 tokens (1 compact line `<= 220 chars`, plus optional 1 short exam ref line `<= 120 chars`); `SKILL.md` body ≤ 45 lines (0 body tokens until explicitly invoked).
- **Unified Persistent State:** All user state (`config.json`, `cet_coach.sqlite`, `progress.sqlite`, `custom_imports/`) lives in `~/.cet-english-coach/` (overridable via `CET_COACH_HOME`), never inside the Git repo or installed plugin folder.
- **Antigravity Contract:** `plugin.json` uses allowed keys only (`name`, `displayName`, `version`, `description`, `suggestedPrompts`); `hooks.json` sits directly at plugin root with hydrated verified Python path; `PreInvocation` gates on `invocationNum in (None, 0)`; `SKILL.md` frontmatter `name` equals `cet-coach`; never hand-edit `~/.gemini/config/config.json`.
- **Privacy & Licensing:** Pure MIT repo; zero personal paths (`C:\Users\...`, `/Users/...`, `/home/...`), usernames, API keys, commercial PDFs, or GPL-3.0 wordlists committed to Git.

## Review Focus

1. **Proto3 omitted `invocationNum` & missing `lastUserInput` on stdin:** Antigravity may omit `invocationNum` when `0` and may omit `lastUserInput`; `hook_adapter.py` must accept `None` or `0` as first invocation and fall back to bounded tail-reading `transcriptPath` (pinned in Task 4).
2. **UTF-8 BOM CSVs & overlapping subset files on Windows:** Chinese Excel-compatible CSVs carry UTF-8 BOM (`\ufeff`) and duplicate rows across subset files (e.g., 875-word subset + 3,162-word full table); `build_db.py` must read with `utf-8-sig`, deduplicate idempotently keeping richer metadata, and skip `.md` files (pinned in Task 2).
3. **Empty candidate pool for CET-6 / starter-only / `min_cefr=B2`:** Words without CEFR tags (`cefr == ""`) must pass `min_cefr` while `A1`/`A2`, `cefr_stopwords`, and `zero` tier (when `allow_zero_exam=False`) are excluded (pinned in Task 3).
4. **Non-Chinese `native_language` & Voice/Urgent mode leaks:** Turn Pack must omit `gloss_zh` when `native_language` does not start with `zh`, and pure-Chinese/code-heavy/paused inputs must not emit grammar-nagging packs (pinned in Task 3).
5. **Reinstall preserving user progress & privacy hygiene:** Running `install.py --force` must never overwrite `~/.cet-english-coach/progress.sqlite` or `custom_imports/`, and no repo file may leak local user paths or secrets (pinned in Tasks 1 & 6).

---

### Task 1: Project Scaffolding, Config, Builtin MIT Starter Data & Privacy Guard

**Files:**
- Create: `LICENSE`
- Create: `.gitignore`
- Create: `DATA_ATTRIBUTION.md`
- Create: `config.default.json`
- Create: `core/__init__.py`
- Create: `core/paths.py`
- Create: `data/builtin/sample_cet.json`
- Create: `data/builtin/cefr_stopwords.json`
- Create: `data/builtin/topic_keywords.json`
- Create: `data/custom/README.md`
- Create: `data/custom/sample_exam_items.csv`
- Test: `tests/test_privacy_and_config.py`

**Interfaces:**
- Produces in `core/paths.py`:
  - `get_repo_root() -> Path`
  - `get_data_home(override: Optional[str] = None) -> Path` (resolves `override`, then `CET_COACH_HOME` env var, then `~/.cet-english-coach`)
  - `get_content_db_path(data_home: Optional[Path] = None) -> Path`
  - `get_progress_db_path(data_home: Optional[Path] = None) -> Path`
  - `get_config_path(data_home: Optional[Path] = None) -> Path`
  - `load_config(data_home: Optional[Path] = None) -> dict` (merges `config.default.json` with user `config.json`)
  - `save_config(cfg: dict, data_home: Optional[Path] = None) -> Path`

- [ ] **Step 1: Write the failing test in `tests/test_privacy_and_config.py`**

Write `unittest.TestCase` assertions checking:
- `get_data_home()` honors `CET_COACH_HOME` and falls back to `~/.cet-english-coach`.
- `load_config()` returns all 10 required keys (`exam_track="cet4-first"`, `native_language="zh-CN"`, `min_cefr="B1"`, `words_per_turn=4`, `session_warmup_words=12`, `include_exam_snippet=True`, `exam_match_threshold=2`, `quiet_on_pure_chinese=True`, `allow_zero_exam=False`, `voice_mode_rules=True`) and merges user overrides from `save_config()`.
- `data/builtin/sample_cet.json` has `>= 100` unique lowercase words, each with non-empty `word`, `gloss_zh`, `in_cet4`/`in_cet6`, and `cefr` in `{"B1", "B2", "C1"}`.
- `test_no_personal_paths_or_secrets_in_repo`: walks every non-gitignored text file in the repo and asserts zero matches for `C:\Users\`, `/Users/`, `sk-`, or commercial PDF filenames.

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m unittest tests.test_privacy_and_config -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'core'`

- [ ] **Step 3: Create scaffolding, MIT starter data, and `core/paths.py`**

- Write standard MIT `LICENSE`, `.gitignore` (ignoring `*.sqlite`, `*.sqlite-*`, `__pycache__/`, `data/custom/*` except `!data/custom/README.md` and `!data/custom/sample_exam_items.csv`, `.pytest_cache/`), `DATA_ATTRIBUTION.md`, and `config.default.json`.
- Curate `data/builtin/sample_cet.json` with 100 high-utility B1/B2/C1 CET-4/6 words (covering software/tech, academic study, daily campus life, writing/argumentation) authored cleanly under MIT, `data/builtin/cefr_stopwords.json` (~120 basic A1/A2 function/common words such as `would`, `work`, `study`, `time`, `make`, `get`, `author`, `student`), and `data/builtin/topic_keywords.json` (12 compact CN/EN domain buckets mapping everyday coding/study/PPT/CAD/campus terms to CET concepts).
- Write `data/custom/README.md` (documenting supported CSV/JSON schemas and `--import-data` usage) and 3 original MIT sample rows in `data/custom/sample_exam_items.csv`.
- Implement `core/__init__.py` and `core/paths.py` matching the exact interface above.

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m unittest tests.test_privacy_and_config -v`
Expected: PASS (all tests OK)

- [ ] **Step 5: Initialize git repo and commit**

Run: `git init && git add . && git commit -m "feat: scaffold cet-english-coach config, starter data, and privacy checks"`

---

### Task 2: SQLite Content Compiler (`core/build_db.py`)

**Files:**
- Create: `core/build_db.py`
- Test: `tests/test_build_db.py`

**Interfaces:**
- Consumes: `core/paths.py` (`get_repo_root`, `get_data_home`, `get_content_db_path`)
- Produces in `core/build_db.py`:
  - `detect_csv_kind(headers: list[str]) -> str` (`"cet_freq"` | `"cet_freq_secondary"` | `"exam_points"` | `"exam_items"` | `"unknown"`)
  - `build_database(data_home: Optional[Path] = None, extra_sources: Optional[list[Path]] = None, copy_to_custom: bool = False) -> dict` (returns summary counts: `words`, `high_freq_words`, `exam_points`, `exam_items`, `fts_enabled`, `db_path`)
  - `main(argv: Optional[list[str]] = None) -> int` (`--data-home`, `--import` repeatable, `--copy-imports`)

- [ ] **Step 1: Write failing tests in `tests/test_build_db.py`**

Test using temporary directories (`tempfile.TemporaryDirectory`):
- `test_builtin_only_build`: builds DB with zero custom files; asserts `words >= 100`, `cet_coach.sqlite` exists, stopwords get penalized, and repeated builds are idempotent.
- `test_utf8_bom_csv_and_subset_dedup`: creates UTF-8 BOM (`utf-8-sig`) mock files matching all 4 CSV schemas (`01` full freq table including an `A1` word, a `超纲` freq=20 word, and a `零真题` freq=0 word; `02` 875 subset overlapping `01`; `04` exam points; `总表` + overlapping `仅四级` exam items) plus mock `CET4_T.json`/`CET6_T.json` AND a `README.md` file. Asserts:
  - `.md` file is ignored without error;
  - `超纲` freq=20 word is inserted with `in_cet4 == 1`, `in_syllabus == "超纲"`, `cet4_tier == "high"`;
  - `零真题` word has `cet4_tier == "zero"`;
  - overlapping rows from `02` and `仅四级` are deduplicated cleanly;
  - JSON phonetics (`usphone`, `ukphone`) merge onto matching CSV words without overwriting `cet4_freq` or `cefr`;
  - FTS5 (or fallback table) finds inserted exam items and words.

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m unittest tests.test_build_db -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'core.build_db'`

- [ ] **Step 3: Implement `core/build_db.py`**

- Build tables `words`, `exam_points`, `exam_items`, plus `words_fts` and `exam_items_fts` wrapped in FTS5 capability detection (gracefully setting `fts_enabled = False` if SQLite lacks FTS5).
- Sniff CSV headers after reading with `encoding="utf-8-sig"` and normalize `word = raw.strip().lower()` (keeping only alphabetic/hyphenated single words).
- Merge order: builtin `sample_cet.json` → custom JSON wordlists (`CET4_T`/`CET6_T` filename or field detection) → full/subset frequency CSVs (keeping max `cet4_freq`, non-empty `cefr`, richest `gloss_zh` truncated cleanly to ≤ 40 chars for inline gloss + full text in `full_gloss_zh`) → secondary frequency CSV → `exam_points` CSV → `exam_items` CSV (deduplicated on `(paper, qtype, qnum)`).
- Compute `priority_score` rewarding `cet4_tier == 'high'` and `cefr in ('B1', 'B2', 'C1')`, penalizing `A1`/`A2` and `cefr_stopwords.json`, and building atomically via temp file + `os.replace` so running hooks never read a half-written DB.

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m unittest tests.test_build_db -v`
Expected: PASS

- [ ] **Step 5: Commit**

Run: `git add core/build_db.py tests/test_build_db.py && git commit -m "feat: add SQLite content compiler with CSV/JSON deduplication"`

---

### Task 3: Deterministic Coach Engine, Spaced Repetition & CLI (`core/coach_engine.py`)

**Files:**
- Create: `core/coach_engine.py`
- Test: `tests/test_coach_engine.py`

**Interfaces:**
- Consumes: `core/paths.py` (`load_config`, `save_config`, `get_content_db_path`, `get_progress_db_path`), `core/build_db.py` (`build_database`)
- Produces in `core/coach_engine.py`:
  - `init_progress_db(progress_db: Path) -> sqlite3.Connection`
  - `classify_input(text: str) -> dict` (returns `kind`: `"english_or_mixed"|"pure_chinese"|"code_heavy"`, `intent`: `"pause"|"resume"|None`, `en_tokens`: `list[str]`, `zh_terms`: `list[str]`)
  - `build_session_warmup(conversation_id: str, data_home: Optional[Path] = None, topic: str = "", count: Optional[int] = None) -> dict` (returns `{"text": str, "words": list[dict], "exam_points": list[dict]}`)
  - `build_turn_pack(user_text: str, conversation_id: str, data_home: Optional[Path] = None) -> dict` (returns `{"text": str, "skipped": bool, "reason": str, "words": list[dict], "used_words": list[str], "exam_ref": Optional[dict]}`)
  - `search_exam(query: str, limit: int = 3, data_home: Optional[Path] = None) -> list[dict]`
  - `lookup_word(word: str, data_home: Optional[Path] = None) -> Optional[dict]`
  - `get_study_stats(data_home: Optional[Path] = None) -> dict`
  - `main(argv: Optional[list[str]] = None) -> int` (subcommands: `session-pack`, `turn`, `lookup`, `search-exam`, `quiz`, `stats`, `config`, `import`)

- [ ] **Step 1: Write failing tests in `tests/test_coach_engine.py`**

Test against a temp `data_home` built via `build_database()`:
- `test_turn_pack_selects_b1_b2_and_skips_a1_stopwords_and_zero_tier`: asserts `would`/`work` (`A1`/stopword) and `zero`-tier words never appear; asserts single-line format `[CET lang=zh-CN] ...` stays `<= 220` chars (~55 tokens, without exam ref) and execution time `< 100ms`.
- `test_cet6_unlabeled_words_pass_min_cefr_b2`: with `exam_track="cet6-only"` and `min_cefr="B2"`, asserts unlabeled CET-6 words (`cefr == ""`) still return non-empty results.
- `test_user_vocab_usage_and_spaced_repetition`: passing `"We need to consolidate and implement this compatible module"` logs `consolidate` as `used_count >= 1` and advances `stage >= 1` in `progress.sqlite`; subsequent turn does not immediately repeat words from `recent_words_json`.
- `test_pause_resume_and_pure_chinese_and_code_heavy`: asserts `"暂停四六级"` sets `paused=1` and subsequent turns skip; `"恢复四六级"` re-enables; pure Chinese with `quiet_on_pure_chinese=True` returns `skipped=True` (quiet); message with >65% fenced code block returns `skipped=True`.
- `test_non_chinese_native_language_omits_gloss_zh`: sets `native_language="ja"` and asserts no Chinese characters from `gloss_zh` appear in `build_turn_pack()["text"]`.
- `test_exam_snippet_threshold_prevents_irrelevant_quotes`: asserts unrelated query returns `exam_ref is None`; query matching `>= 2` keywords from a seeded exam row returns a concise `exam_ref`.

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m unittest tests.test_coach_engine -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'core.coach_engine'`

- [ ] **Step 3: Implement `core/coach_engine.py`**

- Enforce UTF-8 stdio reconfigure at startup.
- Implement `classify_input()` stripping fenced code blocks/URLs before counting English prose tokens vs CJK chars; detect explicit CN/EN pause/resume phrases.
- Implement lightweight English lemma normalization (`-ies -> -y`, `-es`, `-s`, `-ed`, `-ing`) and CJK 2-char sliding bigrams + `topic_keywords.json` expansion.
- Score candidates cleanly combining topic keyword overlap + Leitner due-date urgency (`next_due_at <= now`) + `exam_track` tier weight (`cet4-first` blends high-freq CET-4 + due review + occasional CET-6 stretch) while excluding `recent_words_json`, `cefr_stopwords`, `A1`/`A2` (when `min_cefr >= B1`), and `zero` tier (unless `allow_zero_exam=True`), keeping unlabeled `cefr == ""` eligible.
- Omit `gloss_zh` in rendered prompt packs whenever `not native_language.lower().startswith("zh")`.
- Expose all CLI subcommands cleanly (`--json` option for programmatic callers, human-readable text default).

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m unittest tests.test_coach_engine -v`
Expected: PASS

- [ ] **Step 5: Commit**

Run: `git add core/coach_engine.py tests/test_coach_engine.py && git commit -m "feat: implement fast local CET coach engine, spaced repetition, and CLI"`

---

### Task 4: Hook Adapters (`core/hook_adapter.py`) & Zero-Dependency Stdio MCP Server (`core/mcp_server.py`)

**Files:**
- Create: `core/hook_adapter.py`
- Create: `core/mcp_server.py`
- Test: `tests/test_hooks.py`
- Test: `tests/test_mcp_server.py`

**Interfaces:**
- Consumes: `core/coach_engine.py` (`build_session_warmup`, `build_turn_pack`, `search_exam`, `get_study_stats`)
- Produces in `core/hook_adapter.py`:
  - `handle_antigravity_session_start(payload: dict, data_home: Optional[Path] = None) -> dict` (strict protojson `{"injectSteps": [{"systemMessage": {"systemMessage": "..."}}]}` or `{}`)
  - `handle_antigravity_pre_invocation(payload: dict, data_home: Optional[Path] = None) -> dict` (returns `{}` unless `payload.get("invocationNum") in (None, 0)`; reads `lastUserInput` with bounded `transcriptPath` reverse-tail fallback)
  - `handle_claude_user_prompt(payload: dict, data_home: Optional[Path] = None) -> dict` (`{"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": "..."}}` or `{}`)
  - `main(argv: Optional[list[str]] = None) -> int` (subcommands `antigravity-session-start`, `antigravity-pre-invocation`, `claude-prompt`; fails open to `{}` + exit `0` on any exception)
- Produces in `core/mcp_server.py`:
  - `handle_rpc_message(msg: dict, data_home: Optional[Path] = None) -> Optional[dict]` (supports `initialize`, `notifications/initialized`, `tools/list`, `tools/call` for `cet_session_pack`, `cet_turn_pack`, `cet_search_exam`, `cet_study_stats`)
  - `serve_stdio(data_home: Optional[Path] = None) -> int` (supports both `Content-Length` framed and newline-delimited JSON-RPC over stdin/stdout)

- [ ] **Step 1: Write failing tests in `tests/test_hooks.py` and `tests/test_mcp_server.py`**

- In `tests/test_hooks.py`:
  - `test_pre_invocation_omitted_or_zero_fires_and_nonzero_skips`: verifies `invocationNum` omitted (`None`) and `0` both return valid `{"injectSteps": [{"systemMessage": {"systemMessage": ...}}]}` with ONLY `"injectSteps"` top-level key, while `invocationNum: 1` returns `{}`.
  - `test_pre_invocation_transcript_fallback`: omits `lastUserInput` and points `transcriptPath` to a temp JSONL file containing a user message; verifies fallback extraction works.
  - `test_session_start_seeds_recent_words`: calls `SessionStart` then Turn-1 `PreInvocation` with the same `conversationId`; verifies Turn-1 words do not duplicate SessionStart words.
  - `test_malformed_stdin_fails_open`: invokes `core/hook_adapter.py` via `subprocess.run` with broken JSON stdin; asserts exit code `0` and stdout `{}`.
  - `test_claude_user_prompt_hook`: verifies `hookSpecificOutput.hookEventName == "UserPromptSubmit"` and non-empty `additionalContext`.
- In `tests/test_mcp_server.py`:
  - Verifies `initialize`, `tools/list` (4 tools), and `tools/call` for `cet_session_pack`, `cet_turn_pack`, `cet_search_exam`, and `cet_study_stats` via `handle_rpc_message` AND end-to-end subprocess stdio round-trip.

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m unittest tests.test_hooks tests.test_mcp_server -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `core/hook_adapter.py` and `core/mcp_server.py`**

- In `core/hook_adapter.py`: strictly emit only allowed Antigravity protojson keys (`injectSteps` -> `systemMessage.systemMessage`); cap reverse-tail read of `transcriptPath` to 64 KB for `< 100ms` latency; wrap `main()` in a fail-open `try/except`.
- In `core/mcp_server.py`: implement clean JSON-RPC 2.0 dispatcher over `core/coach_engine.py` supporting both newline JSON-RPC (standard MCP stdio transport) and `Content-Length` framing.

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m unittest tests.test_hooks tests.test_mcp_server -v`
Expected: PASS

- [ ] **Step 5: Commit**

Run: `git add core/hook_adapter.py core/mcp_server.py tests/test_hooks.py tests/test_mcp_server.py && git commit -m "feat: add Antigravity/Claude hook adapters and stdio MCP server"`

---

### Task 5: Dynamic Coaching Rules, Multi-Agent Adapters & On-Demand Skill

**Files:**
- Create: `core/rules_template.md`
- Create: `adapters/antigravity/plugin.json`
- Create: `adapters/antigravity/hooks.json.tmpl`
- Create: `adapters/antigravity/rules/AGENTS.md`
- Create: `adapters/antigravity/skills/cet-coach/SKILL.md`
- Create: `adapters/claude-code/settings.hooks.json.tmpl`
- Create: `adapters/claude-code/CLAUDE.snippet.md`
- Create: `adapters/claude-code/skills/cet-coach/SKILL.md`
- Create: `adapters/codex-universal/AGENTS.snippet.md`
- Create: `adapters/codex-universal/mcp_config.snippet.json.tmpl`
- Create: `adapters/codex-universal/skills/cet-coach/SKILL.md`
- Test: `tests/test_adapters.py`

**Interfaces:**
- Consumes: CLI contracts in `core/hook_adapter.py` and `core/coach_engine.py`
- Produces: Template files hydrated by `install.py` (`{{PYTHON_EXE}}`, `{{CORE_DIR}}`, `{{DATA_HOME}}` placeholders).

- [ ] **Step 1: Write failing tests in `tests/test_adapters.py`**

Verify:
- `adapters/antigravity/plugin.json` parses as JSON and contains ONLY allowed top-level keys (`name`, `displayName`, `version`, `description`, `suggestedPrompts`), with `name == "cet-english-coach"` and `len(suggestedPrompts) == 3`.
- `adapters/antigravity/rules/AGENTS.md` and `core/rules_template.md` have **no YAML frontmatter** (do not start with `---`), stay `<= 750` chars (~160 tokens hard cap), and include all key directives (natural AI logic first / no robotic stuffing, 2–4 words, LLM-native translation for hard phrases & long sentences, brief CET Tip, Voice Mode spoken formatting, pure-native quiet respect).
- Every `adapters/*/skills/cet-coach/SKILL.md` has valid YAML frontmatter with `name: cet-coach`, non-empty `description`, and concise body `<= 45` lines.
- `hooks.json.tmpl`, `settings.hooks.json.tmpl`, and `mcp_config.snippet.json.tmpl` parse as valid JSON once `{{PYTHON_EXE}}` / `{{CORE_DIR}}` placeholders are substituted with JSON-escaped paths.

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m unittest tests.test_adapters -v`
Expected: FAIL with `FileNotFoundError`

- [ ] **Step 3: Author `core/rules_template.md` and all three adapter bundles**

- Keep `core/rules_template.md` ultra-lean (`<= 750` chars / ~160 tokens, ~6–8 terse lines), language-agnostic (honoring `lang=` from `[CET lang=...]` or user's native language), explicitly forbidding robotic word stuffing, preserving exact code/identifiers, switching to spoken-friendly output in Voice Mode (no Markdown/phonetics/brackets), and respecting quiet/urgent native-language requests.
- Copy the exact same concise rule text into `adapters/antigravity/rules/AGENTS.md`, `adapters/claude-code/CLAUDE.snippet.md`, and `adapters/codex-universal/AGENTS.snippet.md` (with a 1-line Session-Pack note in the Codex/Universal snippet).
- Write `adapters/antigravity/skills/cet-coach/SKILL.md`, `adapters/claude-code/skills/cet-coach/SKILL.md`, and `adapters/codex-universal/skills/cet-coach/SKILL.md` (Codex/Universal includes the 1-call `session-pack` workflow + on-demand essay critique, CN→EN translation drill, real-exam search, progress stats, config toggles, and runtime CSV/JSON import).

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m unittest tests.test_adapters -v`
Expected: PASS

- [ ] **Step 5: Commit**

Run: `git add core/rules_template.md adapters/ tests/test_adapters.py && git commit -m "feat: add Antigravity, Claude Code, and Codex/Universal adapters"`

---

### Task 6: Cross-Platform Installer (`install.py`), Bilingual `README.md`, Local Deploy & Full Verification

**Files:**
- Create: `install.py`
- Create: `README.md`
- Test: `tests/test_install.py`

**Interfaces:**
- Consumes: `core/build_db.py`, `core/paths.py`, `adapters/**`
- Produces in `install.py`:
  - `install_target(target: str, data_home: Path, dest: Optional[Path] = None, import_paths: Optional[list[Path]] = None, native_lang: Optional[str] = None, exam_track: Optional[str] = None, force: bool = False, dry_run: bool = False) -> dict`
  - `fetch_open_wordlists(data_home: Path) -> list[Path]` (optional opt-in `--fetch-open-wordlists` downloading community CET-4/6 JSON directly into `~/.cet-english-coach/custom_imports/` with clear GPL-3.0 upstream notice, never into Git)
  - `main(argv: Optional[list[str]] = None) -> int`

- [ ] **Step 1: Write failing tests in `tests/test_install.py`**

Using temp directories for `HOME` / `data_home` / `dest`:
- `test_install_antigravity_hydrates_hooks_and_preserves_progress`: installs `--target antigravity`, verifies `plugin.json`, `hooks.json` (valid JSON with resolved `sys.executable`), `rules/AGENTS.md`, `skills/cet-coach/SKILL.md`, `scripts/hook_adapter.py`, and `cet_coach.sqlite` in `data_home`; writes a dummy row into `progress.sqlite`, re-runs with `--force`, and asserts the progress row is untouched!
- `test_install_codex_and_claude_and_universal`: tests installing `--target codex`, `--target claude`, and `--target universal --dest <tmp>`, checking generated skill folders, snippets, and valid JSON configs.
- `test_install_with_import_data`: passes `--import-data` with a temp mock CSV, verifies rows land in `data_home/cet_coach.sqlite` while the Git repo remains completely untouched.

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m unittest tests.test_install -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'install'`

- [ ] **Step 3: Implement `install.py` and bilingual `README.md`**

- Implement `install.py` using stdlib only (`shutil`, `json`, `urllib.request`, `argparse`, `sys`, `pathlib`); copy `core/` + `data/builtin/` + `config.default.json` into each self-contained target bundle (or shared `~/.cet-english-coach/runtime/`), hydrate `hooks.json` with properly JSON-escaped `sys.executable` and relative script paths, run `build_database(..., copy_to_custom=True)` into `data_home`, save `--native-lang` / `--track` into `data_home/config.json` without clobbering existing `progress.sqlite`, and never touch Antigravity's `config.json`.
- Write a clean, welcoming bilingual `README.md` (Simplified Chinese + English) with: what it does, token-efficiency architecture diagram, 1-command install for Antigravity / Claude Code / Codex / Universal + MCP, how to import personal CET-4/6 CSV/JSON wordlists & past-exam sets, Voice Mode tips, and MIT license / attribution notes.

- [ ] **Step 4: Run full test suite + privacy audit**

Run: `python -m unittest discover -s tests -v`
Expected: ALL tests PASS (including `test_no_personal_paths_or_secrets_in_repo`).

- [ ] **Step 5: Commit clean GitHub-ready repository**

Run: `git add install.py README.md tests/test_install.py && git commit -m "feat: add cross-platform installer, bilingual README, and full test suite"`
Verify `git status` is clean and `git ls-files` contains zero `.sqlite` files, zero custom exam CSVs, and zero personal info.

- [ ] **Step 6: Deploy locally for this machine (outside Git repo)**

- Run `install.py --target antigravity` AND `install.py --target codex` passing the user's local Desktop/Documents CET-4/6 data directories via `--import-data` into `~/.cet-english-coach/` (keeping the Git repository 100% clean and untouched!).
- Verify Antigravity discovers `[cet-english-coach](customization://cet-english-coach)` via `GetAllPlugins` (showing `rules/AGENTS.md`, `skills/cet-coach`, and `hooks.json` enabled) and run an end-to-end smoke test of `hook_adapter.py` against the compiled local DB (~4,000+ words, 41 exam points, 141 real exam items).
