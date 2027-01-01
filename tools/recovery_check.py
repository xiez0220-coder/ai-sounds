"""Run python -m tools.recovery_check on the speech environment.

A muted Chrome browser, virtual microphone and private instance exercise the
hangup, invalid prompt and queued-message paths. Inspect recovery-*/result.json
in the private checks directory. Only the browser race cases inject UI events.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from time import perf_counter

from aisounds.paths import CHECKS, save_json
from tools.duplex_check import provenance
from tools.duplex_lab import studio
from tools.harness import Harness, wait_for
from tools.mic_bank import PLAN


async def pending_permission(lab):
    page = lab.page
    await page.evaluate("""() => {
        const virtual = navigator.mediaDevices.getUserMedia
        navigator.mediaDevices.getUserMedia = async options => {
          const stream = await virtual(options)
          navigator.mediaDevices.getUserMedia = virtual
          await new Promise(resolve => {lab.grant = resolve})
          return stream
        }
    }""")
    await page.click("#connect")
    await page.wait_for_function("() => !!lab.grant")
    await page.click("#hangup")
    await page.evaluate("() => lab.grant()")
    await page.wait_for_function("() => lab.tracks.every(t=>t.readyState==='ended')")
    after = await lab.state()
    assert after["live"] == 0 and after["ctx"] == "closed"
    assert await page.evaluate("() => lab.sockets.length") == 0


async def early_hangup(lab):
    app = lab.app
    await lab.page.click("#connect")

    async def starting():
        return bool(app.children("llama-server.exe") or app.children())

    await wait_for(starting, timeout=20, spacing=0.02)
    assert not any(e["type"] == "ready" for e in await lab.events(0))
    await lab.page.click("#hangup")
    t = perf_counter()

    async def gone():
        return not (app.children("llama-server.exe") or app.children())

    await wait_for(gone, timeout=25)
    await asyncio.sleep(app.idle + 1)
    assert await gone() and not (await lab.state())["live"]
    return round(perf_counter() - t, 3)


async def rejected_prompt(lab):
    i = await lab.index()
    turn = (await lab.typed(PLAN["intros"][0]))["turn_id"]
    await lab.wait("render_start", i)
    await lab.page.fill("#prompt", "https://example.invalid/")
    await lab.page.click("#send")
    error = await lab.wait("error", i, error="bad_prompt", seconds=3)
    assert error["error"] == "bad_prompt" and error["turn_id"] == turn
    assert await lab.page.locator("#headline").text_content() == "清禾在说话"
    j = await lab.index()
    await asyncio.sleep(0.45)
    assert not await lab.page.evaluate("() => lab.gated")
    assert not any(
        e["type"] == "interrupted" or e["type"] == "gate" and e["closed"] for e in await lab.events(i)
    )
    assert (await lab.wait("done", j, seconds=55))["turn_id"] == turn


async def queued_messages(lab):
    # Simulate frames that have reached the receive queue but have not run
    # their JS handler. Both stop acknowledgements arrive from the real server.
    i = await lab.index()
    turn = (await lab.typed(PLAN["intros"][1]))["turn_id"]
    await lab.wait("render_start", i)
    j = await lab.index()
    await lab.page.evaluate(
        """turn_id => {
        document.getElementById('interrupt').click()
        document.getElementById('clear').click()
        for (const type of ['final','thinking','delta','synthesized','resume']) {
            lab.ws.dispatchEvent(new MessageEvent('message', {
              data:JSON.stringify({type, turn_id, text:'不应回流'})
            }))
        }
    }""",
        turn,
    )
    await lab.page.wait_for_function(
        "n => lab.events.slice(n).filter(e => e.type === 'idle').length === 2", arg=j, timeout=5000
    )
    await lab.wait("released", j, seconds=5, turn_id=turn)
    await lab.quiet(350)
    events = await lab.events(j)
    assert any(e["type"] == "gate" and e["command"] == "mute" for e in events)
    assert not any(e["type"] == "gate" and not e["closed"] for e in events)
    assert await lab.page.locator("#log .line").count() == 0
    assert await lab.page.evaluate("() => lab.gated")


async def failed_answer(lab):
    # Only the browser receives this simulated terminal failure. Selection
    # tests verify that a stale error cannot close a newer turn.
    await lab.page.evaluate("""() => {
        const emit = (type, turn_id, fields={}) => lab.ws.dispatchEvent(
            new MessageEvent('message', {data:JSON.stringify({type, turn_id, ...fields})}))
        emit('thinking', 700)
        emit('delta', 700, {text:'一段未说完的回答'})
        emit('error', 699, {error:'answer_unavailable'})
    }""")
    assert await lab.page.locator("#headline").text_content() == "正在想"
    await lab.page.evaluate("""() => {
        lab.ws.dispatchEvent(new MessageEvent('message', {data:JSON.stringify({
          type:'error',turn_id:700,error:'answer_unavailable'
        })}))
    }""")
    assert await lab.page.locator("#headline").text_content() == "我在听"
    assert await lab.page.locator("#log .line.interrupted small").text_content() == "清禾 · 回答未完成"
    await lab.page.click("#reviewDevices")
    assert await lab.page.is_enabled("#testStart")
    await lab.page.click("#closeReview")


async def run():
    if not __debug__:
        raise RuntimeError("assertions required")
    tag = datetime.now().strftime("recovery-%Y%m%d-%H%M%S")
    folder = CHECKS / tag
    folder.mkdir()
    print(tag, flush=True)
    info = {
        "tag": tag,
        "provenance": provenance(),
        "physical": False,
        "muted": True,
        "simulated_ui_events": ["queued_messages", "failed_answer"],
    }
    async with Harness(tag, phase=2, idle=4) as app, studio(app) as lab:
        try:
            await pending_permission(lab)
            info["permission_late"] = True
            info["early_hangup_check_s"] = await early_hangup(lab)
            await lab.start()
            for test in (rejected_prompt, queued_messages, failed_answer):
                print(test.__name__, flush=True)
                await test(lab)
                info[test.__name__] = True
                save_json(folder / "progress.json", info)
            i = await lab.index()
            turn = (await lab.typed("三加五等于几？"))["turn_id"]
            await lab.wait("render_start", i)
            await lab.wait("done", i, seconds=30, turn_id=turn)
            await lab.stop()
            status = await lab.state()
            assert all(s == "closed" for s in status["contexts"]) and status["live"] == 0
            assert lab.local() and not lab.js_errors
            info.update(next_answer=True, closed_contexts=len(status["contexts"]), local=True)
        finally:
            save_json(folder / "events.json", await lab.events(0))
            save_json(folder / "progress.json", info)
    info["passed"] = True
    save_json(folder / "result.json", info)
    print("recovery ok", flush=True)


if __name__ == "__main__":
    asyncio.run(run())
