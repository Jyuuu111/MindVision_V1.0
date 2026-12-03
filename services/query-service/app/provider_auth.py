"""Query-service credential resolver; kept standalone for direct service runs."""
from __future__ import annotations

import os
from pathlib import Path
from dotenv import load_dotenv, dotenv_values

_LAUNCH_ENV_KEYS = frozenset(os.environ)
_ENV_FILE = Path(__file__).resolve().parents[3] / ".env"
_INITIAL_FILE_VALUES = dotenv_values(_ENV_FILE)
load_dotenv(_ENV_FILE, override=False)


def env_value(name: str, default: str = "") -> str:
    current = os.getenv(name, "")
    initial_file_value = str(_INITIAL_FILE_VALUES.get(name) or "")
    if current and (name in _LAUNCH_ENV_KEYS or current != initial_file_value):
        return current
    try:
        latest = dotenv_values(_ENV_FILE).get(name)
    except OSError:
        latest = None
    return str(latest or default)


def _root() -> Path:
    return Path(__file__).resolve().parents[3]


def resolve_api_key(env_name: str) -> tuple[str, str]:
    explicit = env_value(env_name).strip()
    if explicit:
        return explicit, env_name
    if env_name != "DASHSCOPE_API_KEY":
        dashscope_key = env_value("DASHSCOPE_API_KEY").strip()
        if dashscope_key:
            return dashscope_key, "DASHSCOPE_API_KEY"
    configured_path = os.getenv("MINDVISION_API_KEY_FILE", "").strip()
    candidate = Path(configured_path) if configured_path else _root() / "apikey.txt"
    target = candidate if candidate.is_absolute() else _root() / candidate
    try:
        lines = [line.strip() for line in target.read_text(encoding="utf-8").splitlines() if line.strip()]
    except OSError:
        lines = []
    try:
        index = int(os.getenv("MINDVISION_API_KEY_INDEX", "0"))
    except ValueError:
        index = 0
    return (lines[index], f"{target}[{index}]") if 0 <= index < len(lines) else ("", f"{target}[{index}]")
