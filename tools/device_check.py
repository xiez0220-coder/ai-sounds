"""Exercise the actual guided checks without a hardware microphone or speakers.
python -m tools.device_check --bank bank-YYYYMMDD-HHMMSS
Check checks/devices-*/result.json. Never count scripted button clicks as human review.
"""

import argparse
import asyncio
import json
import re
from datetime import datetime

from aisounds.paths import CHECKS, save_json
from tools.duplex_lab import studio
from tools.harness import Harness
from tools.mic_bank import folder_for, key, load_bank


async def play_case(lab, kind, i, folder, bank):
    page = lab.page
    k = key(kind, i) if kind != "echo" else f"E{i + 1:02}"
    await page.select_option("#testKind", kind)
    await page.select_option("#testIndex", str(i))
    await lab.set_echo(i)
    if kind != "echo":
        await lab.load(k, (folder / bank[k]["file"]).read_bytes())
    begin = await lab.index()
    await page.click("#testStart")
    await page.wait_for_selector("#testPass:disabled", timeout=2000)
    if kind in ("latency", "pause"):
        await page.get_by_text("现在请读上面的句子。", exact=True).wait_for()
    else:
        await lab.wait("render_start", begin, seconds=10)
        await asyncio.sleep(0.18)
    inject = None
    if kind in ("interrupt", "feedback"):
        inject = await lab.overlap(k, bank[k])
    elif kind != "echo":
        inject = await lab.play(k, bank[k])
    await page.wait_for_function(
        """() => !document.querySelector('#testPass').disabled ||
        /未取得|超时/.test(document.querySelector('#testNote').textContent)""",
        timeout=70500,
    )
    passed = await page.is_enabled("#testPass")
    note = await page.text_content("#testNote")
    evidence = await lab.events(begin)
    print(lab.mode, k, passed, note, flush=True)
    await page.click("#testPass" if passed else "#testFail")
    await lab.quiet(600)
    return {
        "mode": lab.mode,
        "id": k,
        "enabled": passed,
        "note": note,
        "injection": inject,
        "events": evidence,
    }


async def export(page, dest, mode):
    async with page.expect_download(timeout=4000) as d:
        await page.click("#testExport")
    download = await d.value
    output = dest / (mode + "-synthetic-export.json")
    await download.save_as(output)
    text = output.read_text(encoding="utf8")
    report = json.loads(text)
    assert report["schema"] == 2
    calls = report["sessions"]
    assert [s["call_number"] for s in calls] == list(range(1, len(calls) + 1))
    assert all(
        1 <= e["call_number"] <= len(calls) and calls[e["call_number"] - 1]["mode"] == e["mode"]
        for e in report["records"]
    )
    assert all(
        0 <= s["speech_with_fresh_input"] <= s["speech_frames"] and not s["input_error"] for s in calls
    )
    assert report["independent_verification"] is False
    assert not any(
        term in text
        for term in (
            "三加五",
            "清禾",
            "session_id",
            "Bearer",
            "token",
            "turn_id",
            "v=0",
            "deviceId",
            "transcript",
            "assistant",
            "request_id",
            "pcm",
            "file:",
        )
    )
    return report


GROUPS = {
    "latency": ("Q", 30),
    "interrupt": ("I", 20),
    "feedback": ("B", 20),
    "pause": ("P", 10),
    "echo": ("E", 10),
}


def check_progress(kind, caption, options, selected, tested):
    """Compare visible counts, all option marks and the first untested selection."""
    prefix, count = GROUPS[kind]
    keys = [f"{prefix}{n + 1:02}" for n in range(count)]
    first = next(k for k in keys if k not in tested)
    match = re.search(r"本次已记录\s*(\d+)\s*/\s*(\d+)", caption)
    if (
        not match
        or tuple(map(int, match.groups())) != (len(tested), count)
        or first not in caption
        or selected != str(keys.index(first))
        or options != [k + (" · 已测" if k in tested else "") for k in keys]
    ):
        raise AssertionError("unexpected current-call review progress")
    return {"recorded": len(tested), "total": count, "selected": first, "tested": tested}


async def progress(page, submitted=False):
    groups = {}
    for kind in GROUPS:
        if await page.input_value("#testKind") != kind:
            await page.select_option("#testKind", kind)
        groups[kind] = check_progress(
            kind,
            await page.inner_text("#testProgress"),
            await page.locator("#testIndex option").all_text_contents(),
            await page.input_value("#testIndex"),
            ["Q02"] if submitted and kind == "latency" else [],
        )
    return groups


