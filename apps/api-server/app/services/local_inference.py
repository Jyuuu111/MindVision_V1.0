"""Server-owned model profile for an individual professional run."""
import os
from pathlib import Path

from app.services import assistant_brain


LOCAL_MODEL = "qwen3.5:9b"


def member_connection(task, role):
    memory = task.get("memory") or {}
    if memory.get("model_profile") != "local_ollama":
        return assistant_brain._connection(assistant_brain._catalog()[role])

    # Docker Desktop reaches the host Ollama even when the host only listens on loopback.
    host = "host.docker.internal" if Path("/.dockerenv").exists() else "127.0.0.1"
    url = os.environ.get("MINDVISION_OLLAMA_BASE_URL") or f"http://{host}:11434/v1"
    return assistant_brain.Connection(model=memory.get("local_model") or LOCAL_MODEL,
                                      url=url, key="ollama", is_local=True)
