from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from tenacity import AsyncRetrying, retry_if_exception_type, stop_after_attempt, wait_random_exponential

T = TypeVar("T")


class TransientProviderError(RuntimeError):
    """Provider failure eligible for retry (timeout, 429 or 5xx)."""


class IdempotencyStore:
    def __init__(self) -> None:
        self._values: dict[str, Any] = {}
        self._lock = asyncio.Lock()

    async def run_once(self, key: str, operation: Callable[[], Awaitable[T]]) -> tuple[T, bool]:
        async with self._lock:
            if key in self._values:
                return self._values[key], True
            value = await operation()
            self._values[key] = value
            return value, False


async def run_with_policy(
    operation: Callable[[], Awaitable[T]],
    *,
    timeout_seconds: float = 30.0,
    attempts: int = 3,
) -> tuple[T, int, float]:
    """Retry only explicit transient failures and return attempts/latency."""
    started = time.perf_counter()
    attempt_count = 0
    async for attempt in AsyncRetrying(
        stop=stop_after_attempt(attempts),
        wait=wait_random_exponential(multiplier=0.1, max=2),
        retry=retry_if_exception_type((TransientProviderError, TimeoutError, asyncio.TimeoutError)),
        reraise=True,
    ):
        with attempt:
            attempt_count += 1
            value = await asyncio.wait_for(operation(), timeout=timeout_seconds)
            return value, attempt_count, (time.perf_counter() - started) * 1000
    raise RuntimeError("retry policy exhausted")
