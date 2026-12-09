# CET-4/6 English Coach — Cross-Agent Design Specification

Date: 2026-12-09
Project Directory: `cet-english-coach/` (standalone GitHub-ready repository)
Target Distribution: Open-source MIT GitHub repository + multi-agent local installer

---

## 1. Intent & Why

Chinese university students (including students in Hong Kong and Mainland China) preparing for CET-4/6 spend hours every day talking to AI coding and study assistants (Antigravity, Codex, Claude Code, Cursor, etc.). Traditional word-memorization apps isolate vocabulary from real thinking and usage, whereas naive prompt-only "English tutor" setups either:
- dump massive wordlists into the system prompt (wasting huge input tokens and degrading model reasoning),
- ask the AI to call external search tools on every single turn (doubling round-trip token cost), or
- force unnatural, stiff prose stuffed with exam vocabulary that ruins normal AI helpfulness.

**Core Idea:** Turn everyday AI conversations (coding, PPT drafting, CAD automation, study Q&A, and live voice chat) into **low-friction, low-token CET-4/6 immersion**:
- **Deterministic local automation** (pure Python stdlib + SQLite) handles vocabulary selection, CEFR filtering, topic matching, spaced-repetition tracking, and real exam lookup in ~20–40ms with zero extra tool-call turns where hooks exist.
- **Native LLM intelligence** handles natural phrasing, contextual grammar/wording correction, and translating difficult phrases, idioms, above-syllabus words, or long complex sentences directly into the user's native language (default Simplified Chinese `zh-CN`, configurable to `zh-TW` or any native language).

---

## 2. Goals, Non-Goals, and Anti-Goals

### Goals
1. **Natural AI conversation first:** Normal, helpful, logically sound assistant responses that gently weave in **2–4 fitting CET-4/6 words per reply** where they genuinely make sense.
2. **Ultra-lean token efficiency ("small & sharp"):**
   - Always-on `rules/AGENTS.md` ≤ ~160 tokens (≤ 750 chars, ~6–8 terse lines).
   - Antigravity `SessionStart` warm-up injection ≤ ~90 tokens (1 compact line, 10–12 words, once per conversation).
   - Antigravity `PreInvocation` per-turn injection ≤ ~55 tokens (1 compact line of 3–4 words; optional 2nd short line only when a high-relevance exam ref matches; zero extra LLM round-trips).
   - `skills/cet-coach/SKILL.md` stays concise (≤ 45 lines; 0 body tokens unless explicitly invoked for active exam drills).
   - Codex / Universal agents use a **Session Vocab Pack** (1 cheap call per conversation for 12 words in 1 compact line) so subsequent turns incur zero extra tool calls.
3. **LLM-native bilingual support:** Translate/gloss difficult phrases, above-syllabus vocabulary, and complex long sentences directly into `native_language` (`zh-CN` by default; supports `zh-TW` and any other native language) inside the normal reply—never maintaining a bloated local phrase-translation database.
4. **Antigravity Live Voice Mode compatibility:** Work seamlessly in both text chat, microphone dictation, and Gemini Live real-time Voice Mode (spoken-friendly output rules + session warm-up pool).
5. **Single GitHub repo, multi-agent one-command deployment:** One shared zero-dependency Python core (`core/`) with clean adapters for **Antigravity**, **Claude Code**, and **Codex / Universal Agents** (plus an optional zero-dependency stdio MCP server).
6. **Extensible personal data & clean open-source licensing:** Safe to publish publicly on GitHub with clear attribution, zero commercial PDF scans, and a 1-command import pipeline for personal past-exam papers or custom CSVs.

### Non-Goals
- Replacing full mock-exam test software (listening audio players, timed bubble-sheet UI).
- Building a local neural translator or offline dictionary engine for multi-word idioms and full sentences (explicitly left to the LLM).
- Supporting non-Python runtimes or requiring `pip install` of heavy third-party packages (e.g., `pandas`, `spacy`, `nltk`).

