"""Local CPU speech evidence. The session combines it with partial/final transcripts."""

from __future__ import annotations

import re

import numpy as np
import onnxruntime as ort

from .paths import SILERO

SR = 16000
BLOCK = 512


def samples(b):
    return np.frombuffer(b, dtype="<i2").astype(np.float32) / 32768


class Silero:
    def __init__(self):
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1
        opts.inter_op_num_threads = 1
        self.model = ort.InferenceSession(str(SILERO), opts, providers=["CPUExecutionProvider"])
        self.reset()

    def reset(self):
        self.h = np.zeros((2, 1, 64), dtype=np.float32)
        self.c = np.zeros_like(self.h)
        self.buf = bytearray()
        self.speech = 0.0

    def feed(self, data):
        self.buf.extend(data)
        while len(self.buf) >= BLOCK * 2:
            buf = self.buf[: BLOCK * 2]
            del self.buf[: BLOCK * 2]
            prob, self.h, self.c = self.model.run(
                None, {"x": samples(buf)[None, :], "h": self.h, "c": self.c}
            )
            self.speech = float(prob[0, 0])
        return self.speech


class EndDetector:
    def __init__(self):
        from livekit.local_inference import EOT, EOT_MAX_SAMPLES, EOT_THRESHOLDS

        self.model = EOT()
        self.threshold = float(EOT_THRESHOLDS["zh"])
        self.tail = EOT_MAX_SAMPLES

    def __call__(self, pcm):
        x = np.frombuffer(pcm, dtype="<i2")
        if len(x) < 320:
            return 0.0
        return float(self.model.predict(x[-self.tail :].copy(), turn_samples=len(x)))

    def close(self):
        self.model.close()


def compact(text):
    return re.sub(r"[\s，。！？,.!?、；：…~～]", "", text).lower()


def unfinished(text):
    """Conjunctions and incomplete clauses are cheap evidence against cutting a pause."""
    return bool(
        re.search(
            r"(?:还是|如果|但是|需要|比如|先把|请把|关于|然后|因为|另外|还有|或者|所以|以及|要是|接下来|能不能|我想|帮我|请问|能否|我要|我说|就是|你能|可不可以|第一步|第二步|第三步|的时候|一方面|虽然|并且|除了|等我|想问|接着|能帮我|我想知道|我想问一下)$",
            compact(text),
        )
    )


# Only whole acknowledgements may release a provisional playback hold.
# A correction such as "你继续说之前，先告诉我…" still starts a new turn.
_ACKNOWLEDGEMENT = re.compile(
    r"(?:[嗯恩]+(?:哼|好[的呀啊吧]?|对[的呀啊]?|是的?)?|[呃哦噢唔啊]+|"
    r"对+[的呀啊]?|好+[的呀啊吧嘞]?|是(?:的|啊|呀|的没错)?|行|没错|可以的?|"
    r"我?(?:(?:明白|了解)[了啦]?|知道[了啦])|收到[了啦]?|"
    r"我(?:在听|听着|在听着)呢?|你说|"
    r"(?:[嗯恩]+|好[的啊呀]?|行|可以)?(?:请你?|你)?"
    r"(?:继续[说讲读]?|接着[说讲读]|往下[说讲读])[吧呀]?)"
)


def feedback(text):
    return bool(_ACKNOWLEDGEMENT.fullmatch(compact(text)))


def brief_feedback(text, partial):
    """Use both recognizers only for a short acknowledgement during overlap.

    Do not turn a partial '对' into permission to ignore a correction like '不对'.
    """
    if feedback(text):
        return True
    a, b = compact(text), compact(partial)
    if not a or len(a) > 4 or len(b) < 2 or not feedback(b):
        return False
    if re.search(r"不|没|别|停|等|错|算了|先|换|什么|怎么|听一下", a):
        return False
    return (len(b) == len(a) + 1 and b.endswith(a)) or a in ("我" + b, "嗯" + b, "哦" + b)


