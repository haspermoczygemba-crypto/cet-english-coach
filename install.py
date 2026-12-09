#!/usr/bin/env python3
"""Cross-platform installer for CET-4/6 English Coach.

Installs self-contained adapter bundles for Antigravity, Codex, Claude Code, or
universal MCP/CLI agents while keeping all persistent user state (`config.json`,
`cet_coach.sqlite`, `progress.sqlite`, and `custom_imports/`) inside `data_home`
(`~/.cet-english-coach/` by default, overridable via `--data-home` or
`CET_COACH_HOME`).

Safety guarantees:
- Python 3.9+ standard library only (zero third-party dependencies).
- Reinstalling with `--force` refreshes the target bundle and recompiles
  `cet_coach.sqlite` while strictly preserving `progress.sqlite`,
  `custom_imports/`, and unmodified keys in `config.json`.
- Never reads, modifies, or overwrites `~/.gemini/config/config.json`,
  `~/.codex/AGENTS.md`, or `~/.claude/settings.json`.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional, Union

_REPO_ROOT = str(Path(__file__).resolve().parent)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from core.build_db import build_database
from core.coach_engine import VALID_EXAM_TRACKS
from core.paths import (
    get_config_path,
    get_content_db_path,
    get_custom_imports_dir,
    get_data_home,
    get_repo_root,
    load_config,
    save_config,
)

VALID_TARGETS: frozenset[str] = frozenset({"antigravity", "codex", "claude", "universal"})
PLACEHOLDER_RE = re.compile(r"\{\{([A-Z0-9_]+)\}\}")

BUILTIN_DATA_FILES: tuple[str, ...] = (
    "sample_cet.json",
    "cefr_stopwords.json",
    "topic_keywords.json",
)

OPEN_WORDLIST_SOURCES: tuple[tuple[str, str], ...] = (
    (
        "CET4_T.json",
        "https://raw.githubusercontent.com/RealKai42/qwerty-learner/master/public/dicts/CET4_T.json",
    ),
    (
        "CET6_T.json",
        "https://raw.githubusercontent.com/RealKai42/qwerty-learner/master/public/dicts/CET6_T.json",
    ),
)

USER_AGENT = "cet-english-coach-installer/0.1.0 (Python-urllib)"

HOOK_SHIM_SOURCE = '''#!/usr/bin/env python3
"""Self-contained Antigravity hook shim delegating to core.hook_adapter."""

from __future__ import annotations

import sys
from pathlib import Path

_BUNDLE_ROOT = str(Path(__file__).resolve().parent.parent)
if _BUNDLE_ROOT not in sys.path:
    sys.path.insert(0, _BUNDLE_ROOT)

from core.hook_adapter import main

if __name__ == "__main__":
    raise SystemExit(main())
'''


def _reconfigure_utf8_stdio() -> None:
    """Safely enforce UTF-8 stdio streams on Windows consoles."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _resolve_default_dest(target: str) -> Path:
    if target == "antigravity":
        return Path.home() / ".gemini" / "config" / "plugins" / "cet-english-coach"
    if target == "codex":
        return Path.home() / ".codex" / "skills" / "cet-coach"
    if target == "claude":
        return Path.home() / ".claude" / "skills" / "cet-coach"
    if target == "universal":
        return Path.cwd() / "cet-english-coach-bundle"
    raise ValueError(f"Unsupported target: {target!r}. Expected one of: {sorted(VALID_TARGETS)}")


def _resolve_python_executable(python_exe: Optional[str] = None) -> str:
    if python_exe is not None:
        cleaned = str(python_exe).strip()
        if not cleaned:
            raise ValueError("python_exe must not be empty")
        return cleaned

    candidate = (sys.executable or "").strip()
    if candidate and Path(candidate).is_file():
        return candidate

    fallback = shutil.which("python3") or shutil.which("python")
    if fallback:
        return fallback
    raise FileNotFoundError("Unable to resolve a valid Python executable path")