### Anti-Goals (Failure even if technically working)
- **Robotic vocabulary stuffing:** Forcing awkward, archaic, or contextually mismatched CET words into a reply just to hit a word quota. If only 1–2 words fit naturally in a short technical answer, use 1–2 and ignore the rest.
- **Nagging during urgent or code-heavy tasks:** Interrupting pure code pastes, stack traces, or urgent pure-Chinese work with unwanted grammar lectures.
- **Forcing irrelevant exam sentences:** Injecting a past-exam sentence whose topic does not match the user's message.
- **Trivial A1/A2 word recommendations:** Telling a university student to practice basic words like `would`, `work`, `study`, or `time` just because they have high raw corpus frequency.
- **Spoken Markdown pollution in Voice Mode:** Reading out `**bold**`, phonetic slashes `/.../`, or multi-line bullet cards during live voice conversation.
- **Leaking private/copyrighted files into GitHub:** Committing commercial scanned PDFs, personal progress databases, local machine paths/usernames, or unattributed/GPL copyrighted datasets into the MIT repo.

---

## 3. Core Usage Scenarios

1. **Coding / Technical Help (English or Mixed CN/EN):**
   - Technical accuracy and code correctness come first; never alter code, identifiers, flags, or exact error messages.
   - Weave 2–3 natural CET-4/6 words (e.g., **diagnose**, **compatible**, **consolidate**, **eliminate**) into surrounding explanations with brief inline native glosses.
   - Explain tricky root causes or complex architecture directly in Chinese when clarity demands it.
   - Add a concise 2–3 line **CET Tip** at the end *only* when the user wrote English with actual grammar/collocation issues.
2. **Everyday / Study / Campus English Conversation:**
   - Natural conversational English reply weaving 2–4 target CET words + optional 0–1 high-relevance real exam expression/pattern (only when relevance crosses threshold).
   - Brief 2–3 line **CET Tip** polishing Chinglish, grammar, or imprecise wording, plus an optional light follow-up nudge encouraging the user to reuse a target word.
3. **Antigravity Live Voice Mode (Gemini Live Speech-to-Speech):**
   - `SessionStart` pre-warms a 12–15 word pool into conversation context at turn 0 so live voice has real CET targets even on turns that bypass `PreInvocation`.
   - Rule switches to **Spoken Mode** automatically during live voice: short natural sentences, 1–2 CET words per turn, zero Markdown/phonetics/bullet lists, inline spoken Chinese gloss for hard phrases (e.g., *"we can consolidate them—也就是整合起来"*), at most 1 gentle spoken phrasing tip.
4. **Urgent / Pure-Chinese Work Mode:**
   - If the user writes purely in Chinese or uses pause intent (e.g., "急事先用中文", "暂停四六级", "pause cet"), respond directly in clear Chinese without grammar nagging.
   - User can pause/resume per conversation via natural language or toggle the entire plugin off with 1 click in Antigravity Customizations.
5. **On-Demand Active Exam Prep (`cet-coach` Skill):**
   - Triggered only when the user asks to practice CET-4/6 writing, Chinese-to-English translation, past-exam questions, vocabulary quizzes, or progress review.
   - Uses `core/coach_engine.py` CLI (or MCP tool) to fetch real past-exam items, 41 high-frequency exam points, and the user's spaced-repetition stats (`seen`, `used`, `due`).
6. **GitHub Open-Source Multi-Agent Deployment:**
   - Any learner clones the repo and runs `python install.py --target antigravity` (or `codex`, `claude`, `universal`) with optional `--native-lang` and `--track` flags.

---

## 4. Constraints

- **Runtime:** Python 3.9+ standard library only (`sqlite3`, `json`, `csv`, `re`, `pathlib`, `argparse`, `datetime`, `sys`, `os`, `shutil`). Zero `pip` dependencies.
- **Latency:** Hook execution (`SessionStart`, `PreInvocation`, `UserPromptSubmit`) must complete in **< 100ms** (target 20–40ms) and always **fail open** (output `{}` with exit code `0` on any unexpected error so it never blocks a conversation).
- **Cross-Platform Shell Safety:**
  - Windows (`cmd /c` in Antigravity hooks) must handle UTF-8 stdin/stdout (`PYTHONUTF8=1` or explicit `sys.stdin.reconfigure(encoding="utf-8")`) and avoid the broken WindowsApps `python3` stub (`install.py` writes the verified `sys.executable` path into the installed `hooks.json`).
  - macOS and Linux must also work cleanly with `install.py`.
