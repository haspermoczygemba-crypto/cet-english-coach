# Data Attribution & Licensing

This repository (`cet-english-coach`) is published under the **MIT License** (see [LICENSE](LICENSE)) and keeps a strict boundary between bundled open starter assets and optional user-imported datasets.

## 1. Bundled Repository Assets (MIT License)

All code, adapter templates, documentation, and bundled starter data files in this repository are original works licensed under the MIT License:

- `data/builtin/sample_cet.json`: Original curated starter list of high-utility B1/B2/C1 CET-4/6 vocabulary entries with concise glosses, IPA transcriptions, and topic tags for out-of-the-box offline practice and testing.
- `data/builtin/cefr_stopwords.json`: Original basic A1/A2 high-frequency exclusion list used to prevent trivial everyday words from crowding out intermediate/upper-intermediate study targets.
- `data/builtin/topic_keywords.json`: Original compact bilingual (CN/EN) topic-to-concept mapping for contextual vocabulary matching.
- `data/custom/sample_exam_items.csv`: Three original synthetic example rows demonstrating the past-exam CSV schema.

No commercial scanned PDFs, copyrighted past-exam archives, GPL-licensed wordlists, personal study databases, or machine-specific paths are included in this repository.

## 2. Optional Local Data Imports (`~/.cet-english-coach/custom_imports/`)

Users may import their own structured CET-4/6 CSV or JSON datasets locally (e.g., via `install.py --import-data <path>` or `coach_engine.py import <path>`). Imported files are stored and compiled exclusively in the user's local state directory (`~/.cet-english-coach/` or `$CET_COACH_HOME`), outside this Git repository, and remain governed by their respective source licenses or terms of use.

## 3. Optional Community Wordlists (`--fetch-open-wordlists`)

If a user explicitly opts in to fetching third-party public community CET-4/6 JSON wordlists during installation, those files are downloaded directly into `~/.cet-english-coach/custom_imports/` at install time rather than redistributed inside this repository. Community wordlists may carry copyleft or attribution licenses (such as GPL-3.0 or Creative Commons); users must respect each upstream dataset's license terms.
