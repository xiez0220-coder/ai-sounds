"""One silent rehearsal of the browser's device guide using synthetic prompts.

python -m tools.guide_session --bank bank-YYYYMMDD-HHMMSS [--quick]
The full run schedules 150 attempts, usually about 25–35 minutes. Quick runs
schedule nine, without the 905 s wait. Create STOP in the printed private
checks/guide-* directory to interrupt. Inspect progress.json, then result.json
or aborted.json. To recheck the marked copy with the private checks path in $Checks,
python -m tools.audit_device_export "$Checks/guide-YYYYMMDD-HHMMSS/guide-synthetic-export.json"
Automated clicks demonstrate UI behavior only. Real listening is still required.
Exit 0 means the requested automated checks succeeded. Exit 1 means completed
with issues. Exit 2 indicates an interrupted or incomplete run.
"""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from contextlib import redirect_stdout, suppress
from datetime import datetime
from hashlib import sha256
from itertools import pairwise
from time import perf_counter

from playwright.async_api import Error as BrowserError
from playwright.async_api import TimeoutError as BrowserTimeout

from aisounds.paths import CHECKS, PRIVATE, save_json, verify_roots
from tools import audit_device_export as auditor
from tools import device_check
from tools.duplex_check import provenance
from tools.duplex_lab import studio
from tools.harness import Harness
from tools.mic_bank import DIGEST, folder_for, load_bank

DISCLOSURE = {
    "synthetic": True,
    "physical": False,
    "muted": True,
    "human": False,
    "hardware": False,
    "human_review": False,
    "hardware_verified": False,
    "independent_verification": False,
    "export_complete": False,
    "manual_review_required": True,
}
HEADSET_SECONDS = 905
TRIAL_TIMEOUT = 90
RUN_TIMEOUT = 50 * 60


def schedule(quick):
    """One predetermined ordering, independent of the outcomes."""
    return {
        mode: [k for k in auditor.KEYS if k in auditor.REQUIRED[mode] and (not quick or k.endswith("01"))]
        for mode in auditor.MODES
    }


def marked(raw):
    """Tag even a perfect synthetic run before invoking the independent export auditor."""
    report = {**raw, **DISCLOSURE}
    audit = auditor.audit(report, synthetic_hint=True)
    if audit.get("synthetic_hint") is not True or any(
        audit.get(k) is not False
        for k in ("export_complete", "hardware_verified", "independent_verification")
    ):
        raise ValueError("invalid synthetic review status")
    return report, {**audit, **DISCLOSURE}


def summarize(plan, rows, snapshot=None):
    """Separate an explicit negative score, a measurement gap and an absent submission."""
    report, audit = snapshot if snapshot else ({}, {})
    by_mode = {}
    for call, (mode, keys) in enumerate(plan.items(), 1):
        attempts = [r for r in rows if r["mode"] == mode]
        attempted = [r["key"] for r in attempts]
        submitted = [r for r in report.get("records", []) if r["mode"] == mode]
        submitted_keys = [r["key"] for r in submitted]
        counts = Counter(submitted_keys)
        failures = [r["key"] for r in submitted if r["passed"] is not True]
        review = audit.get("modes", {}).get(mode, {})
        linked = review.get("sessions", [])
        observed = len(linked) == 1 and linked[0]["call_number"] == call
        agreed = (
            observed
            and submitted_keys == attempted == keys
            and all(
                x["enabled"] is r["passed"]
                and x["status"] == "clicked"
                and r["call_number"] == call
                and r["kind"] == auditor.KEYS[x["key"]]
                for x, r in zip(attempts, submitted, strict=True)
            )
        )
        by_mode[mode] = {
            "planned": len(keys),
            "attempted": len(attempts),
            "not_attempted": [k for k in keys if k not in attempted],
            "button_disabled": [r["key"] for r in attempts if r["enabled"] is False],
            "timeouts": [r["key"] for r in attempts if r["status"] == "timeout"],
            "ui_errors": [r["key"] for r in attempts if r["status"] == "ui_error"],
            "missing_raw_events": [r["key"] for r in attempts if not r["raw_events"]],
            "aborted": [r["key"] for r in attempts if r["status"] == "aborted"],
            "snapshot_available": observed,
            "submitted": len(submitted) if observed else None,
            "failed": failures if observed else None,
            "missing": [k for k in keys if k not in counts] if observed else None,
            "duplicates": [k for k, n in counts.items() if n > 1],
            "measurement_gaps": review["first"]["measurement_gaps"] if observed else None,
            "order_and_scores_match": agreed,
            "linked_15min": observed and linked[0]["linked_15min"],
            "thresholds": {
                k: review["first"]["browser"][k]
                for k in ("latency", "silence", "questions_met", "scenes_met", "scenes_strict_met")
            }
            if observed and set(keys) == auditor.REQUIRED[mode]
            else None,
        }
    return by_mode