- **Antigravity Plugin Contract:**
  - `plugin.json` uses only documented fields (`name`, `displayName`, `version`, `description`, `suggestedPrompts`).
  - `hooks.json` MUST sit directly at the plugin root (`<plugin_dir>/hooks.json`), with strict protojson camelCase output (`{"injectSteps": [{"systemMessage": {"systemMessage": "..."}}]}` and no unknown top-level keys).
  - `rules/AGENTS.md` is plain Markdown with **no YAML frontmatter** and stays concise (< 24 KB limit; target < 2 KB).
  - `skills/cet-coach/SKILL.md` frontmatter `name` MUST equal its folder name (`cet-coach`).
  - Never hand-edit `~/.gemini/config/config.json`; let Antigravity discover the plugin automatically under `~/.gemini/config/plugins/cet-english-coach/`.
- **Persistence & Unified State Directory:** All runtime user state (`config.json`, `progress.sqlite`, and the compiled `cet_coach.sqlite` plus `custom_imports/`) lives in **one unified persistent directory** outside the Git repo and outside the installed plugin folder: `~/.cet-english-coach/` (overridable via `CET_COACH_HOME` environment variable). This guarantees that Antigravity Hooks, Antigravity Skill CLI commands, Codex, Claude Code, and the optional MCP server all share the exact same progress/config/database without split-brain state, and `install.py --force` plugin upgrades never wipe user progress or runtime-imported exam sets.
- **Antigravity Hook Contract (Live-Verified):**
  - `PreInvocation` is **0-indexed**, and proto3 JSON omits default `0`, so hooks MUST gate turn-level execution on `data.get("invocationNum") in (None, 0)`.
  - `lastUserInput` is read from stdin JSON with a bounded tail-scan fallback on `transcriptPath` if `lastUserInput` is absent/empty.
  - `conversationId` is read from stdin JSON on both `SessionStart` and `PreInvocation` (falling back to `"default"` if absent), allowing `SessionStart` warm-up words to seed `conversation_state.recent_words_json` and prevent immediate Turn-1 repeats.

---

## 5. Approaches Considered & Selected

| Approach | Summary | Trade-offs | Decision |
|---|---|---|---|
| **A. Hybrid Local Core + Multi-Agent Adapters** | Single pure-Python + SQLite core (`core/`). Antigravity uses `SessionStart` + `PreInvocation` hooks (zero extra turns); Claude Code uses `UserPromptSubmit` hook; Codex/Universal uses 1-call `session-pack` Skill + optional stdio MCP. LLM natively handles natural phrasing, grammar tips, and hard-phrase/long-sentence translation. | Slight per-turn trajectory overhead (~80–120 tokens/turn in Antigravity, ~3k tokens across 30 turns); requires maintaining 3 thin adapter wrappers around 1 shared core. | **Selected** — best balance of automation, lowest token burn, Voice Mode support, and GitHub portability. |
| **B. Pure Rule + On-Demand Skill (No Hooks)** | Always-on prompt rule tells LLM to use CET words; scripts only run when user explicitly requests drills. | Zero hook setup, but daily chats cannot systematically follow the user's frequency-tiered wordlist or spaced-repetition progress (and calling a tool every turn doubles token cost). | Rejected — misses user's core goal of automated vocab alignment without extra token overhead. |
| **C. Full Local Translation/Phrase DB + Rule** | Attempt to locally match and translate difficult phrases and long sentences from a huge local bilingual corpus. | Slow, huge repo/DB size, poor context accuracy for polysemous phrases and technical prose. | Rejected — both user and analysis agree native LLM tokens are faster and far more accurate for this layer. |

---

## 6. Architecture & Technical Design

### 6.1 Repository Layout

