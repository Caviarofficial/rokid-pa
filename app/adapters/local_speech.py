"""Local Chinese ASR; no LLM rewriting or automatic business actions."""
from array import array
from functools import lru_cache
import io
import os
from pathlib import Path
import re
import sys
import threading
import wave

from app.domain.audio import validate

_lock = threading.Lock()
_models = {}


def decode_pcm(data):
    """Decode validated integer PCM into normalized mono float samples."""
    with wave.open(io.BytesIO(data), "rb") as clip:
        rate, width, channels = clip.getframerate(), clip.getsampwidth(), clip.getnchannels()
        raw = clip.readframes(clip.getnframes())
    if width == 1:
        samples = array("f", ((v - 128) / 128 for v in raw))
    elif width in (2, 4):
        integers = array("h" if width == 2 else "i")
        integers.frombytes(raw)
        if sys.byteorder != "little":
            integers.byteswap()
        scale = 32768 if width == 2 else 2147483648
        samples = array("f", (v / scale for v in integers))
    else:
        samples = array("f", (int.from_bytes(raw[i:i + 3], "little", signed=True) / 8388608
                               for i in range(0, len(raw), 3)))
    if channels == 2:
        samples = array("f", ((samples[i] + samples[i + 1]) / 2 for i in range(0, len(samples), 2)))
    return rate, samples


@lru_cache(maxsize=1)
def converter():
    from opencc import OpenCC
    return OpenCC("t2s")


def simplified(text):
    # Remove recognizer metadata, preserving numbers, names, negation and English.
    return converter().convert(re.sub(r"<\|[^|]+\|>", "", text)).strip()


def recognize(data):
    duration = validate(data)
    rate, samples = decode_pcm(data)
    name = os.getenv("PA_SPEECH_MODEL", "sensevoice-int8")
    if name not in {"sensevoice-int8", "paraformer-zh-int8"}:
        raise ValueError("unsupported local speech model")
    root = Path(os.getenv("PA_STORAGE_ROOT", "/mnt/pa-data/rokid-pa"))
    directory = root / "models" / name
    # Missing models fail explicitly. Inference never downloads or silently uses tiny.
    if not all((directory / file).is_file() for file in ("model.int8.onnx", "tokens.txt")):
        raise FileNotFoundError("local speech model missing")
    if not samples or max(abs(v) for v in samples) < 0.00001:
        return {"text": "", "language": "zh", "duration_seconds": duration,
                "source": "local:sherpa-onnx/" + name, "mode": "local", "script": "Hans"}
    import numpy as np
    import sherpa_onnx
    with _lock:
        cache_key = str(directory)
        model = _models.get(cache_key)
        if model is None:
            options = {"tokens": str(directory / "tokens.txt"), "num_threads": 2,
                       "provider": "cpu", "debug": False}
            if name == "sensevoice-int8":
                model = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                    model=str(directory / "model.int8.onnx"), language="zh", use_itn=True, **options)
            else:
                model = sherpa_onnx.OfflineRecognizer.from_paraformer(
                    paraformer=str(directory / "model.int8.onnx"), **options)
            _models[cache_key] = model
        stream = model.create_stream()
        stream.accept_waveform(rate, np.frombuffer(samples, dtype=np.float32))
        model.decode_stream(stream)
        text = simplified(stream.result.text)
    return {"text": text, "language": "zh", "duration_seconds": duration,
            "source": "local:sherpa-onnx/" + name, "mode": "local", "script": "Hans"}