def machine_checks(stats, audit, quick):
    """An automated result has no bearing on the unperformed listening review."""
    return bool(
        audit["header_matches"]
        and audit["summary_matches"]
        and audit["limits_match"]
        and not audit["invalid_session_count"]
        and not audit["invalid_record_count"]
        and audit["in_call_order"]
        and not audit["identical_record_copies"]
        and all(
            s["order_and_scores_match"]
            and not s["failed"]
            and not s["measurement_gaps"]
            and not s["missing_raw_events"]
            for s in stats.values()
        )
        and (
            quick
            or (
                stats["headset"]["linked_15min"]
                and stats["headset"]["thresholds"]["questions_met"]
                and all(s["thresholds"]["scenes_strict_met"] for s in stats.values())
            )
        )
    )


def verify_stats(ready, samples, cutoff, session, minimum):
    """Match the post-trial automatic update against the actual exported call."""
    previous = [ready, *samples]
    if not samples or any(
        y["session_id"] != ready["session_id"]
        or y["sequence"] <= x["sequence"]
        or y["observed"] < x["observed"]
        or y["rtc"]["local_only"] is not True
        or y["rtc"].get("error")
        for x, y in pairwise(previous)
    ):
        raise ValueError("invalid automatic statistics sequence")
    fields = (
        "received_frames",
        "send_frames",
        "speech_frames",
        "speech_with_fresh_input",
        "rx_while_tx",
        "lost",
        "underruns",
        "max_rx_gap_ms",
        "max_tx_gap_ms",
        "sender_stalls",
    )
    for event in reversed(samples):
        elapsed = (event["observed"] - ready["observed"]) / 1000
        if (
            event["sequence"] >= cutoff
            and elapsed >= minimum
            and session["seconds"] >= minimum
            and abs(session["seconds"] - elapsed) < 1.1
            and session["local_only"] is True
            and all(session[k] == event["rtc"][k] for k in fields)
        ):
            return {
                "automatic_stats": len(samples),
                "last_matching_s": round(elapsed, 3),
                "exported_s": session["seconds"],
                "observed_15min": session["observed_15min"],
            }
    raise ValueError("export did not include fresh statistics")