def _hydrate_json_template(template_path: Path, mapping: dict[str, str]) -> str:
    """Hydrate `{{KEY}}` placeholders with JSON-escaped strings and validate JSON."""
    if not template_path.is_file():
        raise FileNotFoundError(f"Adapter template not found: {template_path}")

    raw = template_path.read_text(encoding="utf-8")

    def _replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in mapping:
            return match.group(0)
        return json.dumps(str(mapping[key]), ensure_ascii=False)[1:-1]

    hydrated = PLACEHOLDER_RE.sub(_replace, raw)
    remaining = PLACEHOLDER_RE.findall(hydrated)
    if remaining:
        raise ValueError(
            f"Template {template_path.name} has unhydrated placeholder(s): {sorted(set(remaining))}"
        )

    try:
        json.loads(hydrated)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Hydrated JSON template {template_path.name} is invalid JSON: {exc}") from exc

    return hydrated if hydrated.endswith("\n") else hydrated + "\n"


def _atomic_write_text(dest_path: Path, content: str) -> None:
    """Atomically write UTF-8 text to `dest_path` using a same-directory temp file."""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=dest_path.parent,
            prefix=f".{dest_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_fh:
            tmp_fh.write(content)
            tmp_path = Path(tmp_fh.name)
        os.replace(tmp_path, dest_path)
    except Exception:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def _open_url(request: urllib.request.Request, opener: Any, timeout: float) -> Any:
    if opener is None:
        return urllib.request.urlopen(request, timeout=timeout)
    open_method = getattr(opener, "open", None)
    if callable(open_method):
        return open_method(request, timeout=timeout)
    try:
        return opener(request, timeout=timeout)
    except TypeError:
        return opener(request)


def _read_response_bytes(resp: Any) -> bytes:
    if hasattr(resp, "__enter__") and hasattr(resp, "__exit__"):
        with resp as stream:
            raw = stream.read()
    else:
        try:
            raw = resp.read()
        finally:
            close_fn = getattr(resp, "close", None)
            if callable(close_fn):
                close_fn()

    if isinstance(raw, str):
        return raw.encode("utf-8")
    if isinstance(raw, (bytes, bytearray)):
        return bytes(raw)
    raise ValueError(f"Unexpected response payload type: {type(raw).__name__}")


def _validate_wordlist_json(raw_bytes: bytes, source_url: str) -> str:
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError(f"Invalid UTF-8 wordlist payload from {source_url}: {exc}") from exc

    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON wordlist payload from {source_url}: {exc}") from exc

    if not isinstance(parsed, list) or len(parsed) == 0:
        raise ValueError(f"Expected non-empty JSON list from {source_url}")

    has_word_entry = False
    for item in parsed:
        if not isinstance(item, dict):
            raise ValueError(f"Expected JSON object entries in wordlist from {source_url}")
        raw_word = item.get("name") or item.get("word")
        if isinstance(raw_word, str) and raw_word.strip():
            has_word_entry = True

    if not has_word_entry:
        raise ValueError(f"Wordlist from {source_url} does not contain recognizable word entries")

    return text if text.endswith("\n") else text + "\n"


def fetch_open_wordlists(
    data_home: Union[str, Path],
    opener: Any = None,
    timeout: float = 20.0,
) -> list[Path]:
    """Download public community CET-4/6 JSON wordlists into `<data_home>/custom_imports/`.

    Downloads are validated in memory before any files are atomically written so
    invalid or partial payloads never leave broken files on disk. Files are saved
    only under `data_home/custom_imports/` (never inside the Git repository).
    """
    resolved_home = get_data_home(override=data_home).resolve()
    custom_dir = get_custom_imports_dir(resolved_home)

    validated_payloads: list[tuple[str, str]] = []
    for filename, url in OPEN_WORDLIST_SOURCES:
        request = urllib.request.Request(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/json",
            },
        )
        raw_bytes = _read_response_bytes(_open_url(request, opener=opener, timeout=timeout))
        text = _validate_wordlist_json(raw_bytes, source_url=url)
        validated_payloads.append((filename, text))

    written_paths: list[Path] = []
    for filename, text in validated_payloads:
        out_path = custom_dir / filename
        _atomic_write_text(out_path, text)
        written_paths.append(out_path)

    sys.stderr.write(
        "[cet-english-coach] Notice: Downloaded optional community CET-4/6 wordlists "
        "(CET4_T.json, CET6_T.json) from upstream qwerty-learner (GPL-3.0) directly into "
        f"{custom_dir}. These files are not redistributed in this MIT repository; "
        "please review DATA_ATTRIBUTION.md and upstream GPL-3.0 license terms.\n"
    )
    return written_paths


