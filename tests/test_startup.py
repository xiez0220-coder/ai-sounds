"""Run python -B -m pytest -q -p no:cacheprovider tests/test_startup.py.

Expect all cases to pass with no services, models, or output files. Use the
desktop checks in docs/10-run.md separately to verify a real installation.
"""

import asyncio
import os
import subprocess
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest

from aisounds import engines, launch, server

PORT = 17860


def marker(phase=2, pid=73):
    return {
        "pid": pid,
        "created": 128.0,
        "port": PORT,
        "phase": phase,
        "instance": f"{pid:028x}",
        "idle": 180,
    }


def child():
    proc = Mock(spec=["pid", "job", "returncode", "poll", "terminate", "kill", "wait"])
    proc.pid = 73
    proc.poll.return_value = None
    proc.wait.return_value = 0
    return proc


@pytest.fixture
def desktop(monkeypatch):
    """Model desktop control flow. Even the local HTTP client is a test double."""
    hooks = Mock()
    for name in ("verify_roots", "verify_port_owner", "headers", "state", "stop_server", "detached"):
        monkeypatch.setattr(launch, name, getattr(hooks, name))
    hooks.detached.return_value = child()
    hooks.headers.return_value = {"Authorization": "Bearer test"}
    client = MagicMock()
    monkeypatch.setattr(launch.aiohttp, "ClientSession", client)
    hooks.http = http = MagicMock()
    client.return_value.__aenter__.return_value = http
    health = http.get.return_value.__aenter__.return_value
    invite = http.post.return_value.__aenter__.return_value
    health.status = invite.status = 200
    health.json = AsyncMock(return_value={"phase": 2})
    invite.json = AsyncMock(return_value={"code": "fake"})
    monkeypatch.setattr(launch.asyncio, "sleep", AsyncMock())
    return hooks


def test_same_phase_reuses_existing_process_and_issues_new_invite(desktop):
    desktop.state.return_value = marker()
    url, code, info = asyncio.run(launch.ensure(2, PORT))
    assert (url, code, info) == (f"http://127.0.0.1:{PORT}", "fake", marker())
    desktop.verify_port_owner.assert_called_once_with(info["pid"], [PORT])
    desktop.detached.assert_not_called()
    desktop.stop_server.assert_not_called()
    for request in (desktop.http.get, desktop.http.post):
        assert request.call_args.kwargs["allow_redirects"] is False


def test_no_token_request_when_port_ownership_is_unverified(desktop):
    desktop.state.return_value = marker()
    desktop.verify_port_owner.side_effect = RuntimeError("another process")
    with pytest.raises(RuntimeError):
        asyncio.run(launch.ensure(2, PORT))
    desktop.headers.assert_not_called()
    desktop.http.get.assert_not_called()
    desktop.http.post.assert_not_called()
    desktop.stop_server.assert_not_called()


@pytest.mark.parametrize(("status", "phase"), [(302, 2), (200, 1)])
def test_wrong_gateway_response_never_grants_an_invite(desktop, status, phase):
    desktop.state.return_value = marker()
    health = desktop.http.get.return_value.__aenter__.return_value
    health.status = status
    health.json.return_value = {"phase": phase}
    with pytest.raises(RuntimeError):
        asyncio.run(launch.ensure(2, PORT))
    desktop.http.post.assert_not_called()
    desktop.stop_server.assert_not_called()


def test_phase_one_waits_for_phase_two_to_stop(desktop):
    desktop.state.side_effect = [marker(pid=50), None, marker(phase=1)]
    desktop.http.get.return_value.__aenter__.return_value.json.return_value = {"phase": 1}
    _, _, info = asyncio.run(launch.ensure(1, PORT))
    assert info == marker(phase=1)
    relevant = [c[0] for c in desktop.mock_calls if c[0] in ("stop_server", "detached")]
    assert relevant == ["stop_server", "detached"]
    desktop.stop_server.assert_called_once_with(PORT)
    desktop.detached.assert_called_once_with(1, PORT)


def test_fallback_does_not_spawn_a_second_server_on_shutdown_timeout(desktop):
    desktop.state.return_value = marker()
    desktop.stop_server.side_effect = TimeoutError
    with pytest.raises(TimeoutError):
        asyncio.run(launch.ensure(1, PORT))
    desktop.detached.assert_not_called()
    desktop.http.post.assert_not_called()


def test_simultaneous_double_click_can_reuse_winner_after_bind_race(desktop):
    # The other launcher has bound the port but has yet to publish its marker.
    desktop.state.side_effect = [None, None, marker(pid=92)]
    desktop.detached.return_value.poll.return_value = 1
    _, _, info = asyncio.run(launch.ensure(2, PORT))
    assert info["pid"] == 92
    desktop.verify_port_owner.assert_called_once_with(92, [PORT])
    desktop.stop_server.assert_not_called()


def test_windows_venv_redirector_pid_need_not_match_server_pid(desktop):
    desktop.state.side_effect = [None, marker(pid=108)]
    _, _, info = asyncio.run(launch.ensure(2, PORT))
    assert info["pid"] == 108
    desktop.detached.return_value.terminate.assert_not_called()


def test_startup_timeout_reaps_only_the_unready_child(desktop, monkeypatch):
    desktop.state.return_value = None
    monkeypatch.setattr(launch, "perf_counter", Mock(side_effect=range(0, 10000, 10)))
    with pytest.raises((RuntimeError, TimeoutError)):
        asyncio.run(launch.ensure(2, PORT))
    pending = desktop.detached.return_value
    assert pending.terminate.called or pending.kill.called
    assert pending.wait.called
    desktop.stop_server.assert_not_called()
    desktop.http.post.assert_not_called()


