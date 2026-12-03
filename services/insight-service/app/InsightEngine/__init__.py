from __future__ import annotations

from pathlib import Path

_lower_package = Path(__file__).resolve().parents[1] / "insight_engine"
__path__ = [str(_lower_package)]

try:
    from insight_engine import *  # noqa: F401,F403
except Exception:
    pass