def _collect_core_files(repo_root: Path) -> list[Path]:
    core_dir = repo_root / "core"
    if not core_dir.is_dir():
        raise FileNotFoundError(f"Core runtime directory not found: {core_dir}")

    collected: list[Path] = []
    for path in core_dir.rglob("*"):
        if not path.is_file():
            continue
        if "__pycache__" in path.parts:
            continue
        if path.suffix.lower() in {".pyc", ".pyo"}:
            continue
        if path.suffix.lower() == ".py" or path.name == "rules_template.md":
            collected.append(path)
    collected.sort(key=lambda p: p.relative_to(core_dir).as_posix().lower())
    return collected


def _validate_safe_paths(dest_path: Path, data_home_path: Path, repo_root: Path) -> None:
    if dest_path == dest_path.parent:
        raise ValueError(f"Refusing to install directly into filesystem root: {dest_path}")
    if dest_path == repo_root or dest_path in repo_root.parents:
        raise ValueError(
            f"Destination {dest_path} must not be the repository root or one of its parents"
        )
    if dest_path == data_home_path or dest_path in data_home_path.parents:
        raise ValueError(
            f"Destination {dest_path} must not equal or contain data_home {data_home_path}"
        )
    custom_dir = get_custom_imports_dir(data_home_path)
    if dest_path == custom_dir or dest_path in custom_dir.parents:
        raise ValueError(
            f"Destination {dest_path} must not equal or contain custom_imports {custom_dir}"
        )


def _plan_bundle(
    target: str,
    repo_root: Path,
    dest_path: Path,
    data_home_path: Path,
    resolved_python: str,
) -> tuple[list[tuple[Path, Path]], list[tuple[Path, str, bool]]]:
    """Return `(copy_ops, write_ops)` where each write_op is `(dest, text, executable)`."""
    copy_ops: list[tuple[Path, Path]] = []
    write_ops: list[tuple[Path, str, bool]] = []

    core_dir = repo_root / "core"
    for src in _collect_core_files(repo_root):
        rel = src.relative_to(core_dir)
        copy_ops.append((src, dest_path / "core" / rel))

    for name in BUILTIN_DATA_FILES:
        src = repo_root / "data" / "builtin" / name
        if not src.is_file():
            raise FileNotFoundError(f"Missing builtin starter asset: {src}")
        copy_ops.append((src, dest_path / "data" / "builtin" / name))

    default_cfg_src = repo_root / "config.default.json"
    if not default_cfg_src.is_file():
        raise FileNotFoundError(f"Missing default config: {default_cfg_src}")
    copy_ops.append((default_cfg_src, dest_path / "config.default.json"))

    template_vars = {
        "PYTHON_EXE": resolved_python,
        "CORE_DIR": str(dest_path / "core"),
        "DATA_HOME": str(data_home_path),
    }

    if target == "antigravity":
        adapter_dir = repo_root / "adapters" / "antigravity"
        copy_ops.extend(
            [
                (adapter_dir / "plugin.json", dest_path / "plugin.json"),
                (adapter_dir / "rules" / "AGENTS.md", dest_path / "rules" / "AGENTS.md"),
                (
                    adapter_dir / "skills" / "cet-coach" / "SKILL.md",
                    dest_path / "skills" / "cet-coach" / "SKILL.md",
                ),
            ]
        )
        write_ops.append((dest_path / "scripts" / "hook_adapter.py", HOOK_SHIM_SOURCE, True))
        hooks_json = _hydrate_json_template(adapter_dir / "hooks.json.tmpl", template_vars)
        write_ops.append((dest_path / "hooks.json", hooks_json, False))

    elif target == "codex":
        adapter_dir = repo_root / "adapters" / "codex-universal"
        copy_ops.extend(
            [
                (adapter_dir / "skills" / "cet-coach" / "SKILL.md", dest_path / "SKILL.md"),
                (adapter_dir / "AGENTS.snippet.md", dest_path / "AGENTS.snippet.md"),
            ]
        )
        mcp_json = _hydrate_json_template(
            adapter_dir / "mcp_config.snippet.json.tmpl", template_vars
        )
        write_ops.append((dest_path / "mcp_config.snippet.json", mcp_json, False))

    elif target == "claude":
        adapter_dir = repo_root / "adapters" / "claude-code"
        copy_ops.extend(
            [
                (adapter_dir / "skills" / "cet-coach" / "SKILL.md", dest_path / "SKILL.md"),
                (adapter_dir / "CLAUDE.snippet.md", dest_path / "CLAUDE.snippet.md"),
            ]
        )
        hooks_json = _hydrate_json_template(
            adapter_dir / "settings.hooks.json.tmpl", template_vars
        )
        write_ops.append((dest_path / "settings.hooks.json", hooks_json, False))

    elif target == "universal":
        adapter_dir = repo_root / "adapters" / "codex-universal"
        copy_ops.extend(
            [
                (
                    adapter_dir / "skills" / "cet-coach" / "SKILL.md",
                    dest_path / "skills" / "cet-coach" / "SKILL.md",
                ),
                (adapter_dir / "AGENTS.snippet.md", dest_path / "AGENTS.snippet.md"),
            ]
        )
        mcp_json = _hydrate_json_template(
            adapter_dir / "mcp_config.snippet.json.tmpl", template_vars
        )
        write_ops.append((dest_path / "mcp_config.snippet.json", mcp_json, False))

    for src, _ in copy_ops:
        if not src.is_file():
            raise FileNotFoundError(f"Required adapter source file not found: {src}")

    return copy_ops, write_ops


