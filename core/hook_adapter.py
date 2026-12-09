"""Fail-open Antigravity and Claude Code hook adapters for CET-4/6 English Coach.

Zero external dependencies (Python 3.9+ stdlib only). Designed for `< 100ms`
hook execution on Windows and POSIX, strict protojson camelCase output for
Antigravity (`{"injectSteps": [{"systemMessage": {"systemMessage": "..."}}]}`
or `{}`), and Claude Code `UserPromptSubmit` output.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Optional, Union

if __package__ in (None, ""):
    _REPO_ROOT = str(Path(__file__).resolve().parent.parent)
    if _REPO_ROOT not in sys.path:
        sys.path.insert(0, _REPO_ROOT)

from core.coach_engine import build_session_warmup, build_turn_pack

TRANSCRIPT_TAIL_MAX_BYTES = 65536
VALID_COMMANDS = frozenset(
    {
        "antigravity-session-start",
        "antigravity-pre-invocation",
        "claude-prompt",
    }
)
_USER_RECORD_TYPES = frozenset(
    {
        "user",
        "user_input",
        "human",
        "user_message",
        "cortex_step_type_user_input",
    }
)
_SKIP_CONTENT_PART_TYPES = frozenset(
    {
        "tool_use",
        "tool_result",
        "thinking",
        "image",
        "image_url",
        "audio",
        "video",
    }
)


def _reconfigure_utf8_stdio() -> None:
    """Force UTF-8 encoding on stdio streams safely (critical on Windows)."""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _make_antigravity_inject(text: str) -> dict[str, Any]:
    """Return strict Antigravity protojson injection dict, or `{}` if empty."""
    cleaned = (text or "").strip()
    if not cleaned:
        return {}
    return {
        "injectSteps": [
            {
                "systemMessage": {
                    "systemMessage": cleaned,
                }
            }
        ]
    }


def _extract_conversation_id(payload: dict[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        val = payload.get(key)
        if isinstance(val, str):
            stripped = val.strip()
            if stripped:
                return stripped
        elif isinstance(val, int) and not isinstance(val, bool):
            return str(val)
    return "default"


def _is_first_invocation(payload: dict[str, Any]) -> bool:
    """Antigravity `invocationNum` is 0-indexed and omitted by proto3 when 0."""
    if "invocationNum" not in payload:
        return True
    val = payload["invocationNum"]
    if val is None:
        return True
    if isinstance(val, bool):
        return False
    return isinstance(val, int) and val == 0


def _extract_text_from_value(value: Any, depth: int = 0) -> str:
    """Recursively extract user text from common JSON transcript value shapes."""
    if depth > 4 or value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        parts: list[str] = []
        for item in value:
            part = _extract_text_from_value(item, depth + 1)
            if part:
                parts.append(part)
        return "\n".join(parts).strip()
    if isinstance(value, dict):
        part_type = value.get("type")
        if isinstance(part_type, str) and part_type.strip().lower() in _SKIP_CONTENT_PART_TYPES:
            return ""
        for key in ("items", "text", "userResponse", "content", "prompt"):
            if key in value:
                extracted = _extract_text_from_value(value.get(key), depth + 1)
                if extracted:
                    return extracted
    return ""


def _extract_user_text_from_record(record: dict[str, Any]) -> str:
    """Extract user input text from a single parsed JSONL transcript record."""
    # 1. Antigravity transcript format: {"userInput": {"items": [{"text": "..."}]}}
    if "userInput" in record:
        extracted = _extract_text_from_value(record.get("userInput"))
        if extracted:
            return extracted

    step = record.get("step")
    if isinstance(step, dict) and "userInput" in step:
        extracted = _extract_text_from_value(step.get("userInput"))
        if extracted:
            return extracted

    # 2. Standard role/content message: {"role": "user", "content": ...}
    role = record.get("role")
    if isinstance(role, str) and role.strip().lower() == "user":
        for key in ("content", "text", "prompt"):
            if key in record:
                extracted = _extract_text_from_value(record.get(key))
                if extracted:
                    return extracted

    # 3. Nested message format: {"message": {"role": "user", "content": ...}}
    message = record.get("message")
    if isinstance(message, dict):
        msg_role = message.get("role")
        if isinstance(msg_role, str) and msg_role.strip().lower() == "user":
            for key in ("content", "text", "prompt"):
                if key in message:
                    extracted = _extract_text_from_value(message.get(key))
                    if extracted:
                        return extracted

    # 4. Typed event format: {"type": "user" | "USER_INPUT", ...}
    rec_type = record.get("type")
    if isinstance(rec_type, str) and rec_type.strip().lower() in _USER_RECORD_TYPES:
        for key in ("userInput", "text", "content", "prompt", "input", "message"):
            if key in record:
                val = record.get(key)
                if key == "message" and isinstance(val, dict):
                    nested_role = val.get("role")
                    if isinstance(nested_role, str) and nested_role.strip().lower() != "user":
                        continue
                extracted = _extract_text_from_value(val)
                if extracted:
                    return extracted

    return ""


def _extract_last_user_input_from_transcript(
    transcript_path: Any,
    max_bytes: int = TRANSCRIPT_TAIL_MAX_BYTES,
) -> str:
    """Bounded 64 KB reverse-tail scan over a JSONL transcript for the latest user text."""
    if not isinstance(transcript_path, (str, Path)):
        return ""
    raw_path = str(transcript_path).strip()
    if not raw_path:
        return ""

    path = Path(raw_path)
    try:
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            file_size = fh.tell()
            if file_size <= 0:
                return ""
            start_offset = max(0, file_size - max_bytes)
            fh.seek(start_offset, os.SEEK_SET)
            chunk = fh.read(max_bytes)
    except OSError:
        return ""

    raw_lines = chunk.splitlines()
    if start_offset > 0:
        # Discard the first line when seeking mid-file because it may be truncated.
        raw_lines = raw_lines[1:]

    for raw_line in reversed(raw_lines):
        line = raw_line.decode("utf-8", errors="replace").strip()
        if not line or not line.startswith("{"):
            continue
        try:
            record = json.loads(line)
        except (ValueError, TypeError):
            continue
        if not isinstance(record, dict):
            continue
        extracted = _extract_user_text_from_record(record)
        if extracted:
            return extracted

    return ""


def handle_antigravity_session_start(
    payload: dict[str, Any],
    data_home: Optional[Union[str, Path]] = None,
) -> dict[str, Any]:
    """Handle Antigravity `SessionStart` hook with strict protojson output."""
    try:
        data = payload if isinstance(payload, dict) else {}
        conv_id = _extract_conversation_id(
            data,
            ("conversationId", "conversation_id", "session_id", "sessionId"),
        )
        raw_topic = data.get("topic")
        topic = raw_topic.strip() if isinstance(raw_topic, str) else ""
        warmup = build_session_warmup(
            conversation_id=conv_id,
            data_home=data_home,
            topic=topic,
        )
        return _make_antigravity_inject(str(warmup.get("text") or ""))
    except Exception:
        return {}


def handle_antigravity_pre_invocation(
    payload: dict[str, Any],
    data_home: Optional[Union[str, Path]] = None,
) -> dict[str, Any]:
    """Handle Antigravity `PreInvocation` hook (fires only on invocationNum None or 0)."""
    try:
        if not isinstance(payload, dict):
            return {}
        if not _is_first_invocation(payload):
            return {}

        raw_input = payload.get("lastUserInput")
        user_text = raw_input.strip() if isinstance(raw_input, str) else ""
        if not user_text:
            transcript_path = payload.get("transcriptPath") or payload.get("transcript_path")
            user_text = _extract_last_user_input_from_transcript(transcript_path)
        if not user_text:
            return {}

        conv_id = _extract_conversation_id(
            payload,
            ("conversationId", "conversation_id", "session_id", "sessionId"),
        )
        pack = build_turn_pack(
            user_text=user_text,
            conversation_id=conv_id,
            data_home=data_home,
        )
        if pack.get("skipped"):
            return {}
        return _make_antigravity_inject(str(pack.get("text") or ""))
    except Exception:
        return {}


def handle_claude_user_prompt(
    payload: dict[str, Any],
    data_home: Optional[Union[str, Path]] = None,
) -> dict[str, Any]:
    """Handle Claude Code `UserPromptSubmit` hook."""
    try:
        if not isinstance(payload, dict):
            return {}

        prompt = ""
        for key in ("prompt", "lastUserInput", "userPrompt"):
            val = payload.get(key)
            if isinstance(val, str) and val.strip():
                prompt = val.strip()
                break
        if not prompt:
            return {}

        conv_id = _extract_conversation_id(
            payload,
            ("session_id", "conversationId", "conversation_id", "sessionId"),
        )
        pack = build_turn_pack(
            user_text=prompt,
            conversation_id=conv_id,
            data_home=data_home,
        )
        if pack.get("skipped"):
            return {}

        text = str(pack.get("text") or "").strip()
        if not text:
            return {}
        return {
            "hookSpecificOutput": {
                "hookEventName": "UserPromptSubmit",
                "additionalContext": text,
            }
        }
    except Exception:
        return {}


def _parse_hook_args(argv: list[str]) -> tuple[Optional[str], Optional[str]]:
    """Parse `<subcommand>` and optional `--data-home DIR` (before or after subcommand)."""
    command: Optional[str] = None
    data_home: Optional[str] = None
    idx = 0
    total = len(argv)
    while idx < total:
        tok = argv[idx]
        if tok == "--data-home":
            if idx + 1 >= total:
                return None, None
            data_home = argv[idx + 1]
            idx += 2
        elif tok.startswith("--data-home="):
            data_home = tok.split("=", 1)[1]
            idx += 1
        elif tok.startswith("-"):
            return None, None
        else:
            if command is not None or tok not in VALID_COMMANDS:
                return None, None
            command = tok
            idx += 1
    return command, data_home


def _emit_json_stdout(obj: dict[str, Any]) -> None:
    try:
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    except Exception:
        pass


def main(argv: Optional[list[str]] = None) -> int:
    """CLI entrypoint for hook adapters; always fails open to `{}` and exit code `0`."""
    _reconfigure_utf8_stdio()
    try:
        raw_args = list(sys.argv[1:] if argv is None else argv)
        command, data_home = _parse_hook_args(raw_args)
        if command is None:
            _emit_json_stdout({})
            return 0

        raw_stdin = ""
        if sys.stdin is not None and not sys.stdin.isatty():
            raw_stdin = sys.stdin.read()

        cleaned_stdin = raw_stdin.lstrip("\ufeff").strip()
        if cleaned_stdin:
            payload = json.loads(cleaned_stdin)
            if not isinstance(payload, dict):
                _emit_json_stdout({})
                return 0
        else:
            payload = {}

        if command == "antigravity-session-start":
            result = handle_antigravity_session_start(payload, data_home=data_home)
        elif command == "antigravity-pre-invocation":
            result = handle_antigravity_pre_invocation(payload, data_home=data_home)
        else:
            result = handle_claude_user_prompt(payload, data_home=data_home)

        _emit_json_stdout(result if isinstance(result, dict) else {})
        return 0
    except Exception:
        _emit_json_stdout({})
        return 0


if __name__ == "__main__":
    sys.exit(main())
