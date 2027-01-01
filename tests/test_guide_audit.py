"""In-memory guide packages. No device, server or evidence directory is used.

    python -B -m pytest -q -p no:cacheprovider tests/test_guide_audit.py
Expect passing tests with no evidence files written, then run tools.audit_guide.
"""

import io
import json
import wave
from copy import deepcopy
from hashlib import sha256
from types import SimpleNamespace

import pytest

from tests.test_device_export import export as full_export
from tools import audit_guide as check
from tools import guide_session as producer

TAG = "guide-20270101-000001"
BANK = "bank-20270101-000000"
RUN = check.CHECKS / TAG
SOURCE = check.CHECKS / BANK
SECRET = "sensitive-fixture-value"


def encode(value):
    return value if isinstance(value, bytes) else json.dumps(value, allow_nan=False).encode()


def make_bank(files, plan):
    template = check.TEMPLATE.read_bytes()
    spec = json.loads(template)
    rows = {}
    for i, key in enumerate(k for k in plan["headset"] if not k.startswith("E")):
        blob = io.BytesIO()
        with wave.open(blob, "wb") as stream:
            stream.setparams((1, 2, 24000, 0, "NONE", ""))
            stream.writeframes(bytes((i + 1, 1)) * 2400)
        files[SOURCE / f"{key}.wav"] = blob.getvalue()
        prompt = spec[check.device.KEYS[key]][int(key[1:]) - 1]
        row = {
            "key": key,
            "signal_ok": True,
            "file": f"{key}.wav",
            "text": prompt,
            "duration_s": 0.1,
            "leading_ms": 10,
            "trailing_ms": 10,
            "sha256": sha256(blob.getvalue()).hexdigest(),
        }
        if key.startswith("P"):
            row.update(text=prompt["prefix"] + prompt["suffix"], gap_ms=prompt["ms"])
        rows[key] = row
    digest = sha256(template).hexdigest()
    files[SOURCE / "result.json"] = {"plan": digest, "synthetic": True, "physical": False, "rows": rows}
    return digest, {key: r["sha256"] for key, r in rows.items()}


def snapshot(files, label, raw):
    data = deepcopy(raw)
    if label == "headset":
        data["time"] = "2027-01-01T00:15:30.000Z"
        data["sessions"] = data["sessions"][:1]
        data["records"] = [r for r in data["records"] if r["mode"] == "headset"]
    views = check.device.audit(data)["modes"]
    data["summary"] = {
        mode: {part: view[part]["browser"] for part in ("first", "latest")}
        for mode, view in views.items()
        if view["attempts"]
    }
    marked, audit = producer.marked(deepcopy(data))
    files[RUN / "raw" / f"{label}-synthetic-export.json"] = data
    files[RUN / f"{label}-synthetic-export.json"] = marked
    files[RUN / f"{label}-synthetic-audit.json"] = audit
    return marked, audit


def add_session(files, link, quick):
    mode = link["mode"]
    seconds = 40 if quick else (910 if mode == "headset" else 300)
    link.update(
        seconds=seconds,
        observed_15min=seconds >= 900,
        max_tx_gap_ms=27,
        received_frames=50 * seconds,
        send_frames=50 * seconds,
    )
    sid = SECRET + mode
    ready = {"type": "ready", "session_id": sid, "sequence": 1, "observed": 0, "mode": mode, "local": True}
    rtc = {k: link[k] for k in (*check.RTC, "local_only")}
    sample = {
        "type": "stats",
        "session_id": sid,
        "sequence": 500,
        "observed": 1000 * seconds,
        "rtc": dict(rtc, error=None),
        "echo": {"enabled": mode == "speaker"},
    }
    earlier = deepcopy(sample)
    earlier.update(sequence=499, observed=1000 * (seconds - 1))
    earlier["rtc"]["received_frames"] -= 50
    files[RUN / f"{mode}-stats.json"] = {"ready": ready, "cutoff": 500, "samples": [earlier, sample]}
    return {
        "call_number": link["call_number"],
        "closed": True,
        "automatic_s": seconds,
        "automatic_stats": 2,
        "last_matching_s": seconds,
        "exported_s": seconds,
        "observed_15min": link["observed_15min"],
    }


