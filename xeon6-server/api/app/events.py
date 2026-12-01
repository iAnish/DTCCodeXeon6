"""In-process pub/sub that feeds the dashboard's Server-Sent Events stream."""
from __future__ import annotations

import asyncio
import json
import time


class EventBroker:
    def __init__(self, max_queue: int = 500):
        self._subs: set[asyncio.Queue] = set()
        self._max = max_queue
        self._loop: asyncio.AbstractEventLoop | None = None

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=self._max)
        self._subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subs.discard(q)

    def publish(self, event: str, data: dict) -> None:
        """Safe to call from worker threads as well as the event loop."""
        msg = f"event: {event}\ndata: {json.dumps({**data, 'ts': int(time.time() * 1000)}, default=str)}\n\n"
        if self._loop is None:
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self._loop:
            self._fanout(msg)
        else:
            self._loop.call_soon_threadsafe(self._fanout, msg)

    def _fanout(self, msg: str) -> None:
        for q in list(self._subs):
            if q.full():  # slow client: drop its oldest message rather than block
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            q.put_nowait(msg)

    @property
    def subscribers(self) -> int:
        return len(self._subs)


broker = EventBroker()