class Guide:
    def __init__(self, dest, name, bank, quick):
        self.dest = dest
        self.bank = bank
        self.source = folder_for(name)
        self.started = perf_counter()
        self.plan = schedule(quick)
        self.active = None
        self.rows = []
        self.snapshot = None
        self.sessions = {}
        self.limit = 900 if quick else RUN_TIMEOUT
        used = {k for keys in self.plan.values() for k in keys if not k.startswith("E")}
        self.meta = {
            **DISCLOSURE,
            "tag": dest.name,
            "bank": name,
            "quick": quick,
            "plan": self.plan,
            "started": datetime.now().astimezone().isoformat(),
            "source_plan": DIGEST,
            "stimuli": {k: bank[k]["sha256"] for k in sorted(used)},
            "provenance": provenance(),
            "target_s": 0 if quick else HEADSET_SECONDS,
            "timeout_s": self.limit,
            "trial_timeout_s": TRIAL_TIMEOUT,
            "scoring": "The script selects pass only when the guide enables it. No human judgment.",
        }

    def checkpoint(self, stage="progress", **extra):
        record = {
            **self.meta,
            "elapsed_s": round(perf_counter() - self.started, 2),
            "stage": stage,
            "updated": datetime.now().astimezone().isoformat(),
            "summary": summarize(self.plan, self.rows, self.snapshot),
            "sessions": self.sessions,
            "rows": self.rows,
            **extra,
        }
        save_json(self.dest / (stage + ".json"), record)
        return record

    async def attempt(self, lab, mode, key):
        path = self.dest / f"{mode}-{key}.json"
        if path.exists():
            raise ValueError("duplicate attempt")
        begin = await lab.index()
        start = perf_counter()
        row = {"mode": mode, "key": key, "status": "aborted", "enabled": None}
        item = None
        try:
            async with asyncio.timeout(TRIAL_TIMEOUT):
                with redirect_stdout(None):
                    item = await device_check.play_case(
                        lab, auditor.KEYS[key], int(key[1:]) - 1, self.source, self.bank
                    )
            if item["id"] != key or item["mode"] != mode or type(item["enabled"]) is not bool:
                raise ValueError("guide changed selected case")
            row.update(status="clicked", enabled=item["enabled"])
        except (TimeoutError, BrowserTimeout):
            row.update(status="timeout")
        except RuntimeError:
            tail = await lab.events(begin)
            if any(e["type"] == "disconnected" for e in tail):
                raise ConnectionError("guided connection lost") from None
            if not any(e["type"] == "error" for e in tail):
                raise
            row.update(status="ui_error")
        finally:
            row["seconds"] = round(perf_counter() - start, 2)
            evidence = {}
            try:
                async with asyncio.timeout(3):
                    events, observation = await lab.snapshot(begin)
                    evidence = {"events": events, **observation}
            except (BrowserError, TimeoutError, RuntimeError) as exc:
                evidence["error"] = type(exc).__name__
                with suppress(Exception):
                    async with asyncio.timeout(2):
                        evidence["events"] = await lab.events(begin)
            finally:
                row["raw_events"] = len(evidence.get("events", []) or (item or {}).get("events", []))
                save_json(path, {**DISCLOSURE, "row": row, "guide": item, "observation": evidence})
                row["sha256"] = sha256(path.read_bytes()).hexdigest()
                self.rows.append(row)
                info = self.checkpoint()
                print(
                    len(self.rows), mode, key, row["status"], row["enabled"], info["elapsed_s"], flush=True
                )
        if row["status"] in {"timeout", "ui_error"}:
            # Discard the unfinished UI attempt, never submit a second score or retry that key.
            if await lab.page.is_visible("#testReset"):
                await lab.page.click("#testReset", timeout=2500)
            await lab.quiet(650)

    async def download(self, lab, label):
        raw = await device_check.export(lab.page, self.dest / "raw", label)
        snapshot = marked(raw)
        report, audit = snapshot
        save_json(self.dest / (label + "-synthetic-export.json"), report)
        save_json(self.dest / (label + "-synthetic-audit.json"), audit)
        prior = self.snapshot
        self.snapshot = snapshot
        if prior and report["records"][: len(prior[0]["records"])] != prior[0]["records"]:
            raise ValueError("earlier review changed")
        return report

    async def refresh(self, lab, ready, mode):
        # No manual stats command. Wait for an update from the open guide's own ticker.
        minimum = self.meta["target_s"] if mode == "headset" else 0
        while True:
            index = await lab.index()
            event = await lab.wait("stats", index, seconds=11)
            age = (event["observed"] - ready["observed"]) / 1000
            if event["session_id"] != ready["session_id"] or event["rtc"]["local_only"] is not True:
                raise ConnectionError("unexpected guided session")
            self.sessions[mode].update(automatic_s=round(age, 3))
            self.checkpoint()
            if age >= minimum:
                return event["sequence"], minimum

    async def exercise(self, lab):
        for call, (mode, keys) in enumerate(self.plan.items(), 1):
            if (self.dest / "STOP").exists():
                raise InterruptedError
            ready = await lab.start(mode)
            state = await lab.state()
            if (
                ready["mode"] != mode
                or not ready["local"]
                or state["realMic"]
                or state["syntheticCalls"] != call
                or state["live"] != 1
            ):
                raise ConnectionError("unexpected audio source")
            self.sessions[mode] = {"call_number": call, "ready_s": lab.ready_s}
            start = await lab.index()
            await lab.page.click("#reviewDevices")
            await lab.page.wait_for_selector("#review[open]", timeout=5000)
            self.active = mode
            for k in keys:
                if (self.dest / "STOP").exists():
                    raise InterruptedError
                await self.attempt(lab, mode, k)
                if lab.js_errors or not lab.local():
                    raise RuntimeError("unexpected browser behavior")
            cutoff, minimum = await self.refresh(lab, ready, mode)
            report = await self.download(lab, "headset" if mode == "headset" else "guide")
            samples = await lab.page.evaluate("i=>lab.events.slice(i).filter(e=>e.type==='stats')", start)
            save_json(
                self.dest / (mode + "-stats.json"), {"ready": ready, "cutoff": cutoff, "samples": samples}
            )
            link = report["sessions"][-1]
            if len(report["sessions"]) != call or link["mode"] != mode or link["call_number"] != call:
                raise ValueError("session mismatch")
            self.sessions[mode].update(verify_stats(ready, samples, cutoff, link, minimum))
            self.active = None
            await lab.page.click("#closeReview")
            await lab.stop()
            self.sessions[mode].update(closed=True)
            self.checkpoint()

    async def supervise(self, lab):
        task = asyncio.create_task(self.exercise(lab))
        try:
            async with asyncio.timeout(self.limit):
                while not task.done():
                    done, _ = await asyncio.wait([task], timeout=1)
                    if done:
                        break
                    if (self.dest / "STOP").exists():
                        raise InterruptedError
                    mode = self.active
                    if mode:
                        alive = await lab.page.evaluate("""() => lab.ws?.readyState===WebSocket.OPEN
                            && lab.pc?.connectionState==='connected' && lab.ctx?.state==='running'
                            && document.getElementById('review').open""")
                        if self.active == mode and not alive:
                            raise ConnectionError("guided connection lost")
                await task
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def run(name, quick):
    if not __debug__:
        raise RuntimeError("guided export checks require assertions")
    verify_roots(create=False)
    if CHECKS.resolve() != PRIVATE / "checks":
        raise ValueError("private check directory required")
    bank = load_bank(name)
    tag = datetime.now().strftime("guide-%Y%m%d-%H%M%S")
    dest = CHECKS / tag
    dest.mkdir()
    (dest / "raw").mkdir()
    print(tag, flush=True)
    guide = Guide(dest, name, bank, quick)
    save_json(dest / "plan.json", guide.meta)
    try:
        async with Harness(tag, phase=2, probe=True) as app, studio(app) as lab:
            try:
                await guide.supervise(lab)
                if not lab.local() or lab.js_errors:
                    raise RuntimeError("unexpected browser behavior")
            except BaseException:
                # Keep even incomplete downloads separately. Do not reconnect to finish a broken call.
                with suppress(Exception):
                    async with asyncio.timeout(6):
                        if await lab.page.is_visible("#testExport"):
                            await guide.download(lab, "partial")
                with suppress(Exception):
                    if await lab.page.is_visible("#closeReview"):
                        await lab.page.click("#closeReview", timeout=2000)
                raise
        report, audit = guide.snapshot
        stats = summarize(guide.plan, guide.rows, guide.snapshot)
        ok = machine_checks(stats, audit, quick)
        result = guide.checkpoint(
            "result", closed=True, machine_checks_ok=ok, submitted=len(report["records"])
        )
        print(
            "Private result.json",
            result["elapsed_s"],
            "seconds. Review failed, missing and measurement_gaps. Recheck guide-synthetic-export.json"
            " with tools.audit_device_export.",
        )
        return 0 if ok else 1
    except BaseException as exc:
        guide.checkpoint("aborted", reason=type(exc).__name__)
        print("Private aborted.json", type(exc).__name__, flush=True)
        raise


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--bank", required=True)
    parser.add_argument("--quick", action="store_true")
    args = parser.parse_args()
    try:
        return asyncio.run(run(args.bank, args.quick))
    except (Exception, KeyboardInterrupt) as exc:  # noqa: BLE001 - keep private browser traces off stdout
        print("Rehearsal incomplete", type(exc).__name__)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
