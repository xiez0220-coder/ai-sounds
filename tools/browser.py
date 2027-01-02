"""Headless test browser. Synthetic input only, temporary profile, silent output."""

import os
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import async_playwright


async def _launch_browser(playwright, args):
    preferred = os.environ.get("AI_SOUNDS_BROWSER_CHANNEL", "").strip()
    channels = [preferred] if preferred else ["chrome", "msedge", None]
    last_error = None
    for channel in channels:
        kwargs = {"headless": True, "args": args}
        if channel:
            kwargs["channel"] = channel
        try:
            return await playwright.chromium.launch(**kwargs)
        except PlaywrightError as exc:
            last_error = exc
    raise last_error


@asynccontextmanager
async def browser_page(size=(1400, 920)):
    async with async_playwright() as p:
        args = [
            "--disable-background-networking",
            "--no-proxy-server",
            "--disable-extensions",
            "--disable-sync",
            "--mute-audio",
            "--disable-background-timer-throttling",
            "--disable-renderer-backgrounding",
            "--disable-backgrounding-occluded-windows",
            "--autoplay-policy=no-user-gesture-required",
            "--use-fake-device-for-media-stream",
            "--disable-component-update",
            "--no-first-run",
        ]
        b = await _launch_browser(p, args)
        try:
            ctx = await b.new_context(
                locale="zh-CN",
                viewport={"width": size[0], "height": size[1]},
                service_workers="block",
                permissions=[],
            )

            async def restrict(route):
                target = urlsplit(route.request.url)
                if target.hostname == "127.0.0.1" and target.scheme in ("http", "ws"):
                    await route.continue_()
                else:
                    await route.abort()

            await ctx.route("**/*", restrict)
            page = await ctx.new_page()
            yield page
        finally:
            await b.close()
