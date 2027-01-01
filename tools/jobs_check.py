"""Real browser controls, authentication, jobs and fallback on a silent synthetic call.
python -m tools.jobs_check --bank bank-YYYYMMDD-HHMMSS
Results stay under the private checks directory. The offline simulation affects
only the temporary test browser. Inspect result.json and events.json before sign-off.
"""

import argparse
import asyncio
import secrets
from contextlib import asynccontextmanager
from datetime import datetime
from hashlib import sha256
from time import perf_counter

import aiohttp

from aisounds.client import headers
from aisounds.paths import CHECKS, save_bytes, save_json
from aisounds.sound import metrics, pcm_from_wav
from tools.duplex_lab import choose, studio, text_of
from tools.harness import Harness
from tools.mic_bank import PLAN, folder_for, load_bank


async def deny(app, client, expected):
    try:
        async with app.http.ws_connect(
            app.url + "/v1/dialogue", headers=headers(client), origin=app.url, protocols=["aisounds-v1"]
        ) as ws:
            await ws.close()
            raise RuntimeError("unexpected extra session")
    except aiohttp.WSServerHandshakeError as e:
        assert e.status == expected
        return e.status


async def probe_static(page):
    """Avoid cache, cookies and services outside the isolated loopback gateway."""
    return await page.evaluate("""async () => {
        try {
            const r = await fetch('/mark.svg', {cache:'no-store',credentials:'omit',
                redirect:'error',signal:AbortSignal.timeout(1800)})
            return r.status
        } catch (e) {
            return e.name === 'TimeoutError' ? 'timeout' : 'unreachable'
        }
    }""")


@asynccontextmanager
async def temporary_offline(page):
    """Only use the single, synthetic test page. Restore even on timeout/cancellation."""
    context = page.context
    if context.pages != [page] or not await page.evaluate("""() =>
        location.hostname === '127.0.0.1' && navigator.onLine &&
        !!window.lab?.microphoneCalls && !!window.lab?.mic && lab.tracks.length > 0
    """):
        raise RuntimeError("Expected an online, disposable synthetic call")
    try:
        await context.set_offline(True)
        await page.wait_for_function("() => !navigator.onLine", timeout=2500)
        yield
    finally:
        await context.set_offline(False)


def verify_cutover(quiet, answer, session, abandoned, old_request, replay_id):
    """Check the full interval, not just the first result after reconnect."""
    events = quiet + answer
    if not session or not abandoned or not old_request or not replay_id or replay_id == abandoned:
        raise AssertionError("Missing or overlapping test identities")
    if any(
        e.get("session_id", session) != session
        or ("sequence" in e and e.get("session_id") != session)
        or e.get("job_id") == abandoned
        or e.get("request_id") == old_request
        or e["type"] == "disconnected"
        for e in events
    ):
        raise AssertionError("Old session or old task crossed the reconnect")
    order = [e["sequence"] for e in events if "sequence" in e]
    assert order and order == sorted(set(order)), "Nonmonotonic control events"
    assert not any(
        e["type"]
        in {
            "activity",
            "partial",
            "final",
            "thinking",
            "delta",
            "synthesized",
            "generated",
            "render_start",
            "interrupted",
            "hold",
            "resume",
            "released",
            "done",
        }
        for e in quiet
    ), "Unexpected speech or turn before the new question"
    assert [e["error"] for e in quiet if e["type"] == "error"] == ["unknown_job", "unknown_job"]
    jobs = [e for e in quiet if e["type"] == "job"]
    assert jobs and all(
        e["job_id"] == replay_id
        and e["job"] == "project"
        and e["session_id"] == session
        and e["source_turn"] == 0
        and not e["history_only"]
        for e in jobs
    ), "The old job ID was not isolated"
    completed = [e for e in jobs if e["status"] == "completed"]
    assert (
        len(completed) == 3
        and completed[0]["result"]
        and all(
            e["revision"] == completed[0]["revision"]
            and e["result"] == completed[0]["result"]
            and e["percent"] == 100
            for e in completed
        )
    ), "Result replay changed revision or payload"
    assert len(jobs) > 3 and jobs[-3:] == completed and all(e["status"] == "running" for e in jobs[:-3])
    assert not any(e["type"] in ("job", "error", "interrupted") for e in answer)
    finals = [e for e in answer if e["type"] == "final"]
    assert len(finals) == 1 and not finals[0]["metrics"].get("typed"), "Expected one spoken question"
    turn = finals[0]["turn_id"]
    assert finals[0]["session_id"] == session and turn == 1
    assert all(
        e["turn_id"] == turn
        for e in answer
        if e["type"] in ("thinking", "delta", "synthesized", "generated", "done")
    )
    marks = [choose(answer, k) for k in ("final", "thinking", "synthesized", "render_start", "done")]
    assert all(marks), "Reply did not reach local playback"
    assert [answer.index(m) for m in marks] == sorted(answer.index(m) for m in marks)
    assert all(
        sum(e["type"] == phase for e in answer) == 1 for phase in ("thinking", "synthesized", "done")
    )
    assert marks[1]["request_id"] and marks[1]["request_id"] == marks[-1]["request_id"]
    spoken = text_of(answer, turn)
    assert (
        ("八" in spoken or "8" in spoken)
        and "SHA-256" not in spoken
        and completed[0]["result"] not in spoken
    )
    return {
        "rejected_old_operations": 2,
        "stable_terminal_replies": len(completed),
        "no_old_activity": True,
        "fresh_voice_turn": True,
    }


