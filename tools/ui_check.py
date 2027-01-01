"""Smoke-test the actual app, its access-code exchange and viewport layouts.
Run python -m tools.ui_check. No microphone, playback or inference is requested.
"""

import asyncio
from datetime import datetime

from aisounds.client import headers
from aisounds.paths import CHECKS, save_json
from tools.browser import browser_page
from tools.harness import Harness


async def invitation(app):
    async with app.http.post(app.url + "/v1/invite", headers=headers("studio")) as r:
        assert r.status == 200
        return (await r.json())["code"]


async def open_studio(app, page):
    code = await invitation(app)
    await page.goto(app.url + "/#" + code, wait_until="domcontentloaded")
    await page.wait_for_selector("#workspace:visible", timeout=12000)
    assert "#" not in page.url
    assert await page.locator("#health").get_attribute("data-online") == "true"
    return code


async def run():
    tag = datetime.now().strftime("ui-%Y%m%d-%H%M%S")
    folder = CHECKS / tag
    folder.mkdir()
    print(tag, flush=True)
    errors = []
    checks = []
    async with Harness(tag, phase=2) as app, browser_page() as page:
        page.on("pageerror", lambda e: errors.append(str(e)[:140]))
        code = await open_studio(app, page)
        async with app.http.post(
            app.url + "/v1/exchange", headers={"Origin": app.url}, json={"code": code}
        ) as r:
            assert r.status == 401
        await page.click("#help")
        assert await page.locator("#about").is_visible()
        await page.click("#dismiss")
        for width, height in [(1366, 820), (1024, 768), (390, 844), (320, 700)]:
            await page.set_viewport_size({"width": width, "height": height})
            for view in ["Talk", "Read"]:
                await page.click("#tab" + view)
                if view == "Read":
                    await page.click("#example")
                    assert await page.locator("#speak").is_enabled()
                await page.evaluate("() => document.fonts.ready")
                await page.wait_for_timeout(100)
                row = await page.evaluate("""() => ({
                width:innerWidth,height:innerHeight,pageWidth:document.body.scrollWidth,
                pageHeight:document.body.scrollHeight,
                clipped:[...document.querySelectorAll('button, .jobs, .sheet, .stage')].filter(
                    b=>b.clientWidth>0 && b.scrollWidth>b.clientWidth+2).map(b=>b.id||b.className)
                })""")
                row["view"] = view
                checks.append(row)
                await page.screenshot(path=folder / f"{width}-{view}.png", full_page=True)
        await page.click("#tabTalk")
        await page.evaluate("""() => navigator.mediaDevices.getUserMedia = async () => {
               throw new DOMException('User said no','NotAllowedError')
            }""")
        await page.click("#connect")
        await page.wait_for_selector("#alert:visible")
        assert await page.locator("#connect").is_visible()
        await page.click("#tabRead")
        assert await page.locator("#reader").is_visible()
        await page.reload()
        await page.wait_for_selector("#workspace:visible")
        assert not app.children()
    async with Harness(tag + "-p1", phase=1) as app, browser_page() as page:
        await open_studio(app, page)
        assert await page.locator("#tabTalk").is_disabled()
        assert await page.locator("#reader").is_visible()
        assert not app.children()
    passed = not errors and all(r["width"] == r["pageWidth"] and not r["clipped"] for r in checks)
    result = {
        "passed": passed,
        "checks": checks,
        "errors": errors,
        "invite_replay_rejected": True,
        "mic_refusal_recovered": True,
        "phase1_only": True,
    }
    save_json(folder / "result.json", result)
    print(result, flush=True)
    assert passed


if __name__ == "__main__":
    asyncio.run(run())
