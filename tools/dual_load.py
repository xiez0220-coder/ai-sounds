"""D04 paced integration soak on the actual CLI and DSH plugin.
python -m tools.dual_load --regression RUN
Private checks/dual-*/progress.json and result.json. Create STOP in that folder to end a run early.
"""

from __future__ import annotations

import argparse
import asyncio
import re
import secrets
from collections import Counter, defaultdict
from datetime import datetime
from hashlib import sha256
from time import perf_counter as clock

from aisounds import dsh
from aisounds.client import headers
from aisounds.paths import CHECKS, LOGS, OUTPUT, load_json, save_bytes, save_json
from aisounds.sound import metrics, pcm_from_wav, wav
from tools.corpus import corpus
from tools.harness import Harness
from tools.monitor import Watch


def expected(folder):
    hashes = defaultdict(set)
    report = load_json(folder / "result.json")
    if not report["completed"] or len(report["warm"]) != 90:
        raise RuntimeError("Need full regression first")
    for r in report["warm"]:
        blob = (folder / r["file"]).read_bytes()
        if sha256(blob).hexdigest() != r["sha256"]:
            raise ValueError("Regression sample changed")
        hashes[r["key"]].add(sha256(pcm_from_wav(blob)).hexdigest())
    assert len(hashes) == 30
    return hashes


async def once(h, folder, ref, index, client, key):
    t = clock()
    info = {"index": index, "client": client, "key": key, "started": t, "success": False}
    text = corpus()[key][0]
    try:
        if client == "codex":
            ident = f"{folder.name}-{index:02d}"
            arg = await h.cli("speak", "--stdin", "--request-id", ident, stdin=text.encode())
            assert arg["request_id"] == ident and arg["client"] == client
            path = OUTPUT / (ident + ".wav")
            blob = path.read_bytes()
            assert sha256(blob).hexdigest() == arg["sha256"]
            pcm = pcm_from_wav(blob)
            info.update(file=path.name, request_id=ident)
        else:
            provider, pcm = await dsh.render(text, h.port)
            assert not provider["stopped"] and provider["late"] == 0
            file = f"dsh-{index:02d}.wav"
            save_bytes(folder / file, wav(pcm))
            info.update(file=file, first_ms=provider["first_ms"], chunks=provider["chunks"])
        digest = sha256(pcm).hexdigest()
        others = [k for k in ref if k != key and digest in ref[k]]
        signal = metrics(pcm)
        info.update(
            sha256=digest,
            other_match=others,
            expected_match=digest in ref[key],
            seconds=signal["duration_s"],
            signal_ok=signal["signal_ok"],
            success=digest in ref[key] and not others and signal["signal_ok"],
        )
    except Exception as exc:  # noqa: BLE001 - every failure counts against the full denominator
        info.update(failure=type(exc).__name__)
    info["duration"] = round(clock() - t, 4)
    return info


async def codex_cancel(h, ident):
    text = (corpus()["R02"][0] * 7).encode()
    task = asyncio.create_task(h.cli("speak", "--stdin", "--request-id", ident, stdin=text, ok=False))
    await h.wait(active=1)
    async with h.http.post(h.url + "/v1/cancel", headers=headers("dsh"), json={"request_id": ident}) as r:
        status = r.status
    result = await h.cli("cancel", ident)
    cancelled = await task
    return {
        "client": "codex",
        "status": result["status"],
        "foreign_status": status,
        "ok": status == 404
        and cancelled.get("error") == "cancelled"
        and not (OUTPUT / (ident + ".wav")).exists(),
    }


async def dsh_cancel(h):
    data, pcm = await dsh.render(corpus()["R05"][0] * 5, h.port, abort=True)
    return {
        "client": "dsh",
        "status": "cancelled",
        "late": data["late"],
        "ok": pcm is None and data["stopped"] and not data["late"],
    }