async def verify_offline(lab, app, folder, bank, prior_sessions, replay_id, checks):
    """Keep transport loss and the browser's offline flag as separate observations.
    Existing loopback WebSockets and WebRTC can survive browser-level emulation.
    """
    page = lab.page
    report = checks["browser_offline"] = {
        "scope": "temporary_playwright_context",
        "physical_network_changed": False,
    }
    report["http_before"] = await probe_static(page)
    assert report["http_before"] == 200
    begin = await lab.index()
    await page.click("#checkJob")
    task = await lab.wait("job", begin, status="running", job="models")
    active = await lab.typed(PLAN["intros"][2])
    await lab.wait("render_start", begin)
    assert active["session_id"] == task["session_id"] and active["session_id"] in prior_sessions
    pending = await lab.events(begin)
    assert not any(
        e["type"] == "done" or (e["type"] == "job" and e["status"] != "running") for e in pending
    )
    report["in_flight_job_and_playout"] = True
    cut = await lab.index()
    start = perf_counter()
    async with temporary_offline(page):
        report["offline_observed"] = True
        report["http_offline"] = await probe_static(page)
        assert report["http_offline"] in (200, "unreachable", "timeout")
        report["http_interrupted"] = report["http_offline"] == "unreachable"
        # This separate native HTTP session is not subject to browser emulation.
        assert (await app.health())["status"] == "ok"
        report["gateway_remained_up"] = True
        await page.evaluate("""() => {
            if (lab.ws.readyState===WebSocket.OPEN) lab.send({type:'ping'})
        }""")
        outcome = await lab.wait(["disconnected", "pong"], cut, seconds=0.65, required=False)
        report["loopback_pong"] = bool(outcome and outcome["type"] == "pong")
        # If the browser keeps the established socket, use the actual Hang Up
        # control while still offline. Do not count that as an automatic drop.
        clicked = await page.evaluate("""() => {
            const button=document.getElementById('hangup')
            if (button.hidden) return false
            button.click()
            return true
        }""")
        report["disconnect_method"] = "hangup_while_offline" if clicked else "automatic"
        await lab.wait("disconnected", cut, seconds=5)
        lab.mode = None
        await page.wait_for_function(
            """() => lab.tracks.every(t=>t.readyState==='ended') &&
            lab.contexts.every(c=>c.state==='closed') && lab.pc?.connectionState==='closed'""",
            timeout=3500,
        )
        assert not await page.evaluate("() => navigator.onLine")
        report["media_released_while_offline"] = True
        # Worklet notifications can arrive between observing a disconnect and
        # checking the closed devices. Review that interval too.
        cut_events = await lab.events(cut)
        boundary = cut + 1 + next(i for i, e in enumerate(cut_events) if e["type"] == "disconnected")
    report["offline_ms"] = round(1000 * (perf_counter() - start), 2)
    await page.wait_for_function("() => navigator.onLine", timeout=2500)
    report["http_restored"] = await probe_static(page)
    assert report["http_restored"] == 200
    await app.wait(active=0, waiting=0)
    await asyncio.sleep(0.6)
    assert not (await lab.state())["live"]
    ready = await lab.start()
    session = ready["session_id"]
    assert session not in prior_sessions
    report["new_session"] = True
    report["ready_s"] = lab.ready_s
    restored = await lab.state()
    assert restored["live"] == restored["enabled"] == 1
    assert restored["contexts"].count("running") == 1
    # Both retrieval and cancellation must reject the old model-check ID.
    for command in ("status", "cancel_job"):
        i = await lab.index()
        await lab.send(command, job_id=task["job_id"])
        assert (await lab.wait("error", i))["error"] == "unknown_job"
    # Reuse a *previously completed* ID across sessions, then replay it twice
    # inside this session. Exactly one new line may be displayed.
    count = await page.locator("#log .line").count()
    for command in ("submit", "submit", "status"):
        i = await lab.index()
        if command == "submit":
            await lab.send(command, job="project", job_id=replay_id)
        else:
            await lab.send(command, job_id=replay_id)
        await lab.wait("job", i, job_id=replay_id, status="completed")
    await lab.quiet(350)
    assert await page.locator("#log .line").count() == count + 1
    report["visible_result_rows"] = 1
    await lab.load("Q01", (folder / bank["Q01"]["file"]).read_bytes())
    marker = await lab.index()
    await lab.play("Q01", bank["Q01"])
    final = await lab.wait("final", marker)
    await lab.wait("render_start", marker)
    await lab.wait("done", marker, turn_id=final["turn_id"], seconds=35)
    await lab.quiet(420)
    events = await lab.events(boundary)
    n = marker - boundary
    report.update(
        verify_cutover(events[:n], events[n:], session, task["job_id"], active["request_id"], replay_id)
    )
    report["passed"] = True


