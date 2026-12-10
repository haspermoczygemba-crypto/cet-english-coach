# CET-4/6 English Coach (`cet-english-coach`)

> **中文简介** | 面向 Antigravity、Claude Code、Codex 与通用 MCP / CLI 智能体的轻量级四六级沉浸式英语陪练插件。在日常 AI 对话中自然融入 2–4 个贴合语境的 CET-4/6 词汇、按需给出难句/成语母语释义与简短纠错，并由本地 SQLite + Leitner 间隔重复引擎实现**零额外 LLM 轮次、零第三方依赖**的确定性调度。
>
> **English Summary** | A lightweight, cross-agent CET-4/6 English coaching plugin for Antigravity, Claude Code, Codex, and universal MCP/CLI agents. It weaves 2–4 fitting CET-4/6 words naturally into everyday AI replies, explains difficult phrases/idioms/long sentences in your native language, and automates vocabulary scheduling & past-exam lookup locally via SQLite + Leitner SRS with **zero extra LLM turns** and **zero external `pip` dependencies** (Python 3.9+ stdlib only).

---

## Design Philosophy / 设计理念

- **Helpful First / 实用优先**：始终优先自然、准确地完成用户原始任务；绝不生硬塞词，绝不改写代码、终端命令或文件路径。
- **Natural Weaving (2–4 Words) / 自然嵌入 2–4 词**：在英文或中英混合回复中，从当前语境匹配的 `[CET]` / `[CET-Pool]` 词池挑选 2–4 个贴切词汇，**加粗**并在首次出现时附简短母语释义；不贴合的词直接跳过。
- **LLM-Native Translation / 原生语境释义**：由模型按需对难词、习语、超纲词或长难句给出简洁母语释义，不依赖僵硬的离线逐词机翻。
- **Deterministic Local Automation / 本地确定性调度**：词汇筛选、主题匹配、Leitner 间隔复习（SRS）、防重复记忆与真题 FTS5 检索全部在本地 SQLite 中毫秒级完成，不增加额外 LLM 工具调用轮次。
- **Unified Persistent State / 统一持久化目录**：所有用户状态（`config.json`、`cet_coach.sqlite`、`progress.sqlite`、`custom_imports/`）统一存放在 `~/.cet-english-coach/`（可通过 `--data-home` 或 `CET_COACH_HOME` 覆盖），绝不写入 Git 仓库或插件安装目录。

---

## Token Efficiency / Token 成本预算

| Layer / 层级 | Mechanism / 机制 | Typical Budget / 典型开销 | Notes / 说明 |
| --- | --- | --- | --- |
| Always-on Rule / 常驻规则 | `rules/AGENTS.md` or `CLAUDE.md` snippet | **~155 tokens** (`<= 750` chars) | Pure behavior guide; no YAML frontmatter / 纯行为规范，无冗长示例 |
| `SessionStart` Hook | `[CET-Pool lang=...]` warmup line | **~70–90 tokens** (once / session) | Pre-loads ~12 due & high-frequency CET words per session |
| `PreInvocation` / `UserPromptSubmit` | `[CET lang=...]` turn pack + optional `[CET-Ref]` | **~35–55 tokens** / active turn | Automatically skipped (**0 tokens**) on pure native, code-only, or paused turns |
| On-Demand Skill / 按需技能 | `skills/cet-coach/SKILL.md` | **0 body tokens** until invoked | Only loaded when asking for essays, quizzes, exam search, stats, or imports |

---

## Architecture / 架构总览

```mermaid
flowchart LR
    subgraph State["Persistent State (~/.cet-english-coach/ or $CET_COACH_HOME)"]
        CFG["config.json"]
        CDB["cet_coach.sqlite\n(words, exam_points, exam_items + FTS5)"]
        PDB["progress.sqlite\n(Leitner SRS + pause/anti-repeat state)"]
        IMP["custom_imports/\n(User CSV/JSON datasets)"]
    end

    subgraph Core["Shared Stdlib Core (core/)"]
        PATHS["paths.py"]
        BUILD["build_db.py"]
        ENGINE["coach_engine.py\n(CLI + SRS + FTS5)"]
        HOOK["hook_adapter.py\n(Fail-open <100ms)"]
        MCP["mcp_server.py\n(Stdio JSON-RPC 2.0)"]
    end

    subgraph Adapters["Target Agent Adapters (Self-Contained Bundles)"]
        AG["Antigravity Plugin\nplugin.json + rules/AGENTS.md\nhooks.json + skills/cet-coach"]
        CC["Claude Code\nSKILL.md + CLAUDE.snippet.md\nsettings.hooks.json"]
        CX["Codex & Universal Agents\nSKILL.md + AGENTS.snippet.md\nmcp_config.snippet.json"]
    end

    IMP --> BUILD --> CDB
    CFG --> ENGINE
    CDB --> ENGINE
    PDB <--> ENGINE
    PATHS --> Core
    ENGINE --> HOOK
    ENGINE --> MCP
    HOOK --> AG
    HOOK --> CC
    ENGINE --> CX
    MCP --> CX
```

