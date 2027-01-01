"""Controlled overlap tests without model loading. Run python -m pytest tests/test_overlap.py."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from aisounds.listening import Listener, Utterance
from aisounds.turns import corroborated_stop, uncertain_syllable


@pytest.mark.parametrize(
    ("final", "online"), [("住", "打住"), ("请止", "停止"), ("一停", "停一停"), ("稍", "稍等一下")]
)
def test_stop_needs_specific_language(final, online):
    assert corroborated_stop(final, online, "") == "stream"
    assert corroborated_stop(final, "", online) == "preview"


@pytest.mark.parametrize(
    ("final", "partial"),
    [
        ("请", "请停下"),
        ("不", "不用了"),
        ("别停", "停"),
        ("不要停", "停一下"),
        ("会停吗", "等一下"),
        ("说完了", "介绍完了"),
        ("打住之后请说下去", "打住"),
        ("停在哪里", "停"),
        ("继续", "停止"),
        ("怎么打住", "打住"),
        ("", "停一下"),
        ("没有", "等我一下"),
        ("讲一讲", "等一等"),
        ("好", "稍等一下"),
    ],
)
def test_non_command_or_contradiction_not_overridden(final, partial):
    assert corroborated_stop(final, partial, partial) is None


def listener(mode="speaker"):
    return Listener(Mock(), SimpleNamespace(vad=Mock()), mode)


def commit(source, word, partial, overlap=True, duration=0.12, echo=True):
    source.echo.live = 12 if echo else 0
    clip = Utterance(
        start=3,
        data=bytearray(),
        stream=object(),
        overlap=overlap,
        last_voice=3 + duration,
        partial_text=partial,
        holding=overlap,
        voice_frames=5,
        vad_frames=4,
    )
    source.segment = clip
    source.commit(clip, word, "endpoint")
    assert source.segment is None
    return source.session


def test_weak_echo_needs_multiple_conditions():
    assert corroborated_stop("子停一停", "停一停", "") == "stream"
    assert not corroborated_stop("不停一停", "停一停", "")
    assert not corroborated_stop("别停一下", "停一下", "")
    assert uncertain_syllable("一", "约", "", 99)
    for x in (
        ("一", "一", "", 99),
        ("一", "约", "一", 98),
        ("三", "约", "", 170),
        ("五", "", "", 80),
        ("停", "田", "", 99),
        ("好", "比", "", 100),
        ("一会", "杯", "", 120),
    ):
        assert not uncertain_syllable(*x)
    s = commit(listener(), "一", "约")
    s.resume.assert_called_once()
    assert s.resume.call_args.args[1] == "uncertain_overlap"
    s.heard.assert_not_called()
    s.interrupt.assert_not_called()


@pytest.mark.parametrize(
    ("mode", "overlap", "echo", "ms", "word", "partial"),
    [
        ("headset", True, True, 90, "一", "约"),
        ("speaker", False, True, 80, "一", "约"),
        ("speaker", True, False, 80, "一", "约"),
        ("speaker", True, True, 165, "三", "散"),
        ("speaker", True, True, 90, "好了吗", "好"),
        ("speaker", True, True, 90, "停", "田"),
    ],
)
def test_overlapping_input_is_preserved(mode, overlap, echo, ms, word, partial):
    s = commit(listener(mode), word, partial, overlap, ms / 1000, echo)
    s.resume.assert_not_called()
    s.heard.assert_called_once()
    assert s.heard.call_args.args[0] == word


def test_evidence_preserves_transcript_and_has_no_effect_outside_overlap():
    for overlap in (True, False):
        s = commit(listener(), "住", "打住", overlap)
        t, _, metrics = s.heard.call_args.args
        assert t == "住"
        assert metrics["stop_evidence"] == ("stream" if overlap else None)
        assert "打住" not in repr(metrics)


@pytest.mark.parametrize("overlap", [True, False])
async def test_polite_followup_does_not_open_a_second_answer(overlap):
    source = listener()
    source.model.recognize = AsyncMock(side_effect=["不用了", "不用了，谢谢"])
    source.model.predict = AsyncMock(return_value=0.43)
    s = Utterance(
        start=2,
        data=bytearray(),
        stream=object(),
        overlap=overlap,
        last_voice=2.42,
        silence=340,
        holding=overlap,
    )
    source.segment = s
    await source.finalize(s, 0, b"")
    if not overlap:
        assert s.wait == 300
        source.session.heard.assert_called_once()
        return
    source.session.interrupt.assert_called_once()
    source.session.heard.assert_not_called()
    assert s.wait == 680 and s.confirmed and source.segment is s
    s.revision = 1
    s.last_voice += 0.65
    await source.finalize(s, 1, b"")
    source.session.interrupt.assert_called_once()
    source.session.heard.assert_called_once()
    assert source.session.heard.call_args.args[0] == "不用了，谢谢"


async def test_delayed_decision_cannot_interrupt_a_new_turn():
    source = listener()
    source.model.recognize = AsyncMock(return_value="打住")
    source.model.predict = AsyncMock(return_value=0.43)
    s = Utterance(
        start=2,
        data=bytearray(),
        stream=object(),
        overlap=True,
        last_voice=2.42,
        silence=580,
        holding=True,
        revision=1,
    )
    source.segment = s
    await source.finalize(s, 0, b"")
    assert source.segment is s and not s.stop_pending
    source.session.heard.assert_not_called()
    source.session.interrupt.assert_not_called()


@pytest.mark.parametrize(
    "phrase",
    [
        "嗯哼",
        "嗯嗯，好的",
        "嗯，对",
        "请接着讲",
        "你继续说吧",
        "好，你接着说",
        "请你继续",
        "往下读",
        "我在听呢",
        "我听着呢",
        "我明白了",
        "知道啦",
    ],
)
def test_natural_acknowledgements_resume_only_in_overlap(phrase):
    from aisounds.turns import feedback, stop_request

    assert feedback(phrase) and not stop_request(phrase, True)
    session = commit(listener("headset"), phrase, "")
    session.resume.assert_called_once()
    session.heard.assert_not_called()
    idle = commit(listener("headset"), phrase, "", overlap=False)
    idle.heard.assert_called_once()


@pytest.mark.parametrize(
    "phrase",
    [
        "请你先停下来",
        "等一会",
        "请等一会儿",
        "安静一下",
        "你先听我说",
        "听我说完",
        "别接着讲了",
        "不用再读了",
        "先不要继续讲了",
        "请不要再说话",
    ],
)
def test_natural_stops_must_be_complete(phrase):
    from aisounds.turns import feedback, stop_request

    assert stop_request(phrase, True) and not feedback(phrase)
    assert not stop_request(phrase + "，现在告诉我答案", True)


@pytest.mark.parametrize(
    "phrase",
    [
        "文",
        "我我伦",
        "好像不对",
        "我有个问题",
        "能不能继续说",
        "好，先暂停一会再讲",
        "你继续说之前，先告诉我一加一等于几",
        "请继续说第二点",
        "我明白了，但我想知道几点",
        "等一下我想问个问题",
        "请听我说这个句子",
        "别继续说了，今天星期几",
        "这个字读什么",
        "能安静一下吗",
        "等一会儿会怎么样",
    ],
)
def test_lexical_corrections_survive_partial_acknowledgement(phrase):
    from aisounds.turns import brief_feedback, stop_request

    assert not brief_feedback(phrase, "嗯")
    assert not stop_request(phrase, True)