```text
cet-english-coach/
├── README.md                          # Quick start (CN + EN), architecture, per-agent deploy guides
├── DATA_ATTRIBUTION.md                # Clear source & license attribution for bundled/custom data
├── LICENSE                            # MIT License (code & templates)
├── .gitignore                         # Ignores *.sqlite, data/custom/*, __pycache__, local state
├── config.default.json                # Default user preferences (native_language, exam_track, min_cefr, etc.)
├── install.py                         # Cross-platform 1-command installer & updater
├── core/
│   ├── __init__.py
│   ├── build_db.py                    # Compiles data/builtin/ + data/custom/ into cet_coach.sqlite
│   ├── coach_engine.py                # Fast selection engine, spaced repetition, topic matcher, CLI
│   ├── hook_adapter.py                # Entrypoints for Antigravity (SessionStart/PreInvocation) & Claude Code
│   ├── mcp_server.py                  # Zero-dependency JSON-RPC 2.0 stdio MCP server
│   └── rules_template.md              # Single-source coaching rule template rendered per native_language/track
├── data/
│   ├── builtin/                       # Pure MIT open starter datasets shipped in GitHub repo
│   │   ├── sample_cet.json            # ~100 curated B1/B2 CET-4/6 starter words (MIT, offline smoke-test ready)
│   │   ├── cefr_stopwords.json        # Built-in basic A1/A2 exclusion list (would, work, time, etc.)
│   │   └── topic_keywords.json        # Compact CN/EN topic-to-concept seed map (coding, study, tech, campus, etc.)
│   └── custom/                        # .gitignore'd (except README.md & tiny schema examples) for local exam sets
│       ├── README.md                  # How to drop in frequency CSVs, exam points CSV, past-exam CSV/JSON
│       └── sample_exam_items.csv      # Tiny 3-row open schema example for GitHub users
├── adapters/
│   ├── antigravity/                   # Template copied & hydrated by install.py into ~/.gemini/config/plugins/cet-english-coach/
│   │   ├── plugin.json
│   │   ├── hooks.json.tmpl            # Hydrated with resolved Python path & relative script path
│   │   ├── rules/AGENTS.md            # Rendered from core/rules_template.md
│   │   └── skills/cet-coach/SKILL.md
│   ├── claude-code/                   # Hook config + CLAUDE.md snippet + SKILL.md
│   │   ├── settings.hooks.json.tmpl
│   │   ├── CLAUDE.snippet.md
│   │   └── skills/cet-coach/SKILL.md
│   └── codex-universal/               # Codex / Cursor / Gemini CLI / Windsurf bundle
│       ├── AGENTS.snippet.md
│       ├── mcp_config.snippet.json.tmpl
│       └── skills/cet-coach/SKILL.md  # Uses 1-call Session-Pack workflow + on-demand drills
├── docs/
│   └── superpowers/specs/
│       └── 2026-12-09-cet-english-coach-design.md
└── tests/
    ├── test_build_db.py
    ├── test_coach_engine.py
    ├── test_hooks.py
    ├── test_mcp_server.py
    └── test_install.py
```

### 6.2 Data Packaging, Licensing & Merge Rules (Option 1 — Confirmed)
- **Public GitHub Repo (`data/builtin/`) — Pure MIT, Zero Personal Info:**
  - All repository code, templates, and starter data are licensed under **MIT**.
  - Ships `data/builtin/sample_cet.json` (~100 curated B1/B2 CET-4/6 words), `cefr_stopwords.json`, `topic_keywords.json`, and a tiny 3-row `data/custom/sample_exam_items.csv` schema example so cloning and testing works completely offline out of the box.
  - Zero personal paths, usernames, private files, commercial PDF scans, or GPL-3.0 wordlists are committed to Git.
- **Local Full-Dataset Import (`--import-data` & optional `--fetch-open-wordlists`):**
  - Users import any local CET-4/6 JSON/CSV wordlists, frequency CSVs, exam points CSVs, and real past-exam CSVs directly into `~/.cet-english-coach/custom_imports/` via `install.py --import-data <path>` (repeatable) or runtime `coach_engine.py import <path>`, which compiles `~/.cet-english-coach/cet_coach.sqlite`.
  - Optionally, `install.py --fetch-open-wordlists` downloads public community CET-4/6 JSON wordlists (with clear upstream attribution displayed to the user) directly into `~/.cet-english-coach/custom_imports/` at install time—never touching the Git repository.