---

## Quick Start / 一键安装（支持四大平台）

> **Prerequisites / 环境要求**：Python **3.9+**（仅使用标准库，无需 `pip install`）。
>
> **Safety / 安装安全承诺**：`install.py` **绝不会**修改您现有的 `~/.gemini/config/config.json`、`~/.codex/AGENTS.md` 或 `~/.claude/settings.json`；使用 `--force` 覆盖更新插件包时，会严格保留 `~/.cet-english-coach/progress.sqlite`、`custom_imports/` 及未修改的 `config.json` 配置项。

```bash
git clone https://github.com/haspermoczygemba-crypto/cet-english-coach.git
cd cet-english-coach
```

### 1. Antigravity（推荐：原生 Plugin + 自动 Hooks）

```bash
python install.py --target antigravity
```

- 默认安装到 `~/.gemini/config/plugins/cet-english-coach/`，包含自包含运行时、`plugin.json`、`rules/AGENTS.md`、`skills/cet-coach/SKILL.md`、`scripts/hook_adapter.py` 与已自动填充当前 Python 路径的 `hooks.json`。
- 重载 Antigravity（或重新打开 Plugins Manager）即可自动生效。

### 2. Claude Code（Skill + `UserPromptSubmit` Hook）

```bash
python install.py --target claude
```

- 默认安装到 `~/.claude/skills/cet-coach/`，同时生成 `CLAUDE.snippet.md` 与已填充路径的 `settings.hooks.json`。
- 按需将 `CLAUDE.snippet.md` 追加到 `~/.claude/CLAUDE.md`，并将 `settings.hooks.json` 中的 `hooks.UserPromptSubmit` 合并到 `~/.claude/settings.json`。

### 3. Codex（Skill + 1-Call Session Warmup / 可选 MCP）

```bash
python install.py --target codex
```

- 默认安装到 `~/.codex/skills/cet-coach/`，生成 `SKILL.md`、`AGENTS.snippet.md` 与 `mcp_config.snippet.json`。
- 将 `AGENTS.snippet.md` 追加到 `~/.codex/AGENTS.md`；英文陪练对话开场时只需调用 1 次 `session-pack`（CLI 或 MCP `cet_session_pack`），无需每轮重复调工具。

### 4. Universal / 通用智能体（Cursor、Windsurf、Cline、Zed 等）

```bash
python install.py --target universal --dest ./cet-english-coach-bundle
```

- 在指定目录生成完全自包含的离线包（含 `skills/cet-coach/SKILL.md`、`AGENTS.snippet.md`、`mcp_config.snippet.json` 与完整 `core/`）。
- 将自动生成的 `mcp_config.snippet.json` 合并到您的 MCP 客户端配置（示例结构如下），即可使用 4 个本地 MCP 工具：`cet_session_pack`、`cet_turn_pack`、`cet_search_exam`、`cet_study_stats`：

```json
{
  "mcpServers": {
    "cet-english-coach": {
      "command": "<python-executable>",
      "args": [
        "<bundle-dir>/core/mcp_server.py",
        "--data-home",
        "<data-home>"
      ]
    }
  }
}
```

### Useful Installer Flags / 常用安装参数

```bash
# Preview without touching disk / 预演安装计划（不写入任何文件）
python install.py --target antigravity --dry-run

# Refresh installed bundle while keeping SRS progress & custom imports / 强制刷新插件包并保留学习进度
python install.py --target antigravity --force

# Customize native language, track, and data directory / 自定义母语、词轨与数据目录
python install.py --target codex --native-lang zh-TW --track cet6-only --data-home ~/my-cet-state
```

---

## Importing Personal CET-4/6 Datasets / 导入个人四六级词库与真题

仓库仅内置 MIT 协议的原创入门词表（110+ 高频核心词）与 3 条合成真题示例，**不包含**任何商业扫描 PDF 资料或受版权保护的真题文件。您可在本地自由导入自己的结构化 CSV / JSON 数据，所有文件仅保存在 `~/.cet-english-coach/custom_imports/` 并编译进 `~/.cet-english-coach/cet_coach.sqlite`：

```bash
# 1) Import during installation (repeatable) / 安装时一次性导入（可重复传入多个目录或文件）
python install.py --target antigravity --import-data ./my-cet-data --import-data ./my-wordlists

# 2) Incremental import at runtime / 运行时随时增量导入并自动重建索引
python core/coach_engine.py import ./my-cet-data
```

### Supported CSV & JSON Schemas / 支持的数据格式

| Format / 格式 | Detection Headers or Keys / 自动识别表头或字段 | Target Table / 目标表 |
| --- | --- | --- |
| Primary CET Frequency CSV / 主词频表 | `单词,真题句频,考频层级,是否考纲内,CEFR,简明释义` | `words` |
| Secondary Subset CSV / 核心子表 | `单词,出现次数,覆盖试卷数` | Merged idempotently into `words` |
| Exam Points CSV / 考点归纳表 | `类别,考点,具体内容,量化口径（原文表述）,来源` | `exam_points` |
| Past-Exam Items CSV / 真题明细表 | `年份,月份,级别,试卷套次,题型,题号,题目,选项,答案,解析` (see [`data/custom/sample_exam_items.csv`](data/custom/sample_exam_items.csv)) | `exam_items` + `exam_items_fts` |
| JSON Wordlists / JSON 词表 | `sample_cet.json` array or community `CET4_T.json` / `CET6_T.json` (`name`/`word`, `trans`, `usphone`, `ukphone`) | `words` + `words_fts` |

