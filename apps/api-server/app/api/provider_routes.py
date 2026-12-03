from __future__ import annotations

import time
import sys
from pathlib import Path

ORCH = Path(__file__).resolve().parents[4] / "services" / "orchestrator-service" / "app"
if str(ORCH) not in sys.path:
    sys.path.insert(0, str(ORCH))

from fastapi import APIRouter, Depends

from app.core.auth import require_admin

from provider_auth import env_value, provider_diagnostics, resolve_api_key

router = APIRouter()


@router.get("/provider/status")
def provider_status():
    """Return non-secret provider configuration diagnostics."""
    return provider_diagnostics()


@router.post("/provider/test", dependencies=[Depends(require_admin)])
async def provider_test():
    """Perform one zero-completion models request for the configured Query Agent."""
    key, source = resolve_api_key("QUERY_ENGINE_API_KEY")
    base_url = env_value("QUERY_ENGINE_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1")
    model = env_value("QUERY_ENGINE_MODEL_NAME", "qwen-plus")
    if not key:
        return {"status": "config_required", "source": source, "base_url": base_url, "model": model}
    started = time.perf_counter()
    client = None
    try:
        from openai import AsyncOpenAI

        client = AsyncOpenAI(api_key=key, base_url=base_url, max_retries=0, timeout=15.0)
        await client.models.list()
        return {
            "status": "ok",
            "source": source,
            "base_url": base_url,
            "model": model,
            "latency_ms": round((time.perf_counter() - started) * 1000, 3),
            "token_cost": 0,
        }
    except Exception as exc:
        return {
            "status": "provider_error",
            "error_type": type(exc).__name__,
            "error": "authentication_or_provider_error",
            "source": source,
            "base_url": base_url,
            "model": model,
            "latency_ms": round((time.perf_counter() - started) * 1000, 3),
            "token_cost": 0,
        }
    finally:
        if client is not None:
            await client.close()
