from __future__ import annotations

import asyncio
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from .state import utc_now


@dataclass(frozen=True)
class RunEvent:
    event_id: str
    run_id: str
    seq: int
    event: str
    node: str | None
    payload: dict[str, Any]
    timestamp: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "run_id": self.run_id,
            "seq": self.seq,
            "event": self.event,
            "node": self.node,
            "payload": self.payload,
            "timestamp": self.timestamp,
        }


class EventStore:
    """Process-local event log with monotonic per-run sequence and replay.

    Production deployments can replace this store with Redis Streams without
    changing the SSE contract. Keeping the contract here makes reconnect/replay
    testable even when the optional infrastructure is offline.
    """

    def __init__(self) -> None:
        self._events: dict[str, list[RunEvent]] = defaultdict(list)
        self._queues: dict[str, list[asyncio.Queue[RunEvent]]] = defaultdict(list)
        self._lock = asyncio.Lock()

    async def append(self, run_id: str, event: str, payload: dict[str, Any] | None = None, node: str | None = None) -> RunEvent:
        async with self._lock:
            seq = len(self._events[run_id]) + 1
            item = RunEvent(f"evt_{run_id}_{seq}", run_id, seq, event, node, payload or {}, utc_now())
            self._events[run_id].append(item)
            for queue in list(self._queues[run_id]):
                queue.put_nowait(item)
            return item

    def replay(self, run_id: str, after: int = 0) -> list[RunEvent]:
        return [item for item in self._events.get(run_id, []) if item.seq > after]

    async def subscribe(self, run_id: str) -> tuple[asyncio.Queue[RunEvent], list[RunEvent]]:
        queue: asyncio.Queue[RunEvent] = asyncio.Queue()
        async with self._lock:
            self._queues[run_id].append(queue)
            return queue, list(self._events.get(run_id, []))

    async def unsubscribe(self, run_id: str, queue: asyncio.Queue[RunEvent]) -> None:
        async with self._lock:
            if queue in self._queues.get(run_id, []):
                self._queues[run_id].remove(queue)