- **Structured Import Scope (v1):** `build_db.py` ingests structured **CSV and JSON** files via header/schema sniffing with automatic deduplication across overlapping subset files. Markdown `.md` files are ignored by default in v1 so documentation files (`README.md`, etc.) are never misparsed as exams.
- **Vocabulary Merge & Filtering Semantics:**
  - High-frequency real-exam words from frequency CSVs (including above-syllabus `超纲` words with `cet4_freq >= 8`) ARE inserted/enriched with `in_cet4 = 1`, `in_syllabus = '超纲'` because they appear repeatedly on real CET-4 exams.
  - Zero-exam words (`cet4_tier = 'zero'`, syllabus words with `cet4_freq == 0`) are stored in SQLite for on-demand `lookup`, but **excluded from daily turn suggestions by default** (`allow_zero_exam = false`) to avoid obscure or uncurated entries.
  - **Unlabeled CEFR handling:** Words without a CEFR label (`cefr == ''`) **pass** the `min_cefr` filter (still filtered against `cefr_stopwords.json`), preventing empty candidate pools when `min_cefr` is `B1`/`B2` or when using CET-6 / starter-only data.

### 6.3 Database Schema

#### Compiled Content DB (`cet_coach.sqlite`, read-only at runtime)
- **`words`**:
  - `word TEXT PRIMARY KEY` (normalized lowercase lemma)
  - `in_cet4 INTEGER`, `in_cet6 INTEGER`
  - `cet4_freq INTEGER DEFAULT 0` (real exam sentence frequency from custom CSV if imported)
  - `cet4_tier TEXT DEFAULT 'base'` (`high` | `mid` | `low` | `zero` | `base`)
  - `cefr TEXT DEFAULT ''` (`A1`, `A2`, `B1`, `B2`, `C1`, `C2`, or empty)
  - `in_syllabus TEXT DEFAULT ''`
  - `usphone TEXT DEFAULT ''`, `ukphone TEXT DEFAULT ''`
  - `gloss_zh TEXT NOT NULL` (cleaned concise primary meaning, ≤ 40 chars for low-token injection)
  - `full_gloss_zh TEXT DEFAULT ''` (full meaning for on-demand lookup/quiz)
  - `priority_score REAL NOT NULL` (precomputed static weight: rewards B1/B2+ & high `cet4_freq`, penalizes A1/A2/stopwords)
- **`words_fts`** (SQLite FTS5 over `word`, `gloss_zh`, `full_gloss_zh`)
- **`exam_points`**:
  - `id INTEGER PRIMARY KEY`, `category TEXT`, `title TEXT`, `content TEXT`, `quant_note TEXT`, `source TEXT`
- **`exam_items`**:
  - `id INTEGER PRIMARY KEY`, `year TEXT`, `month TEXT`, `level TEXT`, `paper TEXT`, `qtype TEXT`, `qnum TEXT`, `prompt TEXT`, `options TEXT`, `answer TEXT`, `analysis TEXT`, `short_snippet TEXT`
- **`exam_items_fts`** (FTS5 over `prompt`, `analysis`, `qtype`, `level`)