def stop_request(text, during_reply=False):
    t = compact(text)
    # Keep homophones and truncated pause requests away from the regular
    # question path. Only a whole, isolated fragment during double talk counts.
    if during_reply and t in {"大住", "打柱", "一等", "一下", "停下吧", "听一下"}:
        return True
    return bool(
        re.fullmatch(
            r"(?:(?:请|先|麻烦|请你|你先))*"
            r"(?:停|停止|停下来?|停一下|停一停|暂停|打住|等等|稍等|稍等下|等下|等一下|等一等|等一?会儿?|取消|"
            r"够了|不用了|就到这里|到此为止|谢谢不用了|(?:你先?)?听我说完?|让我说完|别打断我|安静一下|"
            r"(?:先)?(?:不要|别|不用)(?:继续|(?:再|接着|往下|继续)?(?:说|讲|读|说话)))"
            r"(?:一下|了|吧|谢谢|了谢谢|了好吗)?",
            t,
        )
    )


def corroborated_stop(text, partial, preview):
    """Recover a clipped stop command only while a reply is in progress.

    The streaming model sees more of the consonant in some short utterances.
    Keep the final transcript intact. A complete question or a correction
    always takes precedence over a prefix from the streaming model.
    """
    end = compact(text)
    if (
        not end
        or end in {"先", "请", "我", "不", "别", "是"}
        or len(end) > 4
        or stop_request(end, True)
        or feedback(end)
    ):
        return None
    if re.search("为什么|多少|怎样|哪|谁|什么|几|吗|呢$|不对|不要停|别停|不用停|继续|换|问题|告诉", end):
        return None
    for label, phrase in (("stream", partial), ("preview", preview)):
        full = compact(phrase)
        if len(full) < 2 or not stop_request(full):
            continue
        # A lone stray syllable may precede the command when far-end
        # speech bleeds into the beginning of a short interruption.
        if (
            len(full) >= 3
            and len(end) == len(full) + 1
            and end.endswith(full)
            and end[0] not in "不没别免勿未非莫忌谁怎几"
        ):
            return label
        # Only a whole command can explain a shorter final suffix.
        if len(end) < len(full) and (full.endswith(end) or full.startswith(end)):
            return label
        if (
            len(end) >= 2
            and full.endswith(end[-1])
            and end.startswith(("请", "先"))
            and len(end) <= len(full)
        ):
            return label
    return None


def uncertain_syllable(text, partial, preview, speech_ms):
    """A fleeting, disputed syllable in speaker mode may be a residual echo."""
    word = compact(text)
    if len(word) != 1 or speech_ms >= 150 or feedback(word) or stop_request(word, True):
        return False
    other = compact(partial)
    return bool(other and other != word and compact(preview) != word)


def endpoint_ms(text, score, during_reply=False):
    """Minimum silence. Use a longer hold for likely mid-clause pauses."""
    if unfinished(text):
        return 1100
    t = compact(text)
    if (
        stop_request(t, during_reply)
        or feedback(t)
        or t in ("你好", "再见", "谢谢", "您好", "早安", "晚安")
    ):
        return 300
    # A two-character noun phrase is often just the subject preceding a hesitation.
    if len(t) <= 2:
        return 360 if score >= 0.81 else 850
    if re.search(
        r"(吗|呢|么|几|多少|怎么样|是谁|什么|哪里|哪儿|怎么做|几点|对不对|好不好|行不行|可不可以|如何|怎样|多大|多久|多远|几个|几天|几种|几岁|几月|几号|几分|什么颜色|什么形状|有多长|有多高)$",
        t,
    ):
        return 225
    if len(t) >= 4 and re.search(
        r"谁|哪[个边方里种只条本座位天一]|多少|为什么|怎么|什么|如何|几[点次分钟个张年上下时种条只本天个月]",
        t,
    ):
        return 270
    if (
        re.match(
            r"(请|能否|帮我|介绍一下|说一下|讲一|算一|我想知道|给我|用一|用两|什么是|为什么|怎样|怎么|如何|哪|谁|你能|你会)",
            t,
        )
        and len(t) >= 5
    ):
        return 340
    return 240 if score >= 0.81 else 850
