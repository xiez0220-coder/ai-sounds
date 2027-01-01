"""Local CPU recognition. Online Zipformer partials and SenseVoice final pass."""

from __future__ import annotations

from .paths import SENSE, ZIPFORMER


def _part(folder, pattern):
    matches = list(folder.glob(pattern))
    if len(matches) != 1:
        raise FileNotFoundError(f"找不到唯一文件 {folder / pattern}")
    return str(matches[0])


def focus_onset(x, context_ms=100):
    """Remove redundant quiet pre-roll before decoding, without changing the VAD.

    Keep at least 60 ms before the first non-quiet frame, including any
    breath or unvoiced onset, plus fixed left context. Do not try to strip
    background sound, splice internal pauses, or amplify the voice.
    """
    import numpy as np

    if type(context_ms) is not int or not 60 <= context_ms <= 1000:
        raise ValueError("invalid acoustic context")
    length = min(len(x) // 160, 70) * 160
    if not length:
        return x, 1920
    windows = x[:length].reshape(-1, 160)
    rms = np.sqrt(np.mean(windows * windows, axis=1))
    active = np.flatnonzero(rms > min(0.0015, max(0.0006, float(rms.max()) * 0.012)))
    if not active.size:
        return x, 1920
    start = int(active[0])
    trim = max(0, start - 6)
    return x[trim * 160 :], context_ms * 16 - min(6, start) * 160


class FinalRecognizer:
    @classmethod
    def for_dialogue(cls):
        # Fixed after comparing clipped onsets on two voices. Only the
        # offline decoder receives padding. The live VAD clock is unchanged.
        return cls(focus=True, context_ms=740)

    def __init__(self, threads=4, *, focus=False, context_ms=100):
        import sherpa_onnx

        self.focus = focus
        self.context_ms = context_ms
        self.engine = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=_part(SENSE, "model.int8.onnx"),
            tokens=_part(SENSE, "tokens.txt"),
            num_threads=threads,
            language="auto",
            use_itn=True,
            provider="cpu",
        )

    def __call__(self, x):
        import numpy as np

        if len(x) < 1600:
            return ""
        stream = self.engine.create_stream()
        # Retain boundary phonemes even on clips that start immediately on speech.
        source = np.ascontiguousarray(x, dtype=np.float32)
        source, before = focus_onset(source, self.context_ms) if self.focus else (source, 1920)
        stream.accept_waveform(16000, np.pad(source, (before, 2400)))
        self.engine.decode_stream(stream)
        return stream.result.text.strip()


class PartialRecognizer:
    def __init__(self):
        import sherpa_onnx

        self.engine = sherpa_onnx.OnlineRecognizer.from_transducer(
            tokens=_part(ZIPFORMER, "tokens.txt"),
            encoder=_part(ZIPFORMER, "encoder*.onnx"),
            decoder=_part(ZIPFORMER, "decoder*.onnx"),
            joiner=_part(ZIPFORMER, "joiner*.onnx"),
            num_threads=2,
            provider="cpu",
            enable_endpoint_detection=False,
        )

    def stream(self):
        return self.engine.create_stream()

    def feed(self, stream, x, final=False):
        stream.accept_waveform(16000, x)
        if final:
            stream.input_finished()
        while self.engine.is_ready(stream):
            self.engine.decode_stream(stream)
        return self.engine.get_result(stream).strip()
