---
name: cet-coach
description: On-demand CET-4/6 English study coach for essay critique, translation drills, past-exam search, vocabulary lookup, quizzes, progress stats, config updates, and custom CSV/JSON imports.
---
# CET-4/6 English Coach Skill

Use this skill when the user asks for active CET-4/6 study, writing review, translation practice, past-exam lookup, vocabulary quizzes, progress reports, settings changes, or dataset imports. Run CLI commands from the installed plugin/skill root using `python core/coach_engine.py <subcommand>` (add `--json` for structured output).

## Workflows

### 1. Writing & Essay Polish
- Preserve the user's meaning; fix grammar, collocation, and Chinglish issues first.
- Offer a concise upgraded CET-4/6 version weaving 3–5 natural high-frequency words, then explain the top 2–4 upgrades in the user's native language.

### 2. Translation Drill (Native -> English)
- Give 1–2 short CET-style sentences (or evaluate the user's translation), highlight key phrase patterns, and show a natural band-high reference version.

### 3. Vocab Lookup, Quick Quiz & Past-Exam Search
- Look up a word and SRS progress: `python core/coach_engine.py lookup <word>`
- Generate a short drill: `python core/coach_engine.py quiz --count 5` (optional `--track cet4-first|cet4-only|cet6-only|cet4+6`)
- Search real imported past-exam items: `python core/coach_engine.py search-exam "<query>" --limit 3`
- Turn search results into short contextual questions with brief explanations in the user's `native_language`.

### 4. Progress Stats, Config & Custom Imports
- View vocabulary & SRS progress: `python core/coach_engine.py stats`
- Inspect or update settings:
  - `python core/coach_engine.py config --show`
  - `python core/coach_engine.py config --set native_language=zh-CN exam_track=cet4-first`
  - Supported keys: `exam_track`, `native_language`, `min_cefr`, `words_per_turn`, `session_warmup_words`, `include_exam_snippet`, `quiet_on_pure_chinese`, `voice_mode_rules`.
- Import personal CSV/JSON wordlists or past-exam tables at runtime:
  - `python core/coach_engine.py import <path-to-csv-or-json>`

## Style & Privacy
- Honor `native_language` from config (default `zh-CN`); keep feedback crisp and actionable.
- Never alter user code, commands, or file paths, and keep Voice Mode answers short and plain-spoken without Markdown or phonetic brackets.
