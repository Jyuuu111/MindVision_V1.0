"""Dedicated queue consumers. Run with python -m app.harness_worker."""
import asyncio
import logging
import signal
from pathlib import Path
from tempfile import gettempdir

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.api.assistant_routes import worker as assistant_worker
from app.db.session import SessionLocal
from app.services.professional_runs import worker as professional_worker


def start_consumers(stopping=None):
    return [asyncio.create_task(consume(stopping)) for consume in
            (assistant_worker, assistant_worker, professional_worker, professional_worker)]


def record_health(pulse):
    # A stale pulse indicates a stalled event loop or an unreachable task store.
    try:
        with SessionLocal() as db:
            db.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        logging.getLogger(__name__).warning("Worker database unavailable (%s)", type(exc).__name__)
        return
    pulse.touch()


async def health_loop(pulse):
    while True:
        await asyncio.to_thread(record_health, pulse)
        await asyncio.sleep(8)


async def main():
    stopping = asyncio.Event()
    loop = asyncio.get_running_loop()
    # signal.signal works on both Windows and Linux when run as a main-thread process.
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: loop.call_soon_threadsafe(stopping.set))
    pulse = Path(gettempdir()) / "mindvision-worker.pulse"
    pulse.unlink(missing_ok=True)
    tasks = start_consumers(stopping)
    health = asyncio.create_task(health_loop(pulse))
    logging.getLogger(__name__).info("Harness worker ready: 2 chat and 2 professional consumers")
    wait_stop = asyncio.create_task(stopping.wait())
    try:
        done, _ = await asyncio.wait([*tasks, wait_stop, health], return_when=asyncio.FIRST_COMPLETED)
        if not stopping.is_set():
            next(iter(done)).result()
            raise RuntimeError("Harness queue consumer exited unexpectedly")
        # Finish in-flight steps when possible. Cancellation persists their uncertain status.
        await asyncio.wait(tasks, timeout=25)
    finally:
        for task in [*tasks, wait_stop, health]:
            task.cancel()
        await asyncio.gather(*tasks, wait_stop, health, return_exceptions=True)
        pulse.unlink(missing_ok=True)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