def add_trial(files, mode, key, index, button):
    at = 1000 * (index + 1)
    events = [
        {
            "type": "thinking",
            "session_id": SECRET + mode,
            "observed": at,
            "sequence": index + 2,
            "text": SECRET,
        }
    ]
    if mode == "speaker":
        events.append({"type": "echo_processing", "observed": at + 1})
    events.append({"type": "render_start", "observed": at + 2, "sampleRate": 48000})
    injection = (
        None
        if key.startswith("E")
        else {"key": key, "rate": 48000, "level": 0.82, "start": 10, "end": 90, "at": at, "until": at + 80}
    )
    item = {
        "mode": mode,
        "id": key,
        "enabled": button,
        "injection": injection,
        "events": deepcopy(events),
        "note": SECRET,
    }
    row = {
        "mode": mode,
        "key": key,
        "enabled": button,
        "seconds": 0.9,
        "raw_events": len(events),
        "status": "timeout" if button is None else "clicked",
    }
    trial = dict(
        producer.DISCLOSURE, row=row, guide=None if button is None else item, observation={"events": events}
    )
    files[RUN / f"{mode}-{key}.json"] = trial
    return dict(row, sha256=sha256(encode(trial)).hexdigest())


def package(monkeypatch, *, quick=True, faults=False, timeout=False, unobserved=False):
    files = {}
    monkeypatch.setattr(check, "_read", lambda path: encode(files[path]))
    monkeypatch.setattr(
        check, "_trial_names", lambda _: {p.name for p in files if p.parent == RUN and p.stem[-1].isdigit()}
    )
    plan = producer.schedule(quick)
    digest, stimuli = make_bank(files, plan)
    raw = full_export()
    raw["time"] = "2027-01-01T00:21:00.000Z"
    raw["records"] = [
        r for r in raw["records"] if r["key"] in plan[r["mode"]] and not (timeout and r["key"] == "Q01")
    ]
    if faults:
        for record in raw["records"]:
            if record["key"] == "B01":
                record.update(passed=False, complete=False)
    links = {s["mode"]: add_session(files, s, quick) for s in raw["sessions"]}
    if unobserved:
        links["headset"]["observed_15min"] = raw["sessions"][0]["observed_15min"] = False
    buttons = {(r["mode"], r["key"]): r["passed"] for r in raw["records"]}
    rows = [
        add_trial(files, mode, key, i, buttons.get((mode, key)))
        for mode, items in plan.items()
        for i, key in enumerate(items)
    ]
    snapshot(files, "headset", raw)
    marked, audit = snapshot(files, "guide", raw)
    summary = producer.summarize(plan, rows, (marked, audit))
    provenance = {p: sha256((check.REPO / p).read_bytes()).hexdigest() for p in check.CORE_SOURCES}
    meta = dict(
        producer.DISCLOSURE,
        tag=TAG,
        bank=BANK,
        started="2027-01-01T00:00:01+00:00",
        plan=plan,
        quick=quick,
        source_plan=digest,
        stimuli=stimuli,
        target_s=0 if quick else 905,
        timeout_s=900 if quick else 3000,
        trial_timeout_s=90,
        provenance=provenance,
    )
    files[RUN / "plan.json"] = deepcopy(meta)
    files[RUN / "result.json"] = dict(
        meta,
        stage="result",
        closed=True,
        updated="2027-01-01T00:21:02+00:00",
        elapsed_s=1261,
        rows=rows,
        submitted=len(raw["records"]),
        sessions=links,
        summary=summary,
        machine_checks_ok=producer.machine_checks(summary, audit, quick),
    )
    return files


def test_consistent_short_run_is_not_an_acceptance(monkeypatch, capsys):
    files = package(monkeypatch, faults=True)
    originals = deepcopy(files)
    assert check.main([TAG]) == 0
    printed = capsys.readouterr().out
    assert not any(x in printed for x in (SECRET, TAG, BANK, "session_id", str(RUN)))
    report = json.loads(printed)
    assert report["evidence_consistent"] and report["quick"] and not report["full_schedule"]
    assert report["planned"] == report["submissions"] == 9 and report["full_denominator"] == 150
    assert report["failed"] == report["measurement_gaps"] == 2
    assert report["numeric_thresholds_met"] is None and not report["machine_checks_ok"]
    for mode in check.device.MODES:
        view = report["modes"][mode]
        assert view["failed"] == view["measurement_gaps"] == ["B01"]
        assert view["thresholds"] is None and not view["missing"]
    assert files == originals