def check_retained(prior, current, added=None):
    """All submitted attempts are immutable, including failures and repeat attempts."""
    calls, records = prior["sessions"], prior["records"]
    new_calls, new_records = current["sessions"], current["records"]
    if not calls or not records or not new_calls or not new_records:
        raise AssertionError("empty review history")
    if added is None:
        # An active session may receive one last stat update between export and hangup.
        if (
            records != new_records
            or prior["summary"] != current["summary"]
            or new_calls[:-1] != calls[:-1]
            or len(new_calls) != len(calls)
            or any(new_calls[-1][k] != calls[-1][k] for k in ("mode", "call_number"))
        ):
            raise AssertionError("review changed on disconnection")
    elif (
        added["mode"] != calls[-1]["mode"]
        or added["id"] != "Q02"
        or new_records[:-1] != records
        or len(new_records) != len(records) + 1
        or new_calls[:-1] != calls
        or len(new_calls) != len(calls) + 1
        or new_calls[-1]["mode"] != calls[-1]["mode"]
        or new_calls[-1]["call_number"] != len(new_calls)
        or new_records[-1]["call_number"] != len(new_calls)
        or new_records[-1]["mode"] != calls[-1]["mode"]
        or new_records[-1]["kind"] != "latency"
        or new_records[-1]["key"] != "Q02"
        or new_records[-1]["passed"] is not added["enabled"]
    ):
        raise AssertionError("review history lost or assigned to the wrong call")


async def export_ended(lab, dest, label, active):
    p = lab.page
    await p.wait_for_function(
        """() => lab.tracks.every(t=>t.readyState==='ended') &&
            lab.contexts.every(c=>c.state==='closed') && lab.pc?.connectionState==='closed'""",
        timeout=3500,
    )
    assert not await p.is_visible("#review[open]") and not await p.is_visible("#reviewDevices")
    assert await p.locator("#testExport").count() == 1
    await p.wait_for_selector("#savedReview #testExport:enabled", timeout=3000)
    before = await lab.state()
    saved = await export(p, dest, label)
    after = await lab.state()
    check_retained(active, saved)
    assert before["live"] == after["live"] == 0
    assert before["syntheticCalls"] == after["syntheticCalls"] == len(saved["sessions"])
    return saved, {
        "mode": saved["sessions"][-1]["mode"],
        "records": len(saved["records"]),
        "sessions": len(saved["sessions"]),
        "records_unchanged": True,
        "synthetic_calls_before": before["syntheticCalls"],
        "synthetic_calls_after": after["syntheticCalls"],
        "live_before": before["live"],
        "live_after": after["live"],
    }


async def reconnect_and_drop(lab, dest, folder, bank, prior):
    """Repeat speaker mode on this page and break only the test WebSocket with the dialog open."""
    if (dest / "STOP").exists():
        raise InterruptedError
    p = lab.page
    origin = await p.evaluate("() => performance.timeOrigin")
    await lab.start("speaker")
    assert (await lab.state())["syntheticCalls"] == 3
    await p.click("#reviewDevices")
    await p.wait_for_selector("#review[open] #testExport:enabled", timeout=3000)
    before = await progress(p)
    item = await play_case(lab, "latency", 1, folder, bank)
    save_json(dest / "speaker-reconnected-Q02.json", item)
    after = await progress(p, submitted=True)
    active = await export(p, dest, "speaker-reconnected")
    check_retained(prior, active, added=item)
    assert await p.evaluate("() => performance.timeOrigin") == origin
    reconnect = {
        "mode": lab.mode,
        "call_number": active["sessions"][-1]["call_number"],
        "same_page": True,
        "prior_records_retained": True,
        "new_key": item["id"],
        "new_case_enabled": item["enabled"],
        "before": before,
        "after": after,
    }
    assert await p.is_visible("#review[open]")
    cut = await lab.index()
    await p.evaluate("() => lab.ws.close(4000,'Simulated link loss')")
    await lab.wait("disconnected", cut, seconds=5)
    lab.mode = None
    _, disconnected = await export_ended(lab, dest, "speaker-disconnected", active)
    disconnected["method"] = "dialogue_websocket_close"
    return reconnect, disconnected


