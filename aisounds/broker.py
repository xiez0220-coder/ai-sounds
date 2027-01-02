"""One local model, FIFO ownership, immediate scoped cancellation, no audio replay cache."""

from __future__ import annotations

import asyncio
import secrets
from contextlib import asynccontextmanager
from dataclasses import dataclass
from time import monotonic, perf_counter

from . import upstream
from .engines import Engine
from .paths import VOICE
from .security import Problem, check_id


@dataclass
class Ticket:
    owner: str
    ident: str
    worker: asyncio.Task
    enqueued: float
    started: float | None = None
    cancelled: bool = False

    def interrupt(self):
        if not self.cancelled:
            self.cancelled = True
            self.worker.cancel()


class Broker:
    def __init__(self, http, engine=None):
        self.http = http
        self.engine = engine or Engine()
        self.gate = asyncio.Lock()
        self.tickets = {}
        self.used = {}
        self.active = None
        self.max_occupied = 0
        self.total = 0
        self.interrupted = 0
        self.closed = False

    def cancel(self, owner, ident):
        ticket = self.tickets.get(check_id(ident))
        if not ticket or ticket.owner != owner:
            raise Problem(404, "unknown_request")
        ticket.interrupt()

    def check(self, owner, ident):
        check_id(ident)
        if self.closed:
            raise Problem(503, "closing")
        if ident in self.tickets or ident in self.used:
            raise Problem(409, "duplicate_request")
        if len(self.tickets) >= 4 or sum(t.owner == owner for t in self.tickets.values()) >= 2:
            raise Problem(429, "queue_full")

    @asynccontextmanager
    async def lease(self, owner, ident=None):
        if ident is None:
            ident = secrets.token_hex(16)
        while self.used and (next(iter(self.used.values())) < monotonic() - 900 or len(self.used) > 4096):
            self.used.pop(next(iter(self.used)))
        self.check(owner, ident)
        ticket = Ticket(owner, ident, asyncio.current_task(), perf_counter())
        self.tickets[ident] = ticket
        self.total += 1
        self.max_occupied = max(len(self.tickets), self.max_occupied)
        try:
            async with asyncio.timeout(300):
                async with self.gate:
                    self.active = ticket
                    self.engine.busy += 1
                    try:
                        await self.engine.start(self.http)
                        ticket.started = perf_counter()
                        yield ticket
                    finally:
                        self.engine.last_use = monotonic()
                        self.engine.busy -= 1
                        self.active = None
        except asyncio.CancelledError:
            self.interrupted += 1
            raise
        finally:
            self.tickets.pop(ident, None)
            self.used[ident] = monotonic()

    async def speech(self, text, voice=VOICE, instruction=None, cfg=upstream.CFG):
        # A preceding disconnected client may take a few frames to relinquish the native slot.
        until = perf_counter() + 3
        while True:
            try:
                return await upstream.request(
                    self.http,
                    self.engine,
                    text,
                    cfg=cfg,
                    voice=voice,
                    instruction=instruction,
                )
            except upstream.Busy:
                if perf_counter() >= until:
                    raise Problem(503, "engine_busy")
                await asyncio.sleep(0.035)

    async def close(self):
        self.closed = True
        tasks = []
        for ticket in list(self.tickets.values()):
            ticket.interrupt()
            tasks.append(ticket.worker)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await self.engine.stop()
