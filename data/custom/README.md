# Custom CET-4/6 Dataset Import Guide

This directory is **`.gitignore`d** (except `README.md` and `sample_exam_items.csv`) so personal or copyrighted exam files are never accidentally committed to Git.

At runtime, all imported files are copied to and compiled inside your unified local state directory:

```text
~/.cet-english-coach/custom_imports/   # or $CET_COACH_HOME/custom_imports/
```

## Supported Structured Formats (v1)

`core/build_db.py` automatically detects CSV and JSON schemas using UTF-8 / UTF-8-BOM (`utf-8-sig`) header sniffing, deduplicates overlapping subset tables, and skips `.md` documentation files.

### 1. Primary CET Frequency CSV (`cet_freq`)
- Example headers: `单词,释义,四级真题词频,频次分级,CEFR,是否考纲` (also accepts English equivalents such as `word,gloss_zh,cet4_freq,cet4_tier,cefr,in_syllabus`).
- High-frequency real-exam words—including above-syllabus (`超纲`) words with `cet4_freq >= 8`—are retained as CET-4 study targets.
- Zero-exam words (`零真题` / `cet4_freq == 0`) are stored for on-demand `lookup`, and excluded from daily suggestions unless `allow_zero_exam` is set to `true`.

### 2. Secondary / Subset Frequency CSV (`cet_freq_secondary`)
- Compact subset tables (e.g., core high-frequency subsets overlapping the primary table).
- Merged idempotently into `words`, preserving the maximum `cet4_freq`, non-empty `cefr`, and richest Chinese gloss.

### 3. Exam Points CSV (`exam_points`)
- Example headers: `类别,标题,内容,量化说明,来源` (or `category,title,content,quant_note,source`).
- Loaded into the `exam_points` table for high-relevance grammar, reading, writing, and translation tips.

### 4. Past-Exam Items CSV (`exam_items`)
- Headers matching `sample_exam_items.csv`:
  ```text
  年份,月份,级别,试卷套次,题型,题号,题目,选项,答案,解析
  ```
- Deduplicated across combined and single-level files on `(试卷套次, 题型, 题号)` and indexed in `exam_items_fts`.

### 5. JSON Wordlists
- Supports both this repository's `sample_cet.json` array schema and standard community CET-4/CET-6 JSON wordlists (e.g., `CET4_T.json`, `CET6_T.json` containing `name`/`word`, `trans`, `usphone`, `ukphone`).
- Phonetics (`usphone`, `ukphone`) merge onto CSV-imported words without overwriting real-exam frequency or CEFR tags.

## How to Import Your Local Data

Use any of the following commands (pass `--import-data` / `--import` multiple times for multiple folders or files):

```bash
# During installation (recommended)
python install.py --target antigravity --import-data ./my-cet-data --import-data ./my-wordlists

# Compile directly into ~/.cet-english-coach/cet_coach.sqlite
python core/build_db.py --import ./my-cet-data --copy-imports

# Incremental import at runtime
python core/coach_engine.py import ./my-cet-data
```