#### Persistent User State & Compiled DB (`~/.cet-english-coach/`, outside Git)
- Unified persistent directory: `~/.cet-english-coach/` (or `$CET_COACH_HOME`), holding `config.json`, `cet_coach.sqlite`, `progress.sqlite`, and `custom_imports/`.
- **`word_progress`** (in `progress.sqlite`):
  - `word TEXT PRIMARY KEY`
  - `seen_count INTEGER DEFAULT 0` (times suggested/injected)
  - `used_count INTEGER DEFAULT 0` (times detected in user's own English input)
  - `stage INTEGER DEFAULT 0` (Leitner stage 0..5 mapping to intervals: 0d, 1d, 3d, 7d, 14d, 30d)
  - `last_seen_at TEXT`, `last_used_at TEXT`, `next_due_at TEXT`
- **`conversation_state`**:
  - `conversation_id TEXT PRIMARY KEY`
  - `paused INTEGER DEFAULT 0`
  - `turn_count INTEGER DEFAULT 0`
  - `recent_words_json TEXT DEFAULT '[]'` (rolling window of last 25 injected words to prevent back-to-back repetition)
  - `updated_at TEXT`

### 6.4 Configuration (`config.json`)

```json
{
  "exam_track": "cet4-first",
  "native_language": "zh-CN",
  "min_cefr": "B1",
  "words_per_turn": 4,
  "session_warmup_words": 12,
  "include_exam_snippet": true,
  "exam_match_threshold": 2,
  "quiet_on_pure_chinese": true,
  "allow_zero_exam": false,
  "voice_mode_rules": true
}
```
- `exam_track`: `"cet4-first"` (default: ~70% CET-4 high-freq B1/B2+, ~20% due review, ~10% CET-4 mid / CET-6 stretch), `"cet4-only"`, `"cet6-only"`, `"cet4+6"`.
- `native_language`: `"zh-CN"` (Simplified Chinese default), `"zh-TW"` (Traditional Chinese), or any language name/code (e.g., `"ja"`, `"ko"`, `"es"`).

### 6.5 Local Selection Engine (`core/coach_engine.py`)

1. **Input Classification (fast regex, < 2ms):**
   - Check explicit pause/resume phrases (`暂停四六级`, `切回纯中文`, `pause cet` → set `paused = 1`; `恢复四六级`, `继续英语陪练`, `resume cet` → set `paused = 0`).
   - Classify message: `english_or_mixed` (contains ≥ 3 non-code English words), `pure_chinese` (predominantly CJK with < 3 English prose words), `code_heavy` (fenced code blocks / stack traces > 65% of content).
   - If `paused == 1`: return empty injection `{}` immediately.
   - If `pure_chinese` and `quiet_on_pure_chinese == true`: return a tiny 1-line hint (`[CET Coach: quiet — user wrote pure Chinese; answer normally in Chinese without grammar tips]`) or `{}` (zero noise!).
2. **User Vocab Usage Logging:**
   - Extract English prose words (stripping fenced code blocks and URLs), apply lightweight suffix normalization (`-s/-es/-ies/-ed/-ing`), intersect with `words` table, and increment `used_count` + advance Leitner `stage` for matched CET words.
3. **Candidate Scoring & Selection:**
   - Extract English content tokens + CJK 2-char keywords + `topic_keywords.json` concept matches from `lastUserInput`.
   - Query candidate pool (excluding `cefr IN ('A1','A2')` when `min_cefr == 'B1'`, excluding `cefr_stopwords`, and excluding `recent_words` from the last ~6 turns).
   - Rank candidates by:
     `score = topic_match_bonus + due_review_bonus + tier_priority + mild_exploration_jitter`
   - Select top `words_per_turn` (default 4; 12–15 for `SessionStart` or `session-pack`).
   - Record selected words in `conversation_state.recent_words_json` and update `seen_count` / `next_due_at`.
   - **Native-language payload formatting:** Include concise `gloss_zh` when `native_language` starts with `zh` (`zh-CN` / `zh-TW`; for `zh-TW`, the rule instructs the LLM to output Traditional Chinese); **omit `gloss_zh`** when `native_language` is non-Chinese (`ja`, `ko`, `es`, etc.) so the LLM naturally glosses in the target native language without Chinese leakage.
   - **Quiet-mode scope:** Fast regex quiet detection covers CJK (`quiet_on_pure_chinese`) and explicit pause/resume phrases across languages; non-CJK native-language quiet handling is handled naturally by `rules/AGENTS.md`.
4. **Conditional Exam Snippet / Point Retrieval:**
   - Query `exam_items_fts` and `exam_points` with topic keywords.
   - Emit **at most 1** concise snippet ONLY if matched keyword overlap ≥ `exam_match_threshold` (default 2 distinct content keywords); otherwise omit completely.
5. **Ultra-Compact Single-Line Injected Payload Format (≤ ~55 tokens):**
   ```text
   [CET lang=zh-CN] consolidate(整合)|compatible(兼容)|eliminate(消除)|diagnose(诊断)
   ```
   *(Only when a high-relevance exam item matches, append 1 short line: `[CET-Ref CET4-23.06] <≤80-char snippet>`. SessionStart warm-up uses the same 1-line pipe-separated format `[CET-Pool lang=zh-CN] w1(义)|w2(义)|...` for 10–12 words, ≤ ~90 tokens.)*

### 6.6 Always-On Rule (`core/rules_template.md`, ≤ ~160 tokens / ≤ 750 chars — Ultra-Lean & Dynamic)

`rules/AGENTS.md` stays **language-agnostic** (referencing the `lang=` header in `[CET-4/6 Turn Pack]` or defaulting to the user's current chat language / `zh-CN` if absent), so runtime `config` updates (`native_language`, `exam_track`) take effect immediately on the next turn without rewriting `AGENTS.md`:
1. **Normal helpfulness first:** Prioritize solving the user's real task accurately and naturally. Never stuff awkward vocabulary or alter code, commands, file paths, or exact technical terms.
2. **Light natural CET weaving:** When replying in English (or mixed English/Chinese), naturally weave **2–4 fitting words** from the injected `[CET-4/6 Turn Pack]` or session warm-up pool (or your own CET-4/6 vocabulary if no pack is present). Bold them with a brief inline gloss in `{native_language}` on first use, e.g., **consolidate**（整合）. Skip any suggested word that doesn't fit naturally.
3. **Native-language bridge for hard parts:** Directly gloss/translate difficult idioms, above-syllabus words, complex long sentences, or intricate technical explanations in `{native_language}` so comprehension is effortless.
4. **Gentle, concise English feedback:** Only when the user writes English prose with noticeable grammar, collocation, or Chinglish issues, append a short `CET Tip` (2–3 bullet lines max). Skip completely on flawless English, pure code dumps, or pure-Chinese messages.
5. **Voice Mode adaptation:** In real-time spoken voice conversations (Voice Mode / Gemini Live), avoid Markdown, phonetic symbols, brackets, and bullet lists; speak in short natural sentences with 1–2 CET words, weave brief spoken `{native_language}` glosses naturally (e.g., *"we can consolidate them—也就是整合起来"*), and give at most 1 brief encouraging oral tip.
6. **Respect urgency / quiet mode:** If the user writes purely in `{native_language}` or asks to pause/use Chinese, respond cleanly in `{native_language}` with zero coaching friction.

### 6.7 Adapter Mechanics

- **Antigravity (`adapters/antigravity/`):**
  - `hooks.json` at plugin root:
    - `SessionStart`: runs `<python> scripts/hook_adapter.py antigravity-session-start` → injects 12–15 warm-up words (~140 tokens) once at session start and seeds `recent_words_json` for `conversationId` (ensures Voice Mode & fallback turns always have real wordlist targets without Turn-1 duplicates).
    - `PreInvocation`: runs `<python> scripts/hook_adapter.py antigravity-pre-invocation` → returns `{}` immediately when `data.get("invocationNum") not in (None, 0)`; on `invocationNum in (None, 0)`, reads `lastUserInput` (with bounded `transcriptPath` tail fallback), runs `coach_engine.py` (~30ms), and injects ≤120-token `[CET-4/6 Turn Pack]`.
  - All hook errors fail open (`{}` + exit code `0`).
  - `skills/cet-coach/SKILL.md`: on-demand active study workflows (writing feedback, CN→EN translation drill, real exam Q&A, vocab progress report, incremental runtime import of new CSV/JSON exam data directly into `~/.cet-english-coach/cet_coach.sqlite`, toggling track/language).
- **Claude Code (`adapters/claude-code/`):**
  - `UserPromptSubmit` hook running `<python> <install_dir>/core/hook_adapter.py claude-prompt` → outputs `additionalContext`.
  - `CLAUDE.snippet.md` + `skills/cet-coach/SKILL.md`.
- **Codex & Universal Agents (`adapters/codex-universal/`):**
  - `skills/cet-coach/SKILL.md` instructs the agent to run `python <install_dir>/core/coach_engine.py session-pack --topic "<topic>"` **once** at the start of an English-learning conversation to fetch 15 words + 2 exam points, then naturally reuse them across the session with zero per-turn tool overhead.
  - `AGENTS.snippet.md` for global rules (`~/.codex/AGENTS.md`, Cursor rules, Gemini CLI `GEMINI.md`).
  - Optional zero-dependency `core/mcp_server.py` (stdio JSON-RPC 2.0) exposing 4 tools (`cet_session_pack`, `cet_turn_pack`, `cet_search_exam`, `cet_study_stats`) for any MCP-enabled agent.

### 6.8 One-Command Installer (`install.py`)
- Usage examples:
  - `python install.py --target antigravity` (installs complete self-contained plugin into `~/.gemini/config/plugins/cet-english-coach/`, hydrates `hooks.json` with `sys.executable`, builds `cet_coach.sqlite` inside plugin directory).
  - `python install.py --target codex` (installs skill + core + DB into `~/.codex/skills/cet-english-coach/`, prints optional `AGENTS.md` snippet without clobbering existing `~/.codex/AGENTS.md`).
  - `python install.py --target claude` (installs into `~/.claude/skills/cet-english-coach/` + prints `UserPromptSubmit` hook JSON snippet).
  - `python install.py --target universal --dest <dir>` (exports standalone bundle + `AGENTS.snippet.md` + MCP snippet).
  - Extra flags: `--import-data <dir>` (repeatable, imports custom CSV/JSON/MD before building DB), `--native-lang zh-CN`, `--track cet4-first`, `--force`.

---

## 7. Engineering Calls Made in This Design (For User Review)

1. **Unified persistent state (`~/.cet-english-coach/`):** Store `config.json`, `progress.sqlite`, `cet_coach.sqlite`, and `custom_imports/` in one shared directory (overridable via `CET_COACH_HOME`) so Antigravity hooks, Skill CLI, Codex, Claude Code, and MCP never split-brain and plugin upgrades never wipe user data.
2. **Dynamic language-agnostic `rules/AGENTS.md`:** Read `lang=` from the per-turn pack header (and omit `gloss_zh` for non-Chinese `native_language`) so changing language takes effect immediately without rewriting plugin files.
3. **Structured CSV/JSON-only import in v1:** Support CSV/JSON with automatic deduplication across overlapping subset files; ignore `.md` files so documentation never gets misparsed as exam items.
4. **Vocabulary eligibility & CEFR semantics:** Include high-freq real-exam `超纲` words (`cet4_freq >= 8`); keep `零真题` (`cet4_tier = 'zero'`) for `lookup` only (`allow_zero_exam = false`); let CEFR-unlabeled words (`cefr == ''`, e.g., CET-6 & builtin-only installs) pass `min_cefr` while filtering `A1`/`A2` & `cefr_stopwords.json`.
5. **Pure-Chinese quiet default:** Default `quiet_on_pure_chinese = true` so urgent Chinese work stays fast and clutter-free; English or mixed messages automatically trigger the coach.
6. **Windows hook reliability:** `install.py` hydrates `hooks.json` with the verified absolute Python executable path (`sys.executable`), gates `PreInvocation` on `invocationNum in (None, 0)`, and enforces UTF-8 stdio.
7. **Privacy-Clean Public Repo:** Repository files must contain zero personal paths, usernames, local machine directories, personal exam records, or secrets; verified by an automated privacy scan test before publishing.
8. **Confirmed Packaging Choice:** Option 1 (Pure MIT repository with curated ~100-word starter dataset + local `--import-data` / optional `--fetch-open-wordlists` into `~/.cet-english-coach/`).

---

## 8. Left to the Builder

- Exact SQLite index definitions and FTS5 tokenizer fallback if a Python build lacks FTS5 (graceful `LIKE` fallback).
- Exact lightweight English stemmer/lemmatizer rules and CJK bigram extraction in `core/coach_engine.py`.
- Exact contents of `cefr_stopwords.json` and `topic_keywords.json`.
- Unit and integration tests under `tests/` verifying DB build, selection latency (< 100ms), hook protojson schema validity, fail-open behavior, MCP stdio framing, and installer dry-run/real install.
- Bilingual (`README.md`) documentation polish and git initialization instructions.
