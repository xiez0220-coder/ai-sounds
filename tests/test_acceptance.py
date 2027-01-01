"""No speakers or browser. Run python -m pytest tests/test_acceptance.py."""

import json
from hashlib import sha256
from unittest.mock import Mock

import pytest

from tools import acceptance


def menu(monkeypatch, choices):
    answers = iter(choices)
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    play, launch = Mock(), Mock()
    monkeypatch.setattr(acceptance, "listen", play)
    monkeypatch.setattr(acceptance.subprocess, "run", launch)
    monkeypatch.setattr(acceptance, "check_samples", Mock(return_value=8))
    assert acceptance.menu() == 0
    return play, launch


@pytest.mark.parametrize("answer", ["", "q", "Q", "4", "&", "3", "1 & 2"])
def test_no_audio_on_entry_or_status(answer, monkeypatch):
    play, launch = menu(monkeypatch, [answer, "", "q"])
    play.assert_not_called()
    launch.assert_not_called()


def test_separate_actions(monkeypatch):
    play, launch = menu(monkeypatch, ["1", "q"])
    play.assert_not_called()
    assert launch.call_args.args[0][1:] == ["-m", "aisounds.launch", "--phase", "2"]
    play, launch = menu(monkeypatch, ["2", "q"])
    play.assert_called_once_with(acceptance.CHECKS / acceptance.RUN)
    launch.assert_not_called()


def test_verify_blind_clips_before_listening(tmp_path):
    folder = tmp_path / acceptance.RUN
    samples = folder / "blind"
    samples.mkdir(parents=True)
    hashes = {}
    for k in acceptance.CODES:
        (samples / f"{k}.wav").write_bytes(k.encode())
        hashes[k] = {"sha256": sha256(k.encode()).hexdigest()}
    (folder / "reveal.json").write_text(json.dumps(hashes))
    assert acceptance.check_samples(folder) == 0
    (samples / "Q02.wav").write_bytes(b"changed")
    with pytest.raises(ValueError):
        acceptance.check_samples(folder)


@pytest.mark.parametrize("data", [{}, {"schema": 2, "synthetic": True, "records": []}])
def test_private_fields_do_not_leak(data, tmp_path, capsys):
    name = tmp_path / "secret-name.json"
    name.write_text(json.dumps({**data, "token": "secret"}))
    acceptance.display('"' + str(name) + '"')
    output = capsys.readouterr().out
    assert "secret" not in output
    assert "无法识别" in output or "模拟导出" in output