async def run(args):
    if not re.fullmatch(r"regression-[0-9a-f-]+", args.regression):
        raise ValueError("bad run name")
    baseline = expected(CHECKS / args.regression)
    dsh.prepare()
    tag = datetime.now().strftime("dual-%Y%m%d-%H%M%S")
    folder = CHECKS / tag
    folder.mkdir()
    print(tag, flush=True)
    rows = []
    cancels = []
    pids = set()
    starts = []
    max_processes = 0
    total = 50 if not args.quick else 3
    span = 1810 if not args.quick else 16
    keys = list(corpus())
    summary = {
        "started": datetime.now().astimezone().isoformat(),
        "mode": "quick" if args.quick else "full",
        "planned_pairs": total,
        "regression": args.regression,
        "clients": ["codex-cli", "DSH registry " + dsh.VERSION],
    }
    save_json(folder / "plan.json", summary)
    async with Harness(tag, idle=180) as h:
        gateway_pid = h.server_pid
        with (folder / "samples.txt").open("w", encoding="utf8") as samples:

            def observe():
                nonlocal max_processes
                current = h.children()
                pids.update(current)
                max_processes = max(max_processes, len(current))
                print(round(clock(), 3), ",".join(map(str, current)) or "-", file=samples)
                return current[0] if current else None

            start = clock()
            with Watch(tag, observe) as monitor:
                try:
                    for i in range(total):
                        target = start + span * i / (total - 1)
                        while clock() < target:
                            if (folder / "STOP").exists():
                                raise InterruptedError("stopped")
                            await asyncio.sleep(min(1, max(0.025, target - clock())))
                        if (folder / "STOP").exists():
                            raise InterruptedError("stopped")
                        tasks = []
                        if i in (1, 9, 17, 25, 33, 41):
                            ident = "cancel-" + secrets.token_hex(8)
                            tasks.append(asyncio.create_task(codex_cancel(h, ident)))
                            await h.wait(active=1)
                        elif i in (2, 10, 18, 26, 34, 42):
                            tasks.append(asyncio.create_task(dsh_cancel(h)))
                            await asyncio.sleep(0.5)
                        # Even and odd partitions never share an expected target.
                        left = keys[::2][i % 15]
                        right = keys[1::2][(i * 7 + 3) % 15]
                        a, b = await asyncio.gather(
                            once(h, folder, baseline, i, "codex", left),
                            once(h, folder, baseline, i, "dsh", right),
                        )
                        rows.extend((a, b))
                        for task in tasks:
                            cancel = await task
                            cancels.append(dict(index=i, **cancel))
                        health = await h.health()
                        starts.append(health["instance_starts"])
                        assert (
                            h.server_pid == gateway_pid and health["active"] == 0 and not health["waiting"]
                        )
                        summary.update(
                            elapsed=round(clock() - start, 3),
                            results=rows,
                            cancels=cancels,
                            pids=sorted(pids),
                            max_processes=max_processes,
                            engine_starts=max(starts),
                            success=sum(r["success"] for r in rows),
                            completed_pairs=i + 1,
                            resources=monitor.summary(),
                        )
                        save_json(folder / "progress.json", summary)
                        print(
                            i + 1,
                            total,
                            summary["elapsed"],
                            summary["success"],
                            len(cancels),
                            len(pids),
                            flush=True,
                        )
                finally:
                    summary.update(
                        elapsed=round(clock() - start, 3),
                        resources=monitor.summary(),
                        max_processes=max_processes,
                        results=rows,
                        cancels=cancels,
                        pids=sorted(pids),
                    )
                    save_json(folder / "progress.json", summary)
        info = load_json(__import__("aisounds.server", fromlist=["state_path"]).state_path(h.port))
        log = LOGS / ("gateway-" + info["instance"][:8] + "-tts.log")
        logdata = log.read_text(encoding="utf8", errors="replace")
        summary["oom_in_log"] = bool(
            re.search(r"out of (?:device )?memory|\boom\b|failed to allocate", logdata, re.IGNORECASE)
        )
        summary["log"] = log.name
    summary.update(
        finished=datetime.now().astimezone().isoformat(),
        misdelivery=sum(bool(r.get("other_match")) for r in rows),
        unmatched=sum(not r.get("expected_match", False) for r in rows),
        by_client=dict(Counter(r["client"] for r in rows if r["success"])),
    )
    summary["passed"] = bool(
        total == 50
        and len(rows) == 100
        and summary["elapsed"] >= 1800
        and summary["success"] >= 99
        and not summary["misdelivery"]
        and max_processes == len(pids) == max(starts) == 1
        and not summary["oom_in_log"]
        and len(cancels) == 12
        and all(c["ok"] for c in cancels)
    )
    save_json(folder / "result.json", summary)
    print({k: v for k, v in summary.items() if k not in ("results", "cancels")}, flush=True)
    if args.quick:
        assert len(rows) == 6 and all(x["success"] for x in rows) and all(x["ok"] for x in cancels)
    elif not summary["passed"]:
        raise RuntimeError("Review soak evidence")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--regression", required=True)
    p.add_argument("--quick", action="store_true")
    asyncio.run(run(p.parse_args()))
