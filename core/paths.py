"""Unified path resolution and configuration helpers for CET-4/6 English Coach.

All runtime user state (`config.json`, `cet_coach.sqlite`, `progress.sqlite`,
and `custom_imports/`) lives in a single persistent directory outside the Git
repository and installed plugin folders (`~/.cet-english-coach/` by default,
overridable via `CET_COACH_HOME` or an explicit argument).
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Optional, Union

DATA_HOME_ENV_VAR = "CET_COACH_HOME"
DEFAULT_DATA_DIR_NAME = ".cet-english-coach"


def get_repo_root() -> Path:
    """Return the root directory containing `core/`, `data/`, and `config.default.json`."""
    return Path(__file__).resolve().parent.parent


def get_data_home(override: Optional[Union[str, Path]] = None) -> Path:
    """Resolve persistent user state directory.

    Priority:
    1. Explicit `override` argument (if non-empty)
    2. `CET_COACH_HOME` environment variable (if non-empty)
    3. `~/.cet-english-coach`
    """
    if override is not None:
        raw = str(override).strip()
        if raw:
            return Path(raw).expanduser()

    env_val = os.environ.get(DATA_HOME_ENV_VAR, "").strip()
    if env_val:
        return Path(env_val).expanduser()

    return Path.home() / DEFAULT_DATA_DIR_NAME


def _resolve_base(data_home: Optional[Union[str, Path]] = None) -> Path:
    if data_home is None:
        return get_data_home()
    return Path(data_home).expanduser()


def get_content_db_path(data_home: Optional[Path] = None) -> Path:
    """Return the path to the compiled read-only content SQLite database."""
    return _resolve_base(data_home) / "cet_coach.sqlite"


def get_progress_db_path(data_home: Optional[Path] = None) -> Path:
    """Return the path to the persistent user spaced-repetition progress database."""
    return _resolve_base(data_home) / "progress.sqlite"


def get_config_path(data_home: Optional[Path] = None) -> Path:
    """Return the path to the user's `config.json` override file."""
    return _resolve_base(data_home) / "config.json"


def get_custom_imports_dir(data_home: Optional[Path] = None) -> Path:
    """Return the path to the persistent directory holding imported custom CSV/JSON datasets."""
    return _resolve_base(data_home) / "custom_imports"


def _load_default_config() -> dict[str, Any]:
    default_path = get_repo_root() / "config.default.json"
    with default_path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError("config.default.json must contain a JSON object")
    return dict(data)


def load_config(data_home: Optional[Path] = None) -> dict[str, Any]:
    """Load `config.default.json` merged with any overrides in user `config.json`."""
    merged = _load_default_config()
    user_cfg_path = get_config_path(data_home)
    if user_cfg_path.is_file():
        try:
            with user_cfg_path.open("r", encoding="utf-8") as fh:
                user_cfg = json.load(fh)
            if isinstance(user_cfg, dict):
                merged.update(user_cfg)
        except (OSError, json.JSONDecodeError):
            # Fail open to defaults if user config is temporarily unreadable or malformed.
            pass
    return merged


def save_config(cfg: dict[str, Any], data_home: Optional[Path] = None) -> Path:
    """Atomically write `cfg` to `config.json` under `data_home` and return its path."""
    cfg_path = get_config_path(data_home)
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(cfg, indent=2, ensure_ascii=False) + "\n"

    tmp_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=cfg_path.parent,
            prefix=".config.",
            suffix=".tmp",
            delete=False,
        ) as tmp_fh:
            tmp_fh.write(payload)
            tmp_path = Path(tmp_fh.name)
        os.replace(tmp_path, cfg_path)
    except Exception:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise

    return cfg_path