async def exercise(lab, app, folder, bank, dest, checks):
    p = lab.page
    ready = await lab.start()
    sid = ready["session_id"]
    checks["warmup_s"] = lab.ready_s
    checks["other_session"] = await deny(app, "studio", 409)
    checks["cli_cannot_join"] = await deny(app, "codex", 403)
    i = await lab.index()
    await p.click("#mute")
    await lab.wait("muted", i, value=True)
    assert (await lab.state())["enabled"] == 0
    await lab.load("I01", (folder / bank["I01"]["file"]).read_bytes())
    await lab.play("I01", bank["I01"])
    await lab.quiet(850)
    assert not choose(await lab.events(i), "activity")
    await p.click("#mute")
    await lab.wait("muted", i, value=False)
    assert (await lab.state())["enabled"] == 1
    checks["mute_recovery"] = True
    i = await lab.index()
    await p.click("#listJob")
    x = await lab.wait("job", i, job="project", status="completed")
    assert "27" in x["result"] and "6" in x["result"] and x["percent"] == 100
    checks["project"] = x["result"]
    ident = x["job_id"]
    i = await lab.index()
    await lab.send("submit", job="project", job_id=ident)
    repeated = await lab.wait("job", i, status="completed")
    assert repeated["revision"] == x["revision"]
    assert (await p.locator("#log .line").count()) == 1
    checks["dedup"] = True
    i = await lab.index()
    await lab.send("submit", job="shell", job_id=secrets.token_hex(10))
    assert (await lab.wait("error", i))["error"] == "job_denied"
    checks["denied_unknown_job"] = True
    i = await lab.index()
    await lab.send("submit", job="models", job_id=secrets.token_hex(10), timeout=0.012)
    timed = await lab.wait("job", i, status="timeout")
    assert not timed["history_only"]
    checks["timeout"] = timed["percent"]
    i = await lab.index()
    await p.click("#checkJob")
    started = await lab.wait("job", i, status="running", job="models")
    await p.click("#cancelJob")
    cancelled = await lab.wait("job", i, status="cancelled")
    assert cancelled["job_id"] == started["job_id"]
    checks["cancel"] = True
    await p.click("#clear")
    await lab.wait("idle", i)
    i = await lab.index()
    await p.click("#checkJob")
    job = await lab.wait("job", i, status="running", job="models")
    turn = await lab.typed(PLAN["intros"][1])
    audible = await lab.wait("render_start", i)
    await asyncio.sleep(0.22)
    await lab.play("I01", bank["I01"])
    inter = await lab.wait("interrupted", i, turn_id=turn["turn_id"])
    released = await lab.wait("released", i, turn_id=turn["turn_id"])
    done = await lab.wait("job", i, job_id=job["job_id"], status="completed", seconds=60)
    events = await lab.events(i)
    assert job["at"] < audible["at"] < inter["at"] < done["at"]
    assert done["history_only"] and done["source_turn"] < done["turn_id"] and "SHA-256" in done["result"]
    assert len([e for e in events if e["type"] == "job" and e["status"] == "completed"]) == 1
    progress = [e["percent"] for e in events if e["type"] == "job"]
    assert progress == sorted(progress) and len(progress) > 3 and progress[-1] == 100
    assert not any(
        e["type"] in ("thinking", "synthesized", "delta") and e["at"] >= done["at"] for e in events
    )
    assert not any(e["type"] == "delta" and "SHA-256" in e["text"] for e in events)
    checks["interleaved"] = {
        "job_ms": round(done["at"] - job["at"], 2),
        "progress_events": len(progress),
        "audio_ms": round(audible["at"] - job["at"], 2),
        "interrupted_ms": round(inter["at"] - job["at"], 2),
        "release_ms": released["release_ms"],
        "history_only": done["history_only"],
        "result": done["result"],
    }
    await p.screenshot(path=dest / "tasks.png", full_page=True)
    await lab.quiet(200)
    await lab.interrupt()
    i = await lab.index()
    await p.click("#checkJob")
    orphan = await lab.wait("job", i, status="running")
    await p.evaluate("() => lab.ws.close(4000,'Simulated link loss')")
    await lab.wait("disconnected", i)
    lab.mode = None
    await asyncio.sleep(0.6)
    assert (await lab.state())["live"] == 0
    fresh = await lab.start()
    assert sid != fresh["session_id"]
    i = await lab.index()
    await lab.send("status", job_id=orphan["job_id"])
    assert (await lab.wait("error", i))["error"] == "unknown_job"
    await asyncio.sleep(0.25)
    assert not any(e["type"] == "job" and e["session_id"] == sid for e in await lab.events(i))
    checks["reconnect_isolated"] = True
    await verify_offline(lab, app, folder, bank, {sid, fresh["session_id"]}, ident, checks)
    i = await lab.index()
    await lab.typed("请用五十个字描述一幅田园风景。")
    await lab.wait("render_start", i)
    await p.click("#tabRead")
    await lab.wait("disconnected", i)
    lab.mode = None
    assert await p.locator("#reader").is_visible()
    assert (await lab.state())["live"] == 0
    await app.wait(active=0, waiting=0)
    await p.fill("#reading", "今天的天气很好。" * 20)
    await p.click("#speak")
    await app.wait(active=1)
    await p.click("#cancelRead")
    await app.wait(active=0, waiting=0)
    assert not await p.locator("#download").is_visible()
    await p.click("#example")
    await p.click("#speak")
    await p.wait_for_selector("#download:visible", timeout=15000)
    await p.wait_for_function("() => document.querySelector('#player').currentTime > 0.06")
    async with p.expect_download() as download:
        await p.click("#download")
    file = await download.value
    raw = (await file.path()).read_bytes()
    wave = metrics(pcm_from_wav(raw))
    assert wave["signal_ok"]
    save_bytes(dest / "reader.wav", raw)
    checks["reader_fallback"] = {"sha256": sha256(raw).hexdigest(), "metrics": wave, "playback": True}
    await p.screenshot(path=dest / "reader.png", full_page=True)
    await p.click("#wipe")
    assert not await p.locator("#download").is_visible()
    assert (await lab.state())["live"] == 0
    await app.wait(active=0, waiting=0)
    assert (await app.health())["instance_starts"] == 1
    checks["requests_local"] = lab.local()
    assert not lab.js_errors and lab.local()


async def run(name):
    folder = folder_for(name)
    bank = load_bank(name)
    tag = datetime.now().strftime("jobs-%Y%m%d-%H%M%S")
    print(tag, flush=True)
    dest = CHECKS / tag
    dest.mkdir()
    checks = {"physical": False, "muted": True, "bank": name}
    async with Harness(tag, phase=2) as app, studio(app) as lab:
        try:
            await exercise(lab, app, folder, bank, dest, checks)
            checks["passed"] = True
        except Exception:
            checks["passed"] = False
            await lab.page.screenshot(path=dest / "failure.png", full_page=True)
            raise
        finally:
            save_json(dest / "events.json", await lab.events(0))
            save_json(dest / "result.json", checks)
            print(checks, flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--bank", required=True)
    asyncio.run(run(ap.parse_args().bank))