def test_detached_process_keeps_custom_roots_and_omits_unrelated_credentials(monkeypatch):
    monkeypatch.setattr(launch, "LOGS", MagicMock())
    roots = {"AI_SOUNDS_PRIVATE": "D:/Private Test", "AI_SOUNDS_RUNTIME": "D:/Runtime Test"}
    with (
        patch.dict(os.environ, {**roots, "NOT_FOR_CHILD": "test", "HTTP_PROXY": "test"}, clear=True),
        patch.object(launch.subprocess, "Popen") as popen,
    ):
        launch.detached(1, PORT)
    args, kwargs = popen.call_args
    env = kwargs["env"]
    assert env.items() >= roots.items()
    assert "NOT_FOR_CHILD" not in env and "HTTP_PROXY" not in env
    assert env["NO_PROXY"] == "*"
    assert kwargs["cwd"] == launch.REPO
    assert args[0][-4:] == ["--phase", "1", "--port", str(PORT)]


@pytest.fixture
def recorded_process(monkeypatch):
    process = Mock()
    process.return_value.is_running.return_value = True
    process.return_value.create_time.return_value = marker()["created"]
    monkeypatch.setattr(server.psutil, "Process", process)
    return process


def test_live_gateway_matches_only_its_recorded_port_and_process(monkeypatch, recorded_process):
    info = marker()
    monkeypatch.setattr(server, "load_json", lambda _: info)
    assert server.state(PORT) == info
    assert server.state(PORT + 1) is None
    recorded_process.return_value.create_time.return_value = info["created"] + 10
    assert server.state(PORT) is None


@pytest.mark.parametrize(
    "info",
    [
        None,
        [],
        {},
        dict(marker(), port=str(PORT)),
        dict(marker(), phase=3),
        dict(marker(), pid=True),
        dict(marker(), pid=-1),
        dict(marker(), instance=None),
        dict(marker(), instance="x" * 27),
        dict(marker(), instance="x" * 27 + "/"),
        dict(marker(), instance="\u6d4b" * 28),
        dict(marker(), created=None),
    ],
)
def test_malformed_marker_cannot_authorize_shutdown(monkeypatch, recorded_process, info):
    config = MagicMock()
    monkeypatch.setattr(server, "CONFIG", config)
    monkeypatch.setattr(server, "load_json", lambda _: info)
    assert server.state(PORT) is None
    server.stop_server(PORT)
    config.__truediv__.return_value.touch.assert_not_called()


def test_stop_only_signals_original_instance_when_replaced(monkeypatch):
    config = MagicMock()
    monkeypatch.setattr(server, "CONFIG", config)
    monkeypatch.setattr(server, "state", Mock(side_effect=[marker(), marker(pid=99)]))
    server.stop_server(PORT)
    config.__truediv__.assert_called_once_with(marker()["instance"] + ".stop")
    config.__truediv__.return_value.touch.assert_called_once()


def test_broken_instance_id_cannot_write_stop_flag(monkeypatch):
    config = MagicMock()
    monkeypatch.setattr(server, "CONFIG", config)
    monkeypatch.setattr(server, "state", lambda _: dict(marker(), instance="../wrong"))
    with pytest.raises(RuntimeError):
        server.stop_server(PORT)
    config.__truediv__.assert_not_called()


def test_invalid_breeze_health_releases_job_and_staged_voice(monkeypatch):
    engine = engines.Engine("tts")
    pending = child()
    job, stage = pending.job, Mock(name="voice_stage")

    def prepare():
        engine.stage = stage
        return ["fake"]

    engine.args = prepare
    monkeypatch.setattr(engines, "free_ports", lambda n: [19200, 19201])
    monkeypatch.setattr(engines, "spawn", lambda *args, **kwargs: pending)
    http = MagicMock()
    response = http.get.return_value.__aenter__.return_value
    response.status = 200
    response.json = AsyncMock(return_value={"status": "ok", "ws_port": 19201, "sample_rate": 16000})
    with pytest.raises(RuntimeError):
        asyncio.run(engine.start(http))
    assert not engine.running and engine.proc is None
    pending.terminate.assert_called_once()
    job.Close.assert_called_once()
    stage.cleanup.assert_called_once()


def test_idle_model_stays_loaded_while_busy_then_releases_once(monkeypatch):
    clock = Mock()
    monkeypatch.setattr(engines, "time", clock)
    engine = engines.Engine("tts")
    proc = engine.proc = child()
    job = proc.job
    engine.ready = True
    engine.last_use = 1

    async def exercise():
        clock.monotonic.return_value = 180
        assert not await engine.idle()
        engine.busy = 1
        clock.monotonic.return_value = 181
        assert not await engine.idle()
        proc.terminate.assert_not_called()
        engine.busy = 0
        assert await engine.idle()
        assert engine.state_name == "unloaded"
        assert not await engine.idle()
        await engine.stop()

    asyncio.run(exercise())
    job.Close.assert_called_once()
    proc.terminate.assert_called_once()


def test_unresponsive_model_is_reaped_after_grace_period():
    proc = child()
    job = proc.job
    proc.wait.side_effect = [subprocess.TimeoutExpired("fake", 5), 0]
    asyncio.run(engines.terminate(proc))
    proc.terminate.assert_called_once()
    proc.kill.assert_called_once()
    assert proc.wait.call_count == 2
    job.Close.assert_called_once()


def test_cancelled_shutdown_releases_windows_job_and_private_key():
    engine = engines.Engine("llm")
    proc = engine.proc = child()
    job, key = proc.job, Mock()
    engine.ready, engine.key, engine.keyfile = True, "temporary", key
    proc.wait.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(engine.stop())
    job.Close.assert_called_once()
    key.unlink.assert_called_once_with(missing_ok=True)
    assert engine.key is None and not engine.ready and not engine.releasing