def _build_next_steps(target: str, dest_path: Path, data_home_path: Path) -> list[str]:
    steps: list[str] = []
    if target == "antigravity":
        steps.extend(
            [
                f"Antigravity plugin installed at: {dest_path}",
                "Reload Antigravity (or reopen Plugins Manager) to discover the `cet-english-coach` plugin with rules, skill, and SessionStart/PreInvocation hooks.",
                "Note: Your existing `~/.gemini/config/config.json` was left untouched.",
            ]
        )
    elif target == "codex":
        steps.extend(
            [
                f"Codex skill bundle installed at: {dest_path}",
                f"Append `{dest_path / 'AGENTS.snippet.md'}` to your `~/.codex/AGENTS.md` (or project `AGENTS.md`) to activate the lightweight coaching rule.",
                f"Optional MCP: merge `{dest_path / 'mcp_config.snippet.json'}` into your MCP client config for `cet_session_pack` / `cet_search_exam` / `cet_study_stats`.",
                "Note: Your existing `~/.codex/AGENTS.md` was left untouched.",
            ]
        )
    elif target == "claude":
        steps.extend(
            [
                f"Claude Code skill bundle installed at: {dest_path}",
                f"Append `{dest_path / 'CLAUDE.snippet.md'}` to your `~/.claude/CLAUDE.md` (or project `CLAUDE.md`).",
                f"Merge `hooks.UserPromptSubmit` from `{dest_path / 'settings.hooks.json'}` into `~/.claude/settings.json` to enable automatic per-turn coaching.",
                "Note: Your existing `~/.claude/settings.json` was left untouched.",
            ]
        )
    elif target == "universal":
        steps.extend(
            [
                f"Universal self-contained bundle created at: {dest_path}",
                f"Register `{dest_path / 'skills' / 'cet-coach' / 'SKILL.md'}` and append `{dest_path / 'AGENTS.snippet.md'}` to your agent's rules/system prompt.",
                f"Merge `{dest_path / 'mcp_config.snippet.json'}` into your MCP client config (Cursor, Windsurf, Cline, Zed, etc.), or run `python \"{dest_path / 'core' / 'coach_engine.py'}\" session-pack` directly.",
            ]
        )

    steps.append(
        f"Persistent user data (config, compiled DB, SRS progress, custom imports) lives in: {data_home_path}"
    )
    return steps


