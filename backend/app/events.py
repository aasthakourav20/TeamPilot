"""Live events for the UI: one LISTEN connection, fanned out to every open SSE stream.

Channels: hr_events (leave requests created/decided/cancelled) and doc_events (document
status and progress). Attendance ticks are not forwarded: the UI has no use for them and
they would arrive every few seconds.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging

import psycopg

from .config import settings

log = logging.getLogger("teampilot.events")
CHANNELS = ("hr_events", "doc_events")


class Broadcaster:
    """Fans one Postgres LISTEN connection out to many SSE clients.

    Each client has its own in-memory queue; _listen() copies every notification
    into all of them.
    """
    def __init__(self) -> None:
        """No subscribers and no listener yet; start() launches the listener task."""
        self._subs: set[asyncio.Queue] = set()
        self._task: asyncio.Task | None = None

    def subscribe(self) -> asyncio.Queue:
        """A new queue for one SSE client. It holds 200 events; when full, that client
        misses new events instead of slowing everyone down.
        """
        q: asyncio.Queue = asyncio.Queue(maxsize=200)
        self._subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        """Stop sending events to this queue (its client disconnected)."""
        self._subs.discard(q)

    def publish(self, event: dict) -> None:
        """Put an event on every subscriber's queue without waiting."""
        for q in list(self._subs):
            with contextlib.suppress(asyncio.QueueFull):   # a stuck client just misses events
                q.put_nowait(event)

    async def _listen(self) -> None:
        """Background task: LISTEN on CHANNELS and publish each notification.

        Reconnects after 1 s, doubling up to 30 s, if the connection drops.
        """
        delay = 1
        while True:
            try:
                async with await psycopg.AsyncConnection.connect(settings.database_url,
                                                                 autocommit=True) as conn:
                    for ch in CHANNELS:
                        await conn.execute(f"LISTEN {ch}")
                    delay = 1
                    async for n in conn.notifies():
                        try:
                            ev = json.loads(n.payload)
                        except ValueError:
                            continue
                        if n.channel == "hr_events" and ev.get("event") == "attendance":
                            continue
                        self.publish({"channel": n.channel, **ev})
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("event listener lost its connection (%s); retrying in %ss", e, delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30)

    def start(self) -> None:
        """Start the listener task, or restart it if it ended. Called at API startup."""
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._listen())

    async def stop(self) -> None:
        """Cancel the listener task and wait for it to end. Called at API shutdown."""
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None


broadcaster = Broadcaster()


def relevant(event: dict, manager_id: int | None) -> bool:
    """Documents are shared; leave events only matter to the approver."""
    if event["channel"] == "doc_events" or manager_id is None:
        return True
    return event.get("approver_id") == manager_id