def test_complete_rehearsal_is_still_synthetic(monkeypatch):
    package(monkeypatch, quick=False)
    report = check.audit(TAG)
    assert report["evidence_consistent"] and report["all_150_submitted"] and report["full_schedule"]
    assert report["numeric_thresholds_met"] and report["machine_checks_ok"]
    assert report["stimuli_verified"] == 80 and report["current_core_sources_match"]
    assert report["modes"]["headset"]["linked_15min"]
    assert report["modes"]["headset"]["largest_stats_gap_s"] == 909
    assert [m["positive_scores"] for m in report["modes"].values()] == [90, 60]
    assert report["synthetic"] and report["manual_review_required"]
    assert not any(
        report[k]
        for k in ("human_review", "hardware_verified", "export_complete", "process_restart_observable")
    )


def test_numerical_tolerance_and_missing_submission_are_distinct(monkeypatch):
    package(monkeypatch, quick=False, faults=True)
    report = check.audit(TAG)
    assert report["numeric_thresholds_met"] and not report["machine_checks_ok"]
    assert report["all_150_submitted"] and report["failed"] == 2
    package(monkeypatch, quick=False, timeout=True)
    report = check.audit(TAG)
    assert report["evidence_consistent"] and report["full_schedule"]
    assert report["submissions"] == 149 and not report["all_150_submitted"] and report["failed"] == 0
    head = report["modes"]["headset"]
    assert head["timeouts"] == head["missing"] == ["Q01"]
    assert not report["numeric_thresholds_met"] and not report["machine_checks_ok"]


def test_counts_alone_never_establish_15_minutes(monkeypatch):
    package(monkeypatch, quick=False, unobserved=True)
    report = check.audit(TAG)
    assert report["evidence_consistent"] and report["numeric_thresholds_met"]
    assert not report["modes"]["headset"]["linked_15min"] and not report["machine_checks_ok"]


def test_interrupted_marker_rejects_a_completed_claim():
    with pytest.raises(check.Inconsistent, match="interrupted_run"):
        check._trial_names(SimpleNamespace(glob=lambda _: [RUN / "aborted.json", RUN / "result.json"]))


@pytest.mark.parametrize(
    ("source", "change"),
    [
        ("result.json", lambda obj: obj["rows"].reverse()),
        ("result.json", lambda obj: obj["rows"][1].update(key="Q01")),
        ("result.json", lambda obj: obj.update(synthetic=False)),
        ("result.json", lambda obj: obj.update(machine_checks_ok=False)),
        ("result.json", lambda obj: obj.update(updated="2027-01-01T00:00:02+00:00")),
        ("result.json", lambda obj: obj.update(elapsed_s=1)),
        ("result.json", lambda obj: obj["summary"]["speaker"].update(submitted=1)),
        ("result.json", lambda obj: obj["sessions"]["headset"].update(closed=False)),
        ("result.json", lambda obj: obj["sessions"]["speaker"].update(call_number=1)),
        ("plan.json", lambda obj: obj["plan"]["speaker"].append("Q01")),
        ("headset-Q01.json", lambda obj: obj["guide"].update(note=SECRET + "changed")),
        ("raw/guide-synthetic-export.json", lambda obj: obj["records"][0].update(passed=False)),
        ("headset-synthetic-export.json", lambda obj: obj.update(hardware_verified=True)),
        ("guide-synthetic-audit.json", lambda obj: obj.update(export_complete=True)),
        ("headset-stats.json", lambda obj: obj["ready"].update(local=False)),
        ("headset-stats.json", lambda obj: obj["ready"].update(mode="speaker")),
        ("headset-stats.json", lambda obj: obj["samples"][0]["echo"].update(enabled=True)),
        ("headset-stats.json", lambda obj: obj["samples"][0]["rtc"].update(local_only=False)),
        ("headset-stats.json", lambda obj: obj["samples"][1]["rtc"].update(received_frames=1970)),
        ("headset-stats.json", lambda obj: obj["samples"][1]["rtc"].update(lost=False)),
        ("headset-stats.json", lambda obj: obj["samples"][0]["rtc"].update(received_frames=2222)),
        ("headset-stats.json", lambda obj: obj["samples"][0].update(observed=1)),
        ("speaker-stats.json", lambda obj: obj["samples"][1].update(session_id=SECRET + "other")),
        ("speaker-stats.json", lambda obj: obj["samples"][0].update(sequence=500)),
        ("speaker-stats.json", lambda obj: obj.update(cutoff=499)),
    ],
)
def test_inconsistent_evidence_cannot_pass(monkeypatch, source, change):
    files = package(monkeypatch)
    change(files[RUN / source])
    result = check.audit(TAG)
    assert not result["evidence_consistent"] and SECRET not in json.dumps(result)