### Optional Community Wordlists / 可选公开社区词库 (`--fetch-open-wordlists`)

```bash
python install.py --target antigravity --fetch-open-wordlists
```

> **Upstream License Notice / 上游开源协议提示**：`--fetch-open-wordlists` 为显式可选开关，会在安装时直接从上游开源项目 `qwerty-learner` 下载社区整理的 `CET4_T.json` 与 `CET6_T.json` 到您本地的 `~/.cet-english-coach/custom_imports/`，**不会**进入本 MIT 仓库。上游词库受 **GPL-3.0** 等开源协议约束，使用前请查阅 [`DATA_ATTRIBUTION.md`](DATA_ATTRIBUTION.md) 并遵守上游许可条款。

---

## Daily Usage, Voice Mode & Configuration / 日常使用、语音模式与配置

### Pause & Resume Instantly / 一句话暂停与恢复

- **暂停陪练（切回安静模式）**：发送 `暂停四六级`、`切回纯中文`、`先用中文`、`关闭四六级`、`pause cet` 或 `mute cet`。
- **恢复陪练**：发送 `恢复四六级`、`继续英语陪练`、`开启四六级`、`resume cet` 或 `enable cet`。
- 当您用纯中文问急事或仅发送代码/报错堆栈时，引擎也会自动静默（`quiet_on_pure_chinese: true`），不打扰主任务。

### Live Voice Mode Tips / 语音对话模式建议

- 开启 `voice_mode_rules: true`（默认开启）后，陪练规则会自动切换为口语播报友好格式：短句自然表达、每轮仅自然带入 1–2 个词并口头解释、最多 1 条简短提醒，**不输出** Markdown 粗体、音标方括号或长列表符号，避免朗读器读出多余标点。

### Configuration (`~/.cet-english-coach/config.json`) / 配置项说明

可通过 CLI 查看或修改配置（无需手动编辑 JSON）：

```bash
python core/coach_engine.py config --show
python core/coach_engine.py config --set native_language=zh-CN exam_track=cet4-first words_per_turn=4
```

| Key / 配置项 | Default / 默认值 | Description / 说明 |
| --- | --- | --- |
| `exam_track` | `"cet4-first"` | Vocabulary track: `cet4-first` \| `cet4-only` \| `cet6-only` \| `cet4+6` |
| `native_language` | `"zh-CN"` | Language for glosses, translations, and tips (e.g. `zh-CN`, `zh-TW`, `ja`, `ko`, `es`) |
| `min_cefr` | `"B1"` | Minimum CEFR level for daily weaving (`A1`–`C2`; filters out trivial words) |
| `words_per_turn` | `4` | Target number of CET words suggested per active turn |
| `session_warmup_words` | `12` | Number of words pre-loaded in `SessionStart` / `session-pack` warmup pool |
| `include_exam_snippet` | `true` | Attach a concise `[CET-Ref]` line when real past-exam items strongly match |
| `exam_match_threshold` | `2` | Minimum matched distinct keywords required before attaching `[CET-Ref]` |
| `quiet_on_pure_chinese` | `true` | Automatically skip coaching injection on pure native-language prompts |
| `allow_zero_exam` | `false` | Include `cet4_freq == 0` words in daily suggestions (always available via `lookup`) |
| `voice_mode_rules` | `true` | Keep spoken/Voice Mode guidance enabled in coaching rules |

### Common CLI Commands / 常用本地命令

```bash
python core/coach_engine.py stats                          # 查看学习进度与 SRS 掌握统计
python core/coach_engine.py lookup resilient               # 查询单词释义、真题频次与复习阶段
python core/coach_engine.py quiz --count 5 --track cet4+6  # 生成 5 题四六级词汇小测
python core/coach_engine.py search-exam "digital" --limit 3 # 检索本地导入的四六级真题
python core/coach_engine.py session-pack --topic "remote work" # 手动生成一次会话词池
```

---

## Development & Testing / 开发与测试

```bash
# Run full test suite (including privacy guard) / 运行全量测试与隐私检查
python -m unittest discover -s tests -v

# Strict zero-warning check / 严格零警告模式运行全量测试
python -W error -m unittest discover -s tests -v
```

---

## License & Data Attribution / 开源协议与数据声明

- 本仓库全部原创代码、适配器模板、内置入门词表与文档采用 **MIT License** 开源，详见 [`LICENSE`](LICENSE)。
- 关于仓库内置原创素材、本地自定义导入数据以及可选社区词库（GPL-3.0 上游声明）的清晰边界，请参阅 [`DATA_ATTRIBUTION.md`](DATA_ATTRIBUTION.md)。
