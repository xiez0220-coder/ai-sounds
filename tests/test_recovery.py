"""Cancel cold starts and fault endpoint decisions. Run python -m pytest tests/test_recovery.py."""

import asyncio
from threading import Event
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from aisounds import dialogue
from aisounds.listening import Listener, Utterance


def service():
    return dialogue.Front(SimpleNamespace(idle=10, tag="cold"))


async def cancelled_load(monkeypatch, fails=False):
    front = service()
    started = asyncio.Event()
    finish = Event()
    loop = asyncio.get_running_loop()
    model = Mock()

    def warm():
        loop.call_soon_threadsafe(started.set)
        if not finish.wait(4):
            raise TimeoutError
        if fails:
            raise RuntimeError("failed warmup")

    model.warm.side_effect = warm
    monkeypatch.setattr(dialogue, "LocalSpeech", lambda: model)
    waiter = asyncio.create_task(front.speech())
    try:
        await asyncio.wait_for(started.wait(), 3)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        assert front.models is None and not front.model_task.done()
        await front.idle()
        model.turn.close.assert_not_called()
    finally:
        finish.set()
    done, pending = await asyncio.wait([front.model_task], timeout=3)
    assert done and not pending
    return front, model


@pytest.mark.parametrize("fails", [False, True])
async def test_hangup_during_load_and_idle(monkeypatch, fails):
    front, model = await cancelled_load(monkeypatch, fails)
    await front.idle()
    await front.idle()
    await front.close()
    assert front.models is None and front.model_task is None
    model.turn.close.assert_called_once()


async def test_rejoin_and_later_release(monkeypatch):
    front, model = await cancelled_load(monkeypatch)
    front.llm.last_use = dialogue.monotonic()
    await front.idle()
    assert await front.speech() is model
    front.llm.last_use -= 30
    front.gateway.idle = 0
    await front.idle()
    model.turn.close.assert_not_called()
    front.gateway.idle = 10
    await front.idle()
    assert front.models is None and front.model_task is None
    model.turn.close.assert_called_once()
    model.warm.assert_called_once()


@pytest.mark.parametrize("failed", ["recognize", "predict"])
@pytest.mark.parametrize("state", ["current", "new_revision", "new_turn", "closed"])
async def test_failed_decision_never_keeps_hold_or_affects_next_turn(failed, state):
    session = Mock()
    model = Mock()
    model.predict = AsyncMock(return_value=0.5)
    model.recognize = AsyncMock(return_value="一段话")
    getattr(model, failed).side_effect = RuntimeError("model failed")
    source = Listener(session, model, "headset")
    seg = Utterance(0, bytearray(), None, holding=True, partial_text="一段", overlap=True, evaluated=0)
    source.segment = seg
    if state == "current":
        with pytest.raises(RuntimeError):
            await source.finalize(seg, 0, b"")
        session.resume.assert_called_once_with(seg, "recognition_failed", "")
        assert source.segment is None
    else:
        if state == "new_revision":
            seg.revision = 1
        elif state == "new_turn":
            source.segment = Utterance(1, bytearray(), None, holding=True)
        else:
            await source.close()
        old = source.segment
        await source.finalize(seg, 0, b"")
        assert source.segment is old
        session.resume.assert_not_called()
    session.heard.assert_not_called()
    session.interrupt.assert_not_called()
