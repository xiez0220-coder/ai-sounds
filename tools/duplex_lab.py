"""Silent lab over the product UI with synthetic audio and no STT/LLM/TTS mocks."""

from __future__ import annotations

import asyncio
import base64
from contextlib import asynccontextmanager
from time import perf_counter

from playwright.async_api import TimeoutError as BrowserTimeout

from aisounds.paths import REPO
from tools.browser import browser_page
from tools.mic_bank import PLAN
from tools.ui_check import open_studio


class Lab:
    def __init__(self, app, page):
        self.app = app
        self.page = page
        self.mode = None
        self.loaded = set()
        self.js_errors = []
        self.net = set()
        self.ready_s = None
        self.page.on("pageerror", lambda e: self.js_errors.append(str(e)[:120]))
        self.page.on("request", lambda r: self.net.add(r.url.split("#")[0].split("?")[0]))
        self.page.on("websocket", lambda ws: self.net.add(ws.url.split("?")[0]))

    async def init(self):
        await self.page.add_init_script(path=REPO / "tools/virtual_mic.js")
        await open_studio(self.app, self.page)

    async def snapshot(self, start):
        # Capture the event cutoff within the same browser task as the event list.
        data = await self.page.evaluate(
            """async index => {
             const echo_probe=await lab.echoStats()
             return {echo_probe, events:lab.events.slice(index), observed_until_ms:performance.now()}
            }""",
            start,
        )
        return data.pop("events"), data

    async def index(self):
        return await self.page.evaluate("() => lab.events.length")

    async def events(self, index):
        return await self.page.evaluate("n => lab.events.slice(n)", index)

    async def wait(self, typ, index=0, seconds=12, required=True, after=-1, **filters):
        if isinstance(typ, str):
            typ = [typ]
        try:
            h = await self.page.wait_for_function(
                """([n,types,filters,after]) =>
              lab.events.slice(n).find(e => (e.type==='error'||e.type==='disconnected'||
               types.includes(e.type) && Object.keys(filters).every(k=>e[k]===filters[k])) &&
               e.at>after)""",
                arg=[index, typ, filters, after],
                polling=20,
                timeout=seconds * 1000,
            )
        except BrowserTimeout:
            if not required:
                return None
            latest = await self.events(index)
            raise TimeoutError(f"waiting for {typ}: {[e['type'] for e in latest[-9:]]}")
        event = await h.json_value()
        await h.dispose()
        if event["type"] not in typ:
            raise RuntimeError(event.get("error", event["type"]))
        return event

    async def state(self):
        return await self.page.evaluate("() => lab.state()")

    async def send(self, kind, **args):
        await self.page.evaluate("p=>lab.send(p)", dict(type=kind, **args))

    async def start(self, mode="headset"):
        if self.mode:
            await self.stop()
        self.loaded.clear()
        await self.page.click("#tabTalk")
        await self.page.select_option("#mode", mode)
        index = await self.index()
        t = perf_counter()
        await self.page.click("#connect")
        ready = await self.wait("ready", index, seconds=125)
        self.ready_s = round(perf_counter() - t, 3)
        self.mode = mode
        status = await self.state()
        if status["pc"] != "connected" or status["live"] != 1 or status["taps"] != 2:
            raise RuntimeError(status)
        await self.set_echo(0)
        return ready

    async def set_echo(self, i):
        params = PLAN["echo"]
        taps = params[self.mode]
        data = dict(
            **taps,
            delay=params["delay_ms"][i % len(params["delay_ms"])],
            later=params["reflection_delay_ms"],
        )
        await self.page.evaluate("d => lab.setEcho(d)", {**data, "observe": self.app.probe})
        return data

    async def stop(self):
        if self.mode:
            index = await self.index()
            await self.page.click("#hangup")
            await self.wait("disconnected", index, seconds=3)
            self.mode = None
            await asyncio.sleep(0.43)
            assert (await self.state())["live"] == 0

    async def load(self, key, wav):
        if key not in self.loaded:
            await self.page.evaluate("d=>lab.load(d)", [key, base64.b64encode(wav).decode("ascii")])
            self.loaded.add(key)

    async def play(self, key, row, level=0.82, delay=85):
        return await self.page.evaluate(
            "data=>lab.play(data)",
            {
                "key": key,
                "lead": row["leading_ms"],
                "tail": row["trailing_ms"],
                "level": level,
                "delay": delay,
            },
        )

    async def overlap(self, key, row, level=0.82):
        # Don't inject into a known pause between clauses. Preserve the whole
        # original recording, log its actual onset and verify overlap afterwards.
        await self.page.wait_for_function(
            "()=>!lab.gated && lab.lastSpeech!=null && performance.now()-lab.lastSpeech>35",
            polling=8,
            timeout=7000,
        )
        return await self.play(key, row, level, delay=12)

    async def typed(self, text):
        i = await self.index()
        await self.page.fill("#prompt", text)
        await self.page.click("#send")
        return await self.wait("thinking", i)

    async def interrupt(self):
        i = await self.index()
        await self.page.click("#interrupt")
        await self.wait("idle", i, seconds=4)
        await self.app.wait(active=0, waiting=0)

    async def stats(self):
        i = await self.index()
        await self.send("stats")
        return await self.wait("stats", i)

    async def quiet(self, n=350):
        await self.page.wait_for_function("() => !lab.sources.size", timeout=15000)
        await asyncio.sleep(n / 1000)

    def local(self):
        return all(
            url.startswith((self.app.url + "/", self.app.url.replace("http:", "ws:") + "/"))
            for url in self.net
        )


@asynccontextmanager
async def studio(app):
    async with browser_page() as page:
        lab = Lab(app, page)
        await lab.init()
        try:
            yield lab
        finally:
            if not lab.page.is_closed() and lab.mode and await lab.page.locator("#hangup").is_visible():
                await lab.stop()


def choose(events, typ, **filters):
    return next(
        (e for e in events if e["type"] == typ and all(e.get(k) == v for k, v in filters.items())), None
    )


def text_of(events, turn):
    return "".join(e["text"] for e in events if e["type"] == "delta" and e["turn_id"] == turn)


def milliseconds(value):
    return round(value, 2) if value is not None else None
