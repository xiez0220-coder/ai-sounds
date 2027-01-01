"""python -m tools.gateway_check. Live rejection, isolation, cancel and wake tests.
Creates private checks/gateway-*/result.json. Follow with tools.dual_load.
"""

import asyncio
import secrets
import time
from datetime import datetime
from hashlib import sha256

import psutil

from aisounds.client import headers
from aisounds.paths import CHECKS, VOICE, save_bytes, save_json
from aisounds.sound import pcm_from_wav, wav
from aisounds.upstream import recv
from tools.audit_dual import compare
from tools.corpus import corpus
from tools.harness import Harness
from tools.monitor import Watch


def rid():
    return secrets.token_hex(12)


def speech(k="N01", **extra):
    return dict(text=corpus()[k][0], request_id=rid(), voice_id=VOICE, **extra)


async def verify(h, tests):
    async def status(method, route, expected, client="codex", **kwargs):
        kwargs.setdefault("headers", headers(client) if client else {})
        async with h.http.request(method, h.url + route, allow_redirects=False, **kwargs) as r:
            body = await r.read()
            assert r.status == expected, (route, expected, r.status, body[:70])
            if expected != 200:
                assert b":\\" not in body and b"/private/" not in body and b"traceback" not in body.lower()
            return body

    for method, route, expected, options in [
        ("GET", "/v1/health", 401, {"client": None}),
        ("GET", "/v1/voices", 401, {"headers": {"Authorization": "Bearer " + "a" * 48}}),
        ("GET", "/v1/health", 403, {"headers": {**headers("codex"), "Origin": "https://example.invalid"}}),
        ("GET", "/v1/health", 403, {"headers": {**headers("codex"), "Host": "other.invalid"}}),
        ("GET", "/v1/voices?token=invalid", 400, {}),
        ("POST", "/v1/voices", 405, {}),
        ("DELETE", "/v1/voices/qinghe", 404, {}),
        ("GET", "/v1/voices/qinghe", 404, {}),
        ("POST", "/v1/load", 404, {}),
        ("POST", "/v1/unload", 404, {}),
        ("POST", "/v1/audio/speech", 404, {}),
        ("POST", "/v1/invite", 403, {}),
        ("POST", "/v1/speak", 403, {"json": {"text": "hello", "voice_id": "unknown"}}),
        ("POST", "/v1/speak", 422, {"json": {"text": "你" * 501}}),
        ("POST", "/v1/speak", 422, {"json": {"text": 1}}),
        ("POST", "/v1/speak", 422, {"json": {"text": "a", "request_id": "../bad"}}),
        ("POST", "/v1/speak", 400, {"json": {"text": "a", "ref_audio": "external.wav"}}),
        ("POST", "/v1/speak", 415, {"data": "text"}),
        ("POST", "/v1/speak", 413, {"json": {"text": "a" * 17000}}),
        ("POST", "/v1/speak", 204, {"json": {"text": "~~~\nskip\n~~~"}}),
        ("GET", "/v1/dialogue", 404, {}),
        ("GET", "/v1/assessment", 401, {"client": None}),
        ("GET", "/v1/assessment", 404, {}),
    ]:
        await status(method, route, expected, **options)
        tests["status"].append([method, route.split("?")[0], expected])
    assert not h.pid()
    assert (await h.cli("speak", "--stdin", stdin=b""))["status"] == "skipped"
    assert (await h.cli("speak", "--stdin", stdin=b"~~~js\nconsole.log(1)\n~~~"))["status"] == "skipped"
    assert (await h.cli("voices"))["voices"][0]["voice_id"] == VOICE
    assert not (await h.cli("doctor"))["cloud_fallback"]
    tests["cli_empty_code_skipped"] = True
    assert not h.pid()

    initial = {}

    async def normal(data, client="codex"):
        async with h.http.post(h.url + "/v1/speak", headers=headers(client), json=data) as r:
            if r.status == 409:
                return (await r.json())["error"]
            assert r.status == 200 and r.headers["X-Request-ID"] == data["request_id"]
            pcm = pcm_from_wav(await r.read())
            if not initial:
                initial["pcm"] = pcm
                save_bytes(CHECKS / h.label / "baseline.wav", wav(pcm))
            return sha256(pcm).hexdigest()

    async def active_cancel():
        a = speech()
        a["text"] = corpus()["R06"][0] * 6
        t = asyncio.create_task(normal(a))
        await h.wait(active=1, loaded=True)
        b = speech()
        u = asyncio.create_task(normal(b, "dsh"))
        await h.wait(waiting=1)
        await status("POST", "/v1/cancel", 404, client="dsh", json={"request_id": a["request_id"]})
        await status("POST", "/v1/speak", 409, json=a)
        c = speech()
        t2 = asyncio.create_task(normal(c))
        await h.wait(waiting=2)
        await status("POST", "/v1/speak", 429, json=speech())
        await status("POST", "/v1/cancel", 200, json={"request_id": c["request_id"]})
        assert await t2 == "cancelled"
        result = await h.cli("cancel", a["request_id"])
        assert result["status"] == "cancelled" and await t == "cancelled"
        actual = await u
        assert actual == baseline
        tests["ownership"] = {
            "cross_cancel": 404,
            "duplicate": 409,
            "queue_full": 429,
            "queued_cancel": True,
            "running_cancel": True,
            "other_digest_matches": actual == baseline,
        }

    baseline = await normal(speech())
    tests["baseline"] = baseline
    await active_cancel()

    async def web_session():
        async with h.http.post(h.url + "/v1/invite", headers=headers("studio")) as resp:
            assert resp.status == 200
            code = (await resp.json())["code"]
        async with h.http.post(
            h.url + "/v1/exchange", headers={"Origin": h.url}, json={"code": code}
        ) as resp:
            assert resp.status == 200
            return {"Authorization": "Bearer " + (await resp.json())["session"]}

    first, second = await web_session(), await web_session()
    spoken = speech("R08")
    spoken["text"] *= 3

    async def web_speak():
        async with h.http.post(h.url + "/v1/speak", headers=first, json=spoken) as response:
            assert response.status == 409
            return (await response.json())["error"]

    request = asyncio.create_task(web_speak())
    await h.wait(active=1)
    which = {"request_id": spoken["request_id"]}
    await status("POST", "/v1/cancel", 404, headers=second, json=which)
    await status("POST", "/v1/cancel", 200, headers=first, json=which)
    assert await request == "cancelled"
    tests["separate_browser_sessions"] = True

    async def verify_cycle(round_number):
        await status(
            "GET", "/v1/voices", 401, headers={"Authorization": "Bearer " + secrets.token_urlsafe(36)}
        )
        await status("POST", "/v1/speak", 403, json={"text": "本机检查", "voice_id": "unknown"})
        for endpoint in ("/v1/load", "/v1/unload", "/v1/audio/speech"):
            await status("POST", endpoint, 404)
        t0 = time.perf_counter()
        msg = speech("R07", format="pcm")
        msg["text"] *= 4
        r = await h.http.post(h.url + "/v1/speak", headers=headers("codex"), json=msg)
        assert r.status == 200 and await r.content.readexactly(3840)
        t1 = time.perf_counter()
        r.close()
        await h.wait(active=0)
        tests["disconnect"] = {
            "start_ms": round((t1 - t0) * 1000, 2),
            "released_by_ms": round((time.perf_counter() - t1) * 1000, 2),
        }
        assert await normal(speech(), "dsh") == baseline
        tests["disconnect"]["next_is_clean"] = True

        async with h.http.ws_connect(h.url + "/v1/stream", headers=headers("dsh")) as ws:
            assert (await recv(ws))["type"] == "ready"
            for i in range(2):
                ident = rid()
                await ws.send_json({"type": "start", "voice_id": VOICE, "request_id": ident})
                started = await recv(ws)
                assert started["type"] == "started" and started["request_id"] == ident
                if i == 0:
                    await ws.send_json({"type": "instruction", "style": "natural"})
                    await ws.send_json({"type": "text", "text": "先做一段"})
                    await ws.send_json({"type": "flush", "text": "可以中途停止的语音。" * 5})
                    while not isinstance(await recv(ws), bytes):
                        pass
                    before = time.perf_counter()
                    already_sent = 0
                    await ws.send_json({"type": "cancel"})
                    while True:
                        m = await recv(ws)
                        if isinstance(m, bytes):
                            already_sent += len(m)
                        if isinstance(m, dict) and m["type"] == "cancelled":
                            assert m["request_id"] == ident
                            break
                    elapsed = round((time.perf_counter() - before) * 1000, 2)
                    # Every subsequent frame before the next start must be absent.
                    try:
                        late = await recv(ws, 0.18)
                    except TimeoutError:
                        late = None
                    assert late is None, "late packet after cancellation"
                    tests["ws_cancel"] = True
                else:
                    await ws.send_json({"type": "end", "text": corpus()["N01"][0]})
                    data = bytearray()
                    while True:
                        m = await recv(ws)
                        if isinstance(m, bytes):
                            data.extend(m)
                        elif m["type"] == "done":
                            break
                        elif m["type"] == "error":
                            raise RuntimeError(m)
                    save_bytes(CHECKS / h.label / f"ws-reuse-{round_number}.wav", wav(bytes(data)))
                    result = compare(data, initial["pcm"])
                    tests["ws_reuse"] = {
                        "bytes": len(data),
                        "same_digest": sha256(data).hexdigest() == baseline,
                        "sha256": sha256(data).hexdigest(),
                        "signal": result,
                    }
                    assert len(data) > 9600 and result and result["nearly_identical"], result
        async with h.http.ws_connect(h.url + "/v1/stream", headers=headers("codex")) as ws:
            await recv(ws)
            await ws.send_json({"type": "start", "voice_id": "forbidden"})
            denial = await ws.receive_json(timeout=4)
            assert denial["type"] == "error" and denial["error"] == "voice_denied"
            tests["ws_voice_denied"] = True
        return {
            "number": round_number,
            "token_denied": 401,
            "voice_denied": 403,
            "management_denied": [404, 404, 404],
            "disconnect": dict(tests["disconnect"]),
            "ws_cancel": tests["ws_cancel"],
            "ws_voice_denied": tests["ws_voice_denied"],
            "ws_reuse": dict(tests["ws_reuse"]),
            "cancel_ack_ms": elapsed,
            "bytes_before_ack": already_sent,
            "after_ack_observation_ms": 180,
            "after_ack_packets": 0,
        }

    tests["cycles"] = []
    for number in range(1, 6):
        result = await verify_cycle(number)
        tests["cycles"].append(result)
        print("cycle", number, result["disconnect"]["released_by_ms"], result["cancel_ack_ms"], flush=True)

    for i in range(5):
        old = h.pid()
        await h.wait(loaded=False, engine_state="unloaded", active=0)
        assert not h.pid() and (not old or not psutil.pid_exists(old))
        start = time.perf_counter()
        assert await normal(speech()) == baseline
        tests["wakes"].append(
            {"old": old, "new": h.pid(), "ms": round((time.perf_counter() - start) * 1000, 1)}
        )
        assert h.pid() and h.pid() != old
        print("wake", i + 1, tests["wakes"][-1], flush=True)
    prev = h.proc.pid
    engine_pid = h.pid()
    await h.stop()
    assert not psutil.pid_exists(prev) and not psutil.pid_exists(engine_pid)
    await h.start()
    assert await normal(speech(), "dsh") == baseline
    tests["restart_same_digest"] = True


async def main():
    tag = datetime.now().strftime("gateway-%Y%m%d-%H%M%S")
    folder = CHECKS / tag
    print(tag, flush=True)
    tests = {"status": [], "wakes": [], "passed": False}
    async with Harness(tag, idle=1.6) as h:
        with Watch(tag, h.pid) as mon:
            try:
                await verify(h, tests)
                tests["passed"] = True
            finally:
                tests["resources"] = mon.summary()
                save_json(folder / "result.json", tests)
    print("passed", tests["passed"], tests["disconnect"], tests["ws_reuse"])


if __name__ == "__main__":
    asyncio.run(main())