@pytest.mark.parametrize(
    "change",
    [
        lambda trial: trial["guide"].update(mode="speaker"),
        lambda trial: trial["guide"].update(enabled=False),
        lambda trial: trial["guide"]["injection"].update(key="I01"),
        lambda trial: trial["guide"]["injection"].update(level=0.2),
        lambda trial: trial["guide"]["injection"].update(end=1200),
        lambda trial: trial["guide"]["injection"].update(at=6000, until=6080),
        lambda trial: trial["observation"]["events"][0].update(type="disconnected"),
        lambda trial: trial["observation"]["events"][0].update(session_id=SECRET + "foreign"),
        lambda trial: trial["guide"]["events"][0].update(observed=1002),
        lambda trial: trial.update(physical=True),
    ],
)
def test_rehashed_trial_still_has_to_match(monkeypatch, change):
    files = package(monkeypatch)
    trial = files[RUN / "headset-Q01.json"]
    change(trial)
    files[RUN / "result.json"]["rows"][0]["sha256"] = sha256(encode(trial)).hexdigest()
    assert not check.audit(TAG)["evidence_consistent"]


def test_export_copy_and_previous_call(monkeypatch):
    files = package(monkeypatch)
    raw = files[RUN / "raw" / "guide-synthetic-export.json"]
    raw["records"][0]["render_ms"] += 1
    snapshot(files, "guide", raw)
    assert check.audit(TAG)["issue"] == "prior_export_changed"
    raw["records"][0]["render_ms"] -= 1
    raw["records"][-1]["call_number"] = 1
    snapshot(files, "guide", raw)
    assert check.audit(TAG)["issue"] == "export_audit_mismatch"


def test_changed_or_missing_inputs(monkeypatch):
    files = package(monkeypatch)
    files[SOURCE / "Q01.wav"] = b"changed"
    assert check.audit(TAG)["issue"] == "stimulus_hash"
    files = package(monkeypatch)
    files[SOURCE / "result.json"]["rows"]["P01"]["gap_ms"] += 1
    assert check.audit(TAG)["issue"] == "pause_mismatch"
    files = package(monkeypatch)
    files[RUN / "speaker-Q01.json"] = {}
    assert not check.audit(TAG)["evidence_consistent"]
    files.pop(RUN / "speaker-Q01.json")
    files.pop(RUN / "speaker-E01.json")
    assert not check.audit(TAG)["evidence_consistent"]


@pytest.mark.parametrize("path", ["web/app.js", "aisounds/brain.py", "web/untracked.js"])
def test_source_drift_does_not_rewrite_history(monkeypatch, path):
    files = package(monkeypatch)
    for label in ("plan", "result"):
        files[RUN / (label + ".json")]["provenance"][path] = "0" * 64
    report = check.audit(TAG)
    assert report["evidence_consistent"] and not report["current_core_sources_match"]


def test_malformed_run_is_redacted_and_nonzero(monkeypatch, capsys):
    files = package(monkeypatch)
    files[RUN / "result.json"] = b'{"x":"sensitive-fixture-value","x":1}'
    for arg in (TAG, "../" + SECRET, "//" + SECRET, TAG + "/../../" + SECRET):
        assert check.main([arg]) == 1
        output = capsys.readouterr().out
        assert not json.loads(output)["evidence_consistent"] and SECRET not in output
        assert TAG not in output and BANK not in output