def install_target(
    target: str,
    data_home: Optional[Union[str, Path]] = None,
    dest: Optional[Union[str, Path]] = None,
    import_paths: Optional[list[Union[str, Path]]] = None,
    native_lang: Optional[str] = None,
    exam_track: Optional[str] = None,
    force: bool = False,
    dry_run: bool = False,
    fetch_open: bool = False,
    python_exe: Optional[str] = None,
) -> dict[str, Any]:
    """Install a self-contained CET-4/6 English Coach bundle for `target`."""
    target_norm = (target or "").strip().lower()
    if target_norm not in VALID_TARGETS:
        raise ValueError(
            f"Unsupported target: {target!r}. Expected one of: {sorted(VALID_TARGETS)}"
        )

    track_norm: Optional[str] = None
    if exam_track is not None:
        track_norm = str(exam_track).strip()
        if track_norm not in VALID_EXAM_TRACKS:
            raise ValueError(
                f"Unsupported exam_track: {exam_track!r}. Expected one of: {sorted(VALID_EXAM_TRACKS)}"
            )

    lang_norm: Optional[str] = None
    if native_lang is not None:
        lang_norm = str(native_lang).strip()
        if not lang_norm:
            raise ValueError("native_lang must not be empty")

    resolved_python = _resolve_python_executable(python_exe)
    repo_root = get_repo_root().resolve()
    data_home_path = get_data_home(override=data_home).resolve()

    if dest is None or not str(dest).strip():
        dest_path = _resolve_default_dest(target_norm).resolve()
    else:
        dest_path = Path(dest).expanduser().resolve()

    _validate_safe_paths(dest_path, data_home_path, repo_root)

    normalized_imports: list[Path] = []
    if import_paths:
        for raw_src in import_paths:
            src_path = Path(raw_src).expanduser()
            if not src_path.exists():
                raise FileNotFoundError(f"Import source not found: {src_path}")
            normalized_imports.append(src_path)

    if dest_path.exists() and not force and not dry_run:
        raise FileExistsError(
            f"Destination already exists: {dest_path}. "
            f"Re-run with --force to refresh the bundle (user progress in {data_home_path} is preserved)."
        )

    copy_ops, write_ops = _plan_bundle(
        target=target_norm,
        repo_root=repo_root,
        dest_path=dest_path,
        data_home_path=data_home_path,
        resolved_python=resolved_python,
    )

    cfg = load_config(data_home_path)
    if lang_norm is not None:
        cfg["native_language"] = lang_norm
    if track_norm is not None:
        cfg["exam_track"] = track_norm

    planned_files = [str(dst) for _, dst in copy_ops] + [str(dst) for dst, _, _ in write_ops]
    planned_files.append(str(get_config_path(data_home_path)))
    planned_files.append(str(get_content_db_path(data_home_path)))
    if fetch_open:
        custom_dir = get_custom_imports_dir(data_home_path)
        for filename, _ in OPEN_WORDLIST_SOURCES:
            planned_files.append(str(custom_dir / filename))

    next_steps = _build_next_steps(target_norm, dest_path, data_home_path)

    if dry_run:
        return {
            "target": target_norm,
            "dest": str(dest_path),
            "data_home": str(data_home_path),
            "dry_run": True,
            "would_overwrite": dest_path.exists(),
            "planned_files": planned_files,
            "files_written": [],
            "fetched_wordlists": [],
            "db_summary": None,
            "config": cfg,
            "next_steps": next_steps,
        }

    # Fetch optional community wordlists before modifying an existing bundle so
    # network failures leave any previous installation intact.
    fetched_paths: list[Path] = []
    if fetch_open:
        fetched_paths = fetch_open_wordlists(data_home_path)

    if dest_path.exists():
        if dest_path.is_dir():
            shutil.rmtree(dest_path)
        else:
            dest_path.unlink()

    files_written: list[str] = []
    for src, dst in copy_ops:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        files_written.append(str(dst))

    for dst, content, make_executable in write_ops:
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(content, encoding="utf-8")
        if make_executable:
            try:
                dst.chmod(0o755)
            except OSError:
                pass
        files_written.append(str(dst))

    cfg_path = save_config(cfg, data_home_path)
    files_written.append(str(cfg_path))
    files_written.extend(str(p) for p in fetched_paths)

    db_summary = build_database(
        data_home=data_home_path,
        extra_sources=normalized_imports or None,
        copy_to_custom=True,
    )
    files_written.append(str(db_summary["db_path"]))

    return {
        "target": target_norm,
        "dest": str(dest_path),
        "data_home": str(data_home_path),
        "dry_run": False,
        "db_summary": db_summary,
        "config": cfg,
        "files_written": files_written,
        "fetched_wordlists": [str(p) for p in fetched_paths],
        "next_steps": next_steps,
    }


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Install CET-4/6 English Coach for Antigravity, Codex, Claude Code, or universal MCP/CLI agents."
    )
    parser.add_argument(
        "--target",
        required=True,
        choices=sorted(VALID_TARGETS),
        help="Target agent platform adapter to install.",
    )
    parser.add_argument(
        "--dest",
        default=None,
        help="Override bundle installation directory.",
    )
    parser.add_argument(
        "--data-home",
        default=None,
        help="Override persistent user state directory (defaults to $CET_COACH_HOME or ~/.cet-english-coach).",
    )
    parser.add_argument(
        "--import-data",
        action="append",
        dest="import_paths",
        default=[],
        metavar="PATH",
        help="CSV/JSON file or directory to import into <data_home>/custom_imports/ (repeatable).",
    )
    parser.add_argument(
        "--fetch-open-wordlists",
        action="store_true",
        help="Opt-in download of public community CET-4/6 JSON wordlists (upstream GPL-3.0) into <data_home>/custom_imports/.",
    )
    parser.add_argument(
        "--native-lang",
        default=None,
        help="Preferred explanation/gloss language code (e.g. zh-CN, zh-TW, ja, ko, es).",
    )
    parser.add_argument(
        "--track",
        default=None,
        choices=sorted(VALID_EXAM_TRACKS),
        help="Vocabulary track preference (cet4-first, cet4-only, cet6-only, cet4+6).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite existing destination bundle while preserving progress.sqlite, custom_imports/, and unmodified config keys.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview planned files and config without writing to disk.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Output structured JSON summary to stdout.",
    )
    return parser


