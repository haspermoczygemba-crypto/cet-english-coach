---
name: cet-coach
description: On-demand CET-4/6 English study coach for Codex, Cursor, and universal agents with 1-call session-pack warmup (CLI or MCP), essay critique, translation drills, past-exam search, quizzes, stats, config, and imports.
---
# CET-4/6 English Coach Skill (Codex / Universal)

Use this skill for active CET-4/6 study or to start an automated English coaching chat without per-turn hooks. Run CLI commands from the installed bundle root via `python core/coach_engine.py <subcommand>` (add `--json` for structured output), or call the equivalent local MCP tools when configured.

## 1-Call Session Warmup (Zero Per-Turn Tool Overhead)
- At the start of an English coaching conversation, fetch one session pool:
  - CLI: `python core/coach_engine.py session-pack --topic "<topic>"`
  - MCP (optional): `cet_session_pack(topic="<topic>")`
- Reuse the returned `[CET-Pool lang=...]` words naturally (2–4 fitting words per reply) across the session without calling tools on every turn.

## Active Study Workflows

### 1. Writing & Essay Polish
- Fix grammar, collocation, and Chinglish issues while preserving intent; provide a concise CET-4/6 upgraded version (3–5 fitting words) and 2–4 brief notes in `native_language`.

### 2. Translation Drill (Native -> English)
- Practice 1–2 short CET-style sentences, highlight key structures, and provide a natural reference translation.

### 3. Vocab Lookup, Quiz & Past-Exam Search
- Vocab lookup: `python core/coach_engine.py lookup <word>`
- Quick drill: `python core/coach_engine.py quiz --count 5` (optional `--track cet4-first|cet4-only|cet6-only|cet4+6`)
- Past-exam search: `python core/coach_engine.py search-exam "<query>" --limit 3` (MCP: `cet_search_exam`)

### 4. Progress Stats, Config & Custom Imports
- Progress report: `python core/coach_engine.py stats` (MCP: `cet_study_stats`)
- Config toggles: `python core/coach_engine.py config --show` or `python core/coach_engine.py config --set native_language=zh-CN exam_track=cet4-first`
- Runtime CSV/JSON import: `python core/coach_engine.py import <path-to-csv-or-json>`
- Optional per-turn pack (when needed): `python core/coach_engine.py turn --text "<prompt>"` (MCP: `cet_turn_pack`)

## Style & Guardrails
- Honor `native_language` (default `zh-CN`), keep code/commands untouched, and keep Voice Mode short and plain-spoken without Markdown or phonetic brackets.