async def run(args):
    tag = datetime.now().strftime("devices-%Y%m%d-%H%M%S")
    print(tag, flush=True)
    dest = CHECKS / tag
    dest.mkdir()
    bank = load_bank(args.bank)
    folder = folder_for(args.bank)
    rows = []
    cases = [("latency", 0), ("interrupt", 0), ("feedback", 3), ("pause", 0), ("echo", 6)]
    checks = []
    manual = []
    ended = None
    async with Harness(tag, phase=2) as h, studio(h) as lab:
        p = lab.page
        assert not await p.is_visible("#reviewDevices")
        try:
            for num, mode in enumerate(["headset", "speaker"]):
                await lab.start(mode)
                await p.click("#reviewDevices")
                await p.wait_for_selector("#review[open]")
                assert not (await p.is_visible("#testPass"))
                for width, height in [(1366, 820), (390, 844), (320, 700)]:
                    await p.set_viewport_size({"width": width, "height": height})
                    await p.evaluate("()=>document.fonts.ready")
                    await p.wait_for_timeout(100)
                    clipped = await p.evaluate("""()=>[...document.querySelectorAll(
                        '#review, #review button, #review select, #review .testCard, .panelHead'
                    )].filter(e=>e.clientWidth>0 && e.scrollWidth>e.clientWidth+2).map(e=>e.id||e.className)""")
                    checks.append({"width": width, "mode": mode, "clipped": clipped})
                    if not num:
                        await p.screenshot(path=dest / f"dialog-{width}.png")
                await p.set_viewport_size({"width": 1366, "height": 820})
                await p.click("#testStart")
                await p.click("#testReset")
                assert not await p.is_visible("#testPass")
                for kind, i in cases:
                    if (dest / "STOP").exists():
                        raise InterruptedError
                    item = await play_case(lab, kind, i, folder, bank)
                    save_json(dest / f"{mode}-{item['id']}.json", item)
                    item.pop("events")
                    rows.append(item)
                    save_json(dest / "progress.json", {"rows": rows, "checks": checks})
                report = await export(p, dest, mode)
                assert len(report["records"]) == 5 * (num + 1)
                assert [(r["mode"], r["key"], r["passed"]) for r in report["records"]] == [
                    (r["mode"], r["id"], r["enabled"]) for r in rows
                ]
                if ended is not None:
                    assert report["records"][:-5] == ended["records"]
                    assert report["sessions"][:-1] == ended["sessions"]
                assert not report["summary"][mode]["latest"]["scenes_met"]
                assert not report["summary"][mode]["latest"]["questions_met"]
                assert not any(s["observed_15min"] for s in report["sessions"])
                assert (await lab.state())["syntheticCalls"] == num + 1
                await p.click("#closeReview")
                await lab.stop()
                assert not await p.is_visible("#reviewDevices")
                ended, check = await export_ended(lab, dest, mode + "-ended", report)
                manual.append(check)
            reconnect, disconnected = await reconnect_and_drop(lab, dest, folder, bank, ended)
            # history.manual and history.disconnect compare each active export to a download after
            # teardown. "live" counts active synthetic tracks, "synthetic_calls" counts all requests
            # for virtual input since page load. "records" includes every attempt on this page.
            # history.reconnect.before/after are the five visible current-call progress groups.
            # new_case_enabled describes Q02's pass button separately from record retention.
            # history.passed covers lifecycle and export checks only. Keep the original ten rows,
            # six viewports and two-session snapshot separate from this supplemental third call.
            history = {"passed": True, "manual": manual, "reconnect": reconnect, "disconnect": disconnected}
            ok = lab.local() and not lab.js_errors and all(x["enabled"] for x in rows)
            ok = ok and not any(c["clipped"] for c in checks)
            save_json(
                dest / "result.json",
                {
                    "passed": ok,
                    "bank": args.bank,
                    "physical": False,
                    "human_review": False,
                    "muted": True,
                    "checks": checks,
                    "local": lab.local(),
                    "errors": lab.js_errors,
                    "rows": rows,
                    "export_without_audio_or_text": True,
                    "sessions": report["sessions"],
                    "history": history,
                },
            )
            print("device guide", ok, lab.js_errors, checks, flush=True)
            if not ok:
                raise RuntimeError("Review one or more device-test cases")
        except BaseException:
            if not p.is_closed():
                await p.screenshot(path=dest / "diagnostic.png")
                save_json(
                    dest / "debug.json", {"events": (await lab.events(0))[-75:], "errors": lab.js_errors}
                )
                if await p.is_visible("#closeReview"):
                    await p.click("#closeReview")
            raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bank", required=True)
    asyncio.run(run(parser.parse_args()))