def _print_human_summary(summary: dict[str, Any]) -> None:
    if summary.get("dry_run"):
        print(f"[Dry run] Planned installation for target={summary['target']}")
        print(f"  Bundle dest : {summary['dest']}")
        print(f"  Data home   : {summary['data_home']}")
        print(f"  Planned files ({len(summary.get('planned_files', []))}):")
        for item in summary.get("planned_files", []):
            print(f"    - {item}")
        print(
            f"  Config      : native_language={summary['config'].get('native_language')}, "
            f"exam_track={summary['config'].get('exam_track')}"
        )
        print("Next steps (after running without --dry-run):")
        for idx, step in enumerate(summary.get("next_steps", []), start=1):
            print(f"  {idx}. {step}")
        return

    db_info = summary.get("db_summary") or {}
    print(f"Installed CET-4/6 English Coach ({summary['target']})")
    print(f"  Bundle dest : {summary['dest']}")
    print(f"  Data home   : {summary['data_home']}")
    print(
        f"  Database    : words={db_info.get('words', 0)} "
        f"(high_freq={db_info.get('high_freq_words', 0)}), "
        f"exam_points={db_info.get('exam_points', 0)}, "
        f"exam_items={db_info.get('exam_items', 0)}, "
        f"fts={db_info.get('fts_enabled', False)}"
    )
    print(
        f"  Config      : native_language={summary['config'].get('native_language')}, "
        f"exam_track={summary['config'].get('exam_track')}"
    )
    print("Next steps:")
    for idx, step in enumerate(summary.get("next_steps", []), start=1):
        print(f"  {idx}. {step}")


def main(argv: Optional[list[str]] = None) -> int:
    """CLI entrypoint for `install.py`."""
    _reconfigure_utf8_stdio()
    parser = _build_arg_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        code = exc.code
        return code if isinstance(code, int) else 1

    try:
        summary = install_target(
            target=args.target,
            data_home=args.data_home,
            dest=args.dest,
            import_paths=args.import_paths or None,
            native_lang=args.native_lang,
            exam_track=args.track,
            force=args.force,
            dry_run=args.dry_run,
            fetch_open=args.fetch_open_wordlists,
        )
    except (FileExistsError, FileNotFoundError, ValueError, OSError, urllib.error.URLError) as exc:
        sys.stderr.write(f"Error: {exc}\n")
        return 1

    if args.as_json:
        print(json.dumps(summary, indent=2, ensure_ascii=False))
    else:
        _print_human_summary(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
