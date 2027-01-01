import asyncio

import pytest

from aisounds.brain import Timeline, feed_tokens
from aisounds.jobs import Ledger, check_project
from aisounds.rtc import FRAME, MUTE, Playout, local_offer
from aisounds.security import Access, Problem
from aisounds.turns import brief_feedback, endpoint_ms, feedback, stop_request, unfinished


async def test_jobs_cancel_timeout_duplicate_late_disconnect():
    events = []
    started = asyncio.Event()
    release = asyncio.Event()
    turn = 7

    async def slow(cb):
        cb(20)
        started.set()
        await release.wait()
        return "finished"

    async def ignores_cancel(cb):
        try:
            await asyncio.sleep(1)
        except asyncio.CancelledError:
            return "late"

    async def offline(cb):
        raise ConnectionError()

    ledger = Ledger(
        "old",
        lambda: turn,
        lambda k, **v: events.append(v),
        {"slow": slow, "uncooperative": ignores_cancel, "offline": offline},
    )
    j = ledger.submit("a", "slow")
    await started.wait()
    assert ledger.submit("a", "slow") is j
    with pytest.raises(Problem):
        ledger.submit("b", "slow")
    with pytest.raises(Problem):
        ledger.submit("a", "offline")
    with pytest.raises(Problem):
        ledger.submit("root", "shell")
    turn += 1
    release.set()
    await j.task
    assert events[-1]["history_only"] and events[-1]["source_turn"] == 7
    assert j.state == "completed" and j.progress == 100
    ledger.update(j, "running", 50)
    assert j.state == "completed"
    t = ledger.submit("b", "uncooperative", 0.035)
    await t.task
    assert t.state == "timeout" and t.detail != "late"
    c = ledger.submit("c", "uncooperative")
    await asyncio.sleep(0.03)
    ledger.cancel("c")
    await c.task
    assert c.state == "cancelled" and c.detail != "late"
    f = ledger.submit("d", "offline")
    await f.task
    assert f.state == "failed"
    ledger.submit("e", "uncooperative")
    await asyncio.sleep(0.03)
    before = len(events)
    await ledger.close()
    assert len(events) == before
    new = Ledger("new", lambda: 0, lambda *a, **k: None)
    with pytest.raises(Problem):
        new.get("a")
    assert "27" in await check_project(lambda x: None)
    await new.close()


def test_audio_generation():
    p = Playout()
    a = p.begin()
    assert p.take() == MUTE
    wave = b"\xa1\x13" * (FRAME * 4)
    p.feed(a, wave)
    assert p.take() == wave[:FRAME]
    p.hold = True
    assert p.take() == MUTE
    assert len(p.pcm) == FRAME * 7
    p.clear()
    assert not p.feed(a, wave)
    assert p.take() == MUTE
    b = p.begin()
    p.feed(b, wave[:240])
    assert p.take() == MUTE
    p.finish(b)
    assert p.take()[:240] == wave[:240] and p.finished.is_set()


def test_control_filters():
    assert brief_feedback("我可以", "可以")
    assert brief_feedback("到", "收到")
    assert brief_feedback("接着说", "你接着说")
    assert brief_feedback("嗯，好", "")
    assert not brief_feedback("没听到", "收到")
    assert not brief_feedback("别继续", "继续")
    assert not brief_feedback("不对", "对")
    assert not brief_feedback("好像不对", "好")
    assert not brief_feedback("我可以说话了吗", "可以")
    for t in ["先听我说完", "不用了，谢谢。", "别说话了", "等会儿"]:
        assert stop_request(t)
    for t in ["大住", "一下", "一等"]:
        assert not stop_request(t)
        assert stop_request(t, during_reply=True)
    for t in ["我想看一下", "等一分钟之后会怎样", "打住之后请告诉我今天几号", "请停下音乐再回答我"]:
        assert not stop_request(t, during_reply=True)
    assert unfinished("请先把")
    assert feedback("嗯嗯。")
    assert not feedback("不对，请停一下")
    assert endpoint_ms("今天星期几？", 0.1) < 300
    assert endpoint_ms("我想知道", 0.99) >= 1000
    assert endpoint_ms("我已经记住了", 0.60) >= 800
    with pytest.raises(ValueError):
        local_offer("m=video 0\n")
    s = "m=audio 9 RTP/SAVPF 111\r\na=sendrecv\r\na=rtpmap:111 opus/48000/2\r\na=candidate:1 1 udp 1 203.0.113.2 9 typ host\r\n"
    assert "candidate" not in local_offer(s)


@pytest.mark.parametrize("prefix", ["清晨", "一周", "天空", "一年", "地球"])
def test_short_subject_waits_for_verb(prefix):
    assert endpoint_ms(prefix, 0.35) >= 800


@pytest.mark.parametrize("sentence", ["你喜欢什么花", "地铁往哪边开", "一天有多少小时", "饼干怎么做"])
def test_complete_questions_use_short_wait(sentence):
    assert endpoint_ms(sentence, 0.2) <= 300


@pytest.mark.parametrize("stop", ["停一下", "请别继续", "不要讲了", "麻烦请你停一下", "等一等"])
def test_stop_phrases(stop):
    assert stop_request(stop)
    assert not stop_request(stop + "，我想换个问题")
    assert endpoint_ms(stop, 0.1) <= 300


async def test_incremental():
    class Socket:
        def __init__(self):
            self.fragments = []

        async def send_json(self, part):
            self.fragments.append(part)

    sock = Socket()

    async def push(s):
        pass

    async def tokens():
        yield "先说一件重要的事，"
        assert sock.fragments and sock.fragments[0]["type"] == "flush"
        yield "这份文档"
        yield "已经保存好了。"

    answer, n = await feed_tokens(sock, tokens(), Timeline(0), push)
    assert answer == "先说一件重要的事，这份文档已经保存好了。" and n == 3
    assert sock.fragments[-1]["type"] == "end"
    assert "已经保存好了" in "".join(x.get("text", "") for x in sock.fragments)


def test_ephemeral_keys(tmp_path, monkeypatch):
    from aisounds import security

    monkeypatch.setattr(security, "CONFIG", tmp_path)
    access = Access()
    assert len(set(access.keys.values())) == 3
    code = access.invite()
    one = access.exchange(code)
    assert one in access.sessions
    with pytest.raises(Problem):
        access.exchange(code)
    access.sessions[one] = 0
    access.clean()
    assert not access.sessions
    assert not access.owners
