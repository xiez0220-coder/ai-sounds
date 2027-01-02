"""Session-scoped allowlist of local, read-only queries. No shell or arbitrary paths."""

from __future__ import annotations

import asyncio
import re
import time
from collections import OrderedDict
from dataclasses import dataclass
from hashlib import sha256

from .paths import LLM_MODEL, MODELS, REPO, TTS_MODEL, load_json
from .security import Problem, check_id

TERMINAL = {"completed", "failed", "timeout", "cancelled"}
NAMES = {"models": "校验本机模型", "project": "检查项目清单"}


async def check_models(report):
    docs = load_json(REPO / "tools/assets.json")
    expected = {a["file"]: a for a in docs}
    targets = (TTS_MODEL, LLM_MODEL)
    for path in targets:
        if path.is_symlink() or path.resolve().parent != MODELS.resolve():
            raise ValueError("bad model location")
    total = sum(p.stat().st_size for p in targets)
    count = 0
    last = -1
    for path in targets:
        ref = expected["models/" + path.name]
        if path.stat().st_size != ref["size"]:
            raise ValueError("size mismatch")
        h = sha256()
        with path.open("rb") as src:
            while chunk := await asyncio.to_thread(src.read, 4 * 1024**2):
                await asyncio.to_thread(h.update, chunk)
                count += len(chunk)
                progress = int(99 * count / max(total, 1))
                if progress > last:
                    last = progress
                    report(progress)
        if h.hexdigest() != ref["sha256"]:
            raise ValueError("mismatch")
    return "语音模型与语言模型的文件大小和 SHA-256 均与清单匹配。"


async def check_project(report):
    def read():
        path = REPO / "TODO.md"
        if path.resolve().parent != REPO or path.stat().st_size > 1024 * 1024:
            raise ValueError("bad file")
        return path.read_text(encoding="utf-8-sig")

    report(20)
    doc = await asyncio.to_thread(read)
    tasks = set(re.findall(r"^\| ([A-GX][0-9]{2}) \|", doc, flags=re.MULTILINE))
    main = sum(not k.startswith("X") for k in tasks)
    report(95)
    return f"任务清单共列出 {main} 项主线任务和 {len(tasks) - main} 项可选任务。"


@dataclass
class Job:
    ident: str
    name: str
    turn: int
    state: str = "running"
    progress: int = 0
    detail: str = ""
    version: int = 0
    task: asyncio.Task | None = None


class Ledger:
    def __init__(self, session_id, current_turn, emit, workers=None):
        self.session_id = session_id
        self.turn = current_turn
        self.emit = emit
        self.workers = (
            workers if workers is not None else {"project": check_project, "models": check_models}
        )
        self.jobs = OrderedDict()
        self.closed = False
        self.executing = set()

    def snapshot(self, j):
        return {
            "job_id": j.ident,
            "job": j.name,
            "label": NAMES.get(j.name, j.name),
            "session_id": self.session_id,
            "source_turn": j.turn,
            "history_only": j.turn != self.turn(),
            "status": j.state,
            "percent": j.progress,
            "result": j.detail,
            "revision": j.version,
        }

    def update(self, j, state, percent, message=""):
        if self.closed or j.state in TERMINAL or self.jobs.get(j.ident) is not j:
            return
        if state == "running" and percent < j.progress:
            return
        value = max(j.progress, min(100, int(percent)))
        if j.version and state == j.state and value == j.progress and message == j.detail:
            return
        j.state = state
        j.progress = value
        j.detail = message
        j.version += 1
        self.emit("job", **self.snapshot(j))

    def submit(self, ident, name, timeout=60):
        check_id(ident)
        if not isinstance(name, str) or name not in self.workers:
            raise Problem(403, "job_denied")
        if self.closed:
            raise Problem(409, "closed")
        if type(timeout) not in (int, float) or not 0 < timeout <= 180:
            raise Problem(422, "bad_deadline")
        if ident in self.jobs:
            j = self.jobs[ident]
            if j.name != name:
                raise Problem(409, "duplicate_job")
            self.emit("job", **self.snapshot(j))
            return j
        if len(self.jobs) >= 64:
            raise Problem(429, "session_task_limit")
        if any(j.state == "running" and j.name == name for j in self.jobs.values()):
            raise Problem(429, "job_running")
        j = Job(ident, name, self.turn())
        self.jobs[ident] = j
        self.update(j, "running", 0)
        j.task = asyncio.create_task(self.run(j, timeout))
        return j

    def retired(self, task):
        self.executing.discard(task)
        # An uncooperative adapter may fail after its caller has timed out.
        if not task.cancelled():
            task.exception()

    async def run(self, j, timeout):
        started = asyncio.get_running_loop().create_future()
        worker = None

        async def execute():
            # Charge the execution budget from the worker's first poll, so the
            # supervisor and progress callback agree even after a scheduling stall.
            deadline = time.perf_counter() + timeout
            started.set_result(deadline)

            def report(percent):
                if time.perf_counter() < deadline:
                    self.update(j, "running", percent)

            return await self.workers[j.name](report)

        try:
            worker = asyncio.create_task(execute())
            self.executing.add(worker)
            worker.add_done_callback(self.retired)
            # Keep the deadline in a separate task. A slow tool may catch
            # CancelledError, but cannot postpone sealing the user's job.
            deadline = await started
            done, _ = await asyncio.wait({worker}, timeout=max(0, deadline - time.perf_counter()))
            if not done or time.perf_counter() >= deadline:
                raise TimeoutError
            answer = worker.result()
            self.update(j, "completed", 100, answer)
        except TimeoutError:
            self.update(j, "timeout", j.progress, "已超时")
        except asyncio.CancelledError:
            self.update(j, "cancelled", j.progress, "已取消")
        except Exception:  # noqa: BLE001 - a replaceable tool cannot interrupt the audio session
            self.update(j, "failed", j.progress, "无法完成，请检查本地文件。")
        finally:
            if worker is not None and not worker.done():
                worker.cancel()

    def get(self, ident):
        j = self.jobs.get(check_id(ident))
        if not j:
            raise Problem(404, "unknown_job")
        return j

    def cancel(self, ident):
        j = self.get(ident)
        if j.state not in TERMINAL:
            self.update(j, "cancelled", j.progress, "已取消")
            j.task.cancel()
        else:
            self.emit("job", **self.snapshot(j))

    async def close(self):
        self.closed = True
        for j in self.jobs.values():
            if j.state not in TERMINAL:
                j.state, j.detail = "cancelled", "已取消"
                j.version += 1
        tasks = [j.task for j in self.jobs.values() if j.task and not j.task.done()]
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        pending = {t for t in self.executing if not t.done()}
        if pending:
            for t in pending:
                t.cancel()
            await asyncio.wait(pending, timeout=0.05)
