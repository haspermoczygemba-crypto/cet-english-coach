"""Tests for dynamic coaching rules, multi-agent adapters, and on-demand skills (Task 5)."""

from __future__ import annotations

import json
import re
import shlex
import unittest
from pathlib import Path

from core.coach_engine import VALID_EXAM_TRACKS
from core.hook_adapter import _parse_hook_args
from core.paths import get_repo_root

ALLOWED_ANTIGRAVITY_PLUGIN_KEYS = frozenset(
    {
        "name",
        "displayName",
        "version",
        "description",
        "suggestedPrompts",
    }
)

PLACEHOLDER_RE = re.compile(r"\{\{[A-Z0-9_]+\}\}")


def _hydrate_template(template_text: str, mapping: dict[str, str]) -> str:
    """Substitute {{KEY}} placeholders with JSON-string-escaped values."""
    hydrated = template_text
    for key, raw_value in mapping.items():
        escaped = json.dumps(raw_value)[1:-1]
        hydrated = hydrated.replace("{{" + key + "}}", escaped)
    return hydrated


def _parse_skill_frontmatter(text: str) -> tuple[dict[str, str], list[str]]:
    """Parse minimal YAML frontmatter from a SKILL.md file using stdlib only."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise AssertionError("SKILL.md must start with YAML frontmatter delimiter '---'")

    closing_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            closing_idx = idx
            break
    if closing_idx is None:
        raise AssertionError("SKILL.md is missing closing YAML frontmatter delimiter '---'")

    meta: dict[str, str] = {}
    for raw_line in lines[1:closing_idx]:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if ":" not in raw_line:
            raise AssertionError(f"Invalid YAML frontmatter line: {raw_line!r}")
        key, value = raw_line.split(":", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        meta[key] = value

    body_lines = lines[closing_idx + 1 :]
    return meta, body_lines


class TestAntigravityPluginManifest(unittest.TestCase):
    def setUp(self) -> None:
        self.repo_root = get_repo_root()
        self.plugin_path = self.repo_root / "adapters" / "antigravity" / "plugin.json"

    def test_plugin_json_schema_and_values(self) -> None:
        raw = self.plugin_path.read_text(encoding="utf-8")
        data = json.loads(raw)
        self.assertIsInstance(data, dict)
        self.assertEqual(
            set(data.keys()),
            ALLOWED_ANTIGRAVITY_PLUGIN_KEYS,
            f"Unexpected or missing top-level keys: {sorted(data.keys())}",
        )
        self.assertEqual(data["name"], "cet-english-coach")
        for key in ("displayName", "version", "description"):
            self.assertIsInstance(data[key], str)
            self.assertTrue(data[key].strip(), f"{key} must be non-empty")

        prompts = data["suggestedPrompts"]
        self.assertIsInstance(prompts, list)
        self.assertEqual(len(prompts), 3)
        for prompt in prompts:
            self.assertIsInstance(prompt, str)
            self.assertTrue(prompt.strip(), "Every suggestedPrompt must be a non-empty string")


class TestCoachingRules(unittest.TestCase):
    def setUp(self) -> None:
        self.repo_root = get_repo_root()
        self.core_rules_path = self.repo_root / "core" / "rules_template.md"
        self.ag_rules_path = self.repo_root / "adapters" / "antigravity" / "rules" / "AGENTS.md"
        self.claude_rules_path = self.repo_root / "adapters" / "claude-code" / "CLAUDE.snippet.md"
        self.codex_rules_path = self.repo_root / "adapters" / "codex-universal" / "AGENTS.snippet.md"

    def test_always_on_rules_budgets_and_no_frontmatter(self) -> None:
        core_text = self.core_rules_path.read_text(encoding="utf-8")
        ag_text = self.ag_rules_path.read_text(encoding="utf-8")
        claude_text = self.claude_rules_path.read_text(encoding="utf-8")
        codex_text = self.codex_rules_path.read_text(encoding="utf-8")

        for label, text in (
            ("core/rules_template.md", core_text),
            ("adapters/antigravity/rules/AGENTS.md", ag_text),
            ("adapters/claude-code/CLAUDE.snippet.md", claude_text),
            ("adapters/codex-universal/AGENTS.snippet.md", codex_text),
        ):
            self.assertTrue(text.strip(), f"{label} must not be empty")
            self.assertFalse(
                text.lstrip().startswith("---"),
                f"{label} must NOT have YAML frontmatter",
            )
            self.assertEqual(
                PLACEHOLDER_RE.findall(text),
                [],
                f"{label} must not contain unhydrated template placeholders",
            )

        self.assertLessEqual(
            len(core_text),
            750,
            f"core/rules_template.md exceeds 750 chars ({len(core_text)})",
        )
        self.assertLessEqual(
            len(ag_text),
            750,
            f"adapters/antigravity/rules/AGENTS.md exceeds 750 chars ({len(ag_text)})",
        )
        self.assertLessEqual(
            len(claude_text),
            750,
            f"adapters/claude-code/CLAUDE.snippet.md exceeds 750 chars ({len(claude_text)})",
        )

        # Exact sync across Antigravity and Claude Code
        self.assertEqual(ag_text, core_text)
        self.assertEqual(claude_text, core_text)

        # Codex/Universal starts verbatim with core/rules_template.md + 1 short session-pack line
        self.assertTrue(
            codex_text.startswith(core_text),
            "adapters/codex-universal/AGENTS.snippet.md must begin verbatim with core/rules_template.md",
        )
        self.assertLessEqual(
            len(codex_text),
            900,
            f"adapters/codex-universal/AGENTS.snippet.md exceeds 900 chars ({len(codex_text)})",
        )
        extra_lines = [line for line in codex_text[len(core_text) :].splitlines() if line.strip()]
        self.assertEqual(
            len(extra_lines),
            1,
            f"Expected exactly 1 extra Session-Pack line in Codex snippet, got {len(extra_lines)}",
        )
        self.assertIn("session-pack", extra_lines[0].lower())

    def test_core_rules_cover_all_six_essential_directives(self) -> None:
        text = self.core_rules_path.read_text(encoding="utf-8")
        lower = text.lower()

        # Dynamic language honoring
        self.assertIn("[cet lang=", lower)
        self.assertIn("[cet-pool lang=", lower)
        self.assertIn("zh-cn", lower)

        # 1. Normal helpfulness first / no stuffing / never alter code or commands
        self.assertRegex(lower, r"stuff|awkward")
        self.assertIn("code", lower)

        # 2. Light natural CET weaving (2-4 words, bold + inline gloss)
        self.assertRegex(text, r"2[–-]4")
        self.assertIn("bold", lower)

        # 3. LLM-native translation for hard phrases / idioms / long sentences
        self.assertRegex(lower, r"translat|gloss")
        self.assertRegex(lower, r"idiom|phrase|sentence")

        # 4. Brief CET Tip (1-3 lines, grammar/wording/Chinglish)
        self.assertIn("CET Tip", text)
        self.assertRegex(text, r"1[–-]3")
        self.assertIn("chinglish", lower)

        # 5. Voice Mode spoken formatting without Markdown/phonetics/brackets/bullets
        self.assertIn("voice mode", lower)
        self.assertRegex(text, r"1[–-]2")
        self.assertIn("markdown", lower)
        self.assertIn("phonetic", lower)
        self.assertIn("bracket", lower)

        # 6. Quiet / urgent native-language respect
        self.assertIn("pause", lower)
        self.assertIn("native", lower)


class TestOnDemandSkills(unittest.TestCase):
    def setUp(self) -> None:
        self.repo_root = get_repo_root()
        self.skill_paths = {
            "antigravity": self.repo_root / "adapters" / "antigravity" / "skills" / "cet-coach" / "SKILL.md",
            "claude-code": self.repo_root / "adapters" / "claude-code" / "skills" / "cet-coach" / "SKILL.md",
            "codex-universal": self.repo_root / "adapters" / "codex-universal" / "skills" / "cet-coach" / "SKILL.md",
        }

    def test_all_skills_frontmatter_body_limit_and_workflows(self) -> None:
        for adapter_name, path in self.skill_paths.items():
            with self.subTest(adapter=adapter_name):
                raw = path.read_text(encoding="utf-8")
                self.assertEqual(
                    PLACEHOLDER_RE.findall(raw),
                    [],
                    f"{adapter_name} SKILL.md must not contain unhydrated placeholders",
                )
                meta, body_lines = _parse_skill_frontmatter(raw)
                self.assertEqual(meta.get("name"), "cet-coach")
                self.assertTrue(meta.get("description", "").strip(), "SKILL.md description must be non-empty")

                self.assertLessEqual(
                    len(body_lines),
                    45,
                    f"{adapter_name} SKILL.md body has {len(body_lines)} lines (limit 45)",
                )

                body = "\n".join(body_lines)
                lower = body.lower()
                self.assertIn("coach_engine.py", lower)
                for required_cmd in ("search-exam", "lookup", "quiz", "stats", "config", "import"):
                    self.assertIn(required_cmd, lower, f"{adapter_name} SKILL.md missing '{required_cmd}'")
                self.assertRegex(lower, r"writing|essay")
                self.assertIn("translation", lower)

                if adapter_name == "codex-universal":
                    self.assertIn("session-pack", lower)
                    self.assertIn("cet_session_pack", lower)
                    self.assertIn("cet_search_exam", lower)
                    self.assertIn("cet_study_stats", lower)

    def test_all_skills_cli_tracks_and_config_keys_match_contract(self) -> None:
        default_config = json.loads(
            (self.repo_root / "config.default.json").read_text(encoding="utf-8")
        )
        valid_config_keys = set(default_config.keys())

        for adapter_name, path in self.skill_paths.items():
            with self.subTest(adapter=adapter_name):
                raw = path.read_text(encoding="utf-8")
                _, body_lines = _parse_skill_frontmatter(raw)
                body = "\n".join(body_lines)

                # Every documented --track value must be in VALID_EXAM_TRACKS
                track_specs = re.findall(r"--track\s+([A-Za-z0-9_+|.-]+)", body)
                self.assertGreater(
                    len(track_specs),
                    0,
                    f"{adapter_name} SKILL.md should document valid --track options",
                )
                documented_tracks: set[str] = set()
                for spec in track_specs:
                    for track in spec.split("|"):
                        cleaned = track.strip()
                        self.assertIn(
                            cleaned,
                            VALID_EXAM_TRACKS,
                            f"{adapter_name} SKILL.md documents invalid --track value {cleaned!r}",
                        )
                        documented_tracks.add(cleaned)
                self.assertEqual(
                    documented_tracks,
                    set(VALID_EXAM_TRACKS),
                    f"{adapter_name} SKILL.md should document all valid exam tracks",
                )

                # Every config --set key=value pair must reference a valid config key (and valid exam_track)
                set_cmds = re.findall(r"config\s+--set\s+([^\n`]+)", body)
                self.assertGreater(
                    len(set_cmds),
                    0,
                    f"{adapter_name} SKILL.md should document config --set usage",
                )
                for cmd_tail in set_cmds:
                    for key, value in re.findall(r"([a-z][a-z0-9_]*)=([^\s`\"']+)", cmd_tail):
                        self.assertIn(
                            key,
                            valid_config_keys,
                            f"{adapter_name} SKILL.md documents unknown config key {key!r}",
                        )
                        if key == "exam_track":
                            self.assertIn(
                                value,
                                VALID_EXAM_TRACKS,
                                f"{adapter_name} SKILL.md documents invalid exam_track={value!r}",
                            )

                # Every key enumerated on any "Supported keys:" line must be a valid config key
                for line in body_lines:
                    if "supported keys:" in line.lower():
                        keys = re.findall(r"`([a-z][a-z0-9_]*)`", line)
                        self.assertGreater(len(keys), 0)
                        self.assertTrue(
                            set(keys).issubset(valid_config_keys),
                            f"{adapter_name} SKILL.md lists unknown config keys: {set(keys) - valid_config_keys}",
                        )


class TestAdapterTemplates(unittest.TestCase):
    def setUp(self) -> None:
        self.repo_root = get_repo_root()
        self.ag_hooks_tmpl = self.repo_root / "adapters" / "antigravity" / "hooks.json.tmpl"
        self.claude_hooks_tmpl = self.repo_root / "adapters" / "claude-code" / "settings.hooks.json.tmpl"
        self.codex_mcp_tmpl = self.repo_root / "adapters" / "codex-universal" / "mcp_config.snippet.json.tmpl"
        self.win_vars = {
            "PYTHON_EXE": r"C:\Program Files\Python312\python.exe",
            "CORE_DIR": r"D:\Test Data\cet-english-coach\core",
            "DATA_HOME": r"D:\Test Data\cet home",
        }
        self.posix_vars = {
            "PYTHON_EXE": "/usr/local/bin/python3",
            "CORE_DIR": "/opt/cet coach/core",
            "DATA_HOME": "/var/tmp/cet home",
        }

    def test_antigravity_hooks_template_hydration_and_schema(self) -> None:
        raw = self.ag_hooks_tmpl.read_text(encoding="utf-8")
        for label, mapping in (("windows", self.win_vars), ("posix", self.posix_vars)):
            with self.subTest(platform=label):
                hydrated = _hydrate_template(raw, mapping)
                self.assertEqual(PLACEHOLDER_RE.findall(hydrated), [])
                parsed = json.loads(hydrated)

                self.assertEqual(set(parsed.keys()), {"cet-english-coach"})
                group = parsed["cet-english-coach"]
                self.assertIs(group["enabled"], True)

                for event_name, expected_subcmd in (
                    ("SessionStart", "antigravity-session-start"),
                    ("PreInvocation", "antigravity-pre-invocation"),
                ):
                    handlers = group[event_name]
                    self.assertIsInstance(handlers, list)
                    self.assertEqual(len(handlers), 1)
                    handler = handlers[0]
                    self.assertEqual(handler["type"], "command")
                    self.assertEqual(handler["timeout"], 5)

                    cmd = handler["command"]
                    self.assertIsInstance(cmd, str)
                    self.assertFalse(
                        cmd.endswith('"'),
                        f"Antigravity {event_name} command must not end with quote (Windows cmd /c safety)",
                    )
                    self.assertTrue(cmd.endswith(f" {expected_subcmd}"))
                    self.assertIn(f'"{mapping["PYTHON_EXE"]}"', cmd)
                    self.assertIn("./scripts/hook_adapter.py", cmd)
                    self.assertIn(f'--data-home "{mapping["DATA_HOME"]}"', cmd)
                    self.assertLess(cmd.index("--data-home"), cmd.index(expected_subcmd))
                    tokens = shlex.split(cmd, posix=(label == "posix"))
                    cleaned_tokens = [tok.strip('"') for tok in tokens]
                    self.assertEqual(cleaned_tokens[0], mapping["PYTHON_EXE"])
                    self.assertEqual(cleaned_tokens[1], "./scripts/hook_adapter.py")
                    parsed_cmd, parsed_home = _parse_hook_args(cleaned_tokens[2:])
                    self.assertEqual(parsed_cmd, expected_subcmd)
                    self.assertEqual(parsed_home, mapping["DATA_HOME"])

    def test_claude_code_hooks_template_hydration_and_schema(self) -> None:
        raw = self.claude_hooks_tmpl.read_text(encoding="utf-8")
        for label, mapping in (("windows", self.win_vars), ("posix", self.posix_vars)):
            with self.subTest(platform=label):
                hydrated = _hydrate_template(raw, mapping)
                self.assertEqual(PLACEHOLDER_RE.findall(hydrated), [])
                parsed = json.loads(hydrated)

                self.assertEqual(set(parsed.keys()), {"hooks"})
                ups = parsed["hooks"]["UserPromptSubmit"]
                self.assertIsInstance(ups, list)
                self.assertEqual(len(ups), 1)
                inner_hooks = ups[0]["hooks"]
                self.assertIsInstance(inner_hooks, list)
                self.assertEqual(len(inner_hooks), 1)

                handler = inner_hooks[0]
                self.assertEqual(handler["type"], "command")
                self.assertEqual(handler["timeout"], 5)

                cmd = handler["command"]
                self.assertIsInstance(cmd, str)
                self.assertFalse(
                    cmd.endswith('"'),
                    "Claude Code hook command must not end with quote (Windows cmd /c safety)",
                )
                self.assertTrue(cmd.endswith(" claude-prompt"))
                self.assertIn(f'"{mapping["PYTHON_EXE"]}"', cmd)
                self.assertIn(f'"{mapping["CORE_DIR"]}/hook_adapter.py"', cmd)
                self.assertIn(f'--data-home "{mapping["DATA_HOME"]}"', cmd)
                self.assertLess(cmd.index("--data-home"), cmd.index("claude-prompt"))
                tokens = shlex.split(cmd, posix=(label == "posix"))
                cleaned_tokens = [tok.strip('"') for tok in tokens]
                self.assertEqual(cleaned_tokens[0], mapping["PYTHON_EXE"])
                self.assertEqual(cleaned_tokens[1], f'{mapping["CORE_DIR"]}/hook_adapter.py')
                parsed_cmd, parsed_home = _parse_hook_args(cleaned_tokens[2:])
                self.assertEqual(parsed_cmd, "claude-prompt")
                self.assertEqual(parsed_home, mapping["DATA_HOME"])

    def test_codex_mcp_template_hydration_and_schema(self) -> None:
        raw = self.codex_mcp_tmpl.read_text(encoding="utf-8")
        for label, mapping in (("windows", self.win_vars), ("posix", self.posix_vars)):
            with self.subTest(platform=label):
                hydrated = _hydrate_template(raw, mapping)
                self.assertEqual(PLACEHOLDER_RE.findall(hydrated), [])
                parsed = json.loads(hydrated)

                self.assertEqual(set(parsed.keys()), {"mcpServers"})
                server = parsed["mcpServers"]["cet-english-coach"]
                self.assertEqual(server["command"], mapping["PYTHON_EXE"])
                self.assertEqual(
                    server["args"],
                    [
                        f'{mapping["CORE_DIR"]}/mcp_server.py',
                        "--data-home",
                        mapping["DATA_HOME"],
                    ],
                )


if __name__ == "__main__":
    unittest.main()
