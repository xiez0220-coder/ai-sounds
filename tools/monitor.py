"""Resource measurements for local validation. No command line or text captured."""

import json
import os
import threading
import time
from contextlib import suppress

import psutil
import pynvml as nv

from aisounds.paths import LOGS

M = 1024**2


class Watch:
    def __init__(self, name, pid=lambda: None):
        self.pid = pid
        self.path = LOGS / (name + ".jsonl")
        self.rows = []
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.last_pid = None
        self.process = self.q = None
        self.counters = []
        self.error = None

    def __enter__(self):
        nv.nvmlInit()
        self.gpu = nv.nvmlDeviceGetHandleByIndex(0)
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.stop.set()
        self.thread.join(timeout=5)
        nv.nvmlShutdown()
        if self.error and not args[0]:
            raise self.error

    def unlink(self):
        if self.q is not None:
            import win32pdh as pdh

            with suppress(Exception):
                pdh.CloseQuery(self.q)
        self.q = None
        self.counters = []
        self.process = None

    def windows_gpu(self, pid, now):
        import win32pdh as pdh

        if not self.counters and now >= getattr(self, "retry", 0):
            self.retry = now + 0.45
            label = "GPU Process Memory"
            names = pdh.EnumObjectItems(None, None, label, pdh.PERF_DETAIL_WIZARD)[1]
            for n in set(names):
                if n.startswith("pid_" + str(pid) + "_"):
                    if not self.q:
                        self.q = pdh.OpenQuery()
                    path = pdh.MakeCounterPath((None, label, n, None, -1, "Dedicated Usage"))
                    self.counters.append(pdh.AddCounter(self.q, path))
        if self.counters:
            pdh.CollectQueryData(self.q)
            return sum(pdh.GetFormattedCounterValue(c, pdh.PDH_FMT_LARGE)[1] for c in self.counters)

    def sample(self):
        now = time.perf_counter()
        mem = nv.nvmlDeviceGetMemoryInfo(self.gpu)
        pid = self.pid()
        row = {
            "t": round(now, 4),
            "epoch": round(time.time(), 3),
            "pid": pid,
            "used_mib": round(mem.used / M, 1),
            "free_mib": round(mem.free / M, 1),
            "ram_free_mib": round(psutil.virtual_memory().available / M, 1),
        }
        with suppress(nv.NVMLError):
            row["temp_c"] = nv.nvmlDeviceGetTemperature(self.gpu, nv.NVML_TEMPERATURE_GPU)
            row["gpu_percent"] = nv.nvmlDeviceGetUtilizationRates(self.gpu).gpu
        if pid != self.last_pid:
            self.unlink()
            self.last_pid = pid
            self.retry = 0
        if pid:
            with suppress(psutil.Error):
                if self.process is None:
                    self.process = psutil.Process(pid)
                row["rss_mib"] = round(self.process.memory_info().rss / M, 1)
                row["cpu_percent"] = self.process.cpu_percent()
            if os.name == "nt":
                try:
                    used = self.windows_gpu(pid, now)
                    if used is not None:
                        row["pid_dedicated_mib"] = round(used / M, 1)
                except Exception as e:  # noqa: BLE001 - PDH counters can disappear on process exit
                    row["pdh_error"] = str(e)[:110]
                    self.unlink()
        return row

    def run(self):
        try:
            with self.path.open("a", encoding="utf8") as dest:
                while not self.stop.is_set():
                    t = time.monotonic()
                    row = self.sample()
                    self.rows.append(row)
                    print(json.dumps(row, ensure_ascii=False), file=dest, flush=True)
                    self.stop.wait(max(0.01, 0.2 - (time.monotonic() - t)))
        except Exception as e:  # noqa: BLE001 - re-raised by __exit__ on the main thread
            self.error = e
        finally:
            self.unlink()

    def summary(self, start=0, end=float("inf")):
        rows = [r for r in self.rows if start <= r["t"] <= end]

        def agg(key, func=max):
            return func((r[key] for r in rows if key in r), default=None)

        return {
            "samples": len(rows),
            "peak_total_mib": agg("used_mib"),
            "min_free_mib": agg("free_mib", min),
            "peak_pid_dedicated_mib": agg("pid_dedicated_mib"),
            "peak_rss_mib": agg("rss_mib"),
            "peak_temp_c": agg("temp_c"),
            "min_ram_free_mib": agg("ram_free_mib", min),
            "pdh_error": agg("pdh_error"),
        }
