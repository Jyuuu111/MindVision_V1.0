"""Safe provider credential resolution for local development."""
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


def project_root() -> Path:
    return Path(__file__).resolve().parents[3]


def key_file_path() -> Path:
    configured = os.getenv("MINDVISION_API_KEY_FILE", "").strip()
    if not configured:
        return project_root() / "apikey.txt"
    candidate = Path(configured)
    return candidate if candidate.is_absolute() else project_root() / candidate


def read_key_lines(path: Path | None = None) -> list[str]:
    target = path or key_file_path()
    try:
        return [line.strip() for line in target.read_text(encoding="utf-8").splitlines() if line.strip()]
    except OSError:
        return []


def resolve_api_key(env_name: str, index: int | None = None) -> tuple[str, str]:
    explicit = env_value(env_name).strip()
    if explicit:
        return explicit, env_name
    # DashScope is Alibaba Bailian's standard environment variable name.
    if env_name != "DASHSCOPE_API_KEY":
        dashscope_key = env_value("DASHSCOPE_API_KEY").strip()
        if dashscope_key:
            return dashscope_key, "DASHSCOPE_API_KEY"
    try:
        selected = int(os.getenv("MINDVISION_API_KEY_INDEX", "0")) if index is None else index
    except ValueError:
        selected = 0
    keys = read_key_lines()
    if 0 <= selected < len(keys):
        return keys[selected], f"{key_file_path()}[{selected}]"
    return "", f"{key_file_path()}[{selected}]"


def provider_diagnostics(env_name: str = "QUERY_ENGINE_API_KEY") -> dict[str, object]:
    key, source = resolve_api_key(env_name)
    try:
        index = int(os.getenv("MINDVISION_API_KEY_INDEX", "0") or 0)
    except ValueError:
        index = 0
    return {
        "configured": bool(key),
        "source": source,
        "key_count": len(read_key_lines()),
        "key_index": index,
        "base_url": env_value("QUERY_ENGINE_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1"),
        "model": env_value("QUERY_ENGINE_MODEL_NAME", "qwen-plus"),
        "warning": "The key, endpoint and model must belong to the same provider region/workspace. User-entered per-agent settings override these defaults.",
    }
