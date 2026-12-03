from __future__ import annotations

import time
from functools import wraps
from typing import Any, Callable


class RetryConfig:
    def __init__(
        self,
        max_retries: int = 3,
        initial_delay: float = 1.0,
        backoff_factor: float = 2.0,
        max_delay: float = 60.0,
        retry_on_exceptions: tuple[type[BaseException], ...] | None = None,
    ) -> None:
        self.max_retries = max_retries
        self.initial_delay = initial_delay
        self.backoff_factor = backoff_factor
        self.max_delay = max_delay
        self.retry_on_exceptions = retry_on_exceptions or (Exception,)


LLM_RETRY_CONFIG = RetryConfig(max_retries=6, initial_delay=60.0, backoff_factor=2.0, max_delay=600.0)
SEARCH_API_RETRY_CONFIG = RetryConfig(max_retries=5, initial_delay=2.0, backoff_factor=1.6, max_delay=25.0)


def with_retry(config: RetryConfig | None = None):
    config = config or RetryConfig()

    def decorator(func: Callable) -> Callable:
        @wraps(func)
        def wrapper(*args, **kwargs) -> Any:
            last_error: BaseException | None = None
            for attempt in range(config.max_retries + 1):
                try:
                    return func(*args, **kwargs)
                except config.retry_on_exceptions as exc:
                    last_error = exc
                    if attempt >= config.max_retries:
                        raise
                    time.sleep(min(config.initial_delay * (config.backoff_factor**attempt), config.max_delay))
            if last_error:
                raise last_error

        return wrapper

    return decorator


def with_graceful_retry(config: RetryConfig | None = None, default_return=None):
    config = config or SEARCH_API_RETRY_CONFIG

    def decorator(func: Callable) -> Callable:
        @wraps(func)
        def wrapper(*args, **kwargs) -> Any:
            for attempt in range(config.max_retries + 1):
                try:
                    return func(*args, **kwargs)
                except config.retry_on_exceptions:
                    if attempt >= config.max_retries:
                        return default_return
                    time.sleep(min(config.initial_delay * (config.backoff_factor**attempt), config.max_delay))
            return default_return

        return wrapper

    return decorator
