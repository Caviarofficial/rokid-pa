import io
import struct
import wave
from types import SimpleNamespace

import pytest

from app.adapters import local_speech


def wav(width, channels, raw, rate=16000):
    out = io.BytesIO()
    with wave.open(out, "wb") as clip:
        clip.setnchannels(channels)
        clip.setsampwidth(width)
        clip.setframerate(rate)
        clip.writeframes(raw)
    return out.getvalue()


@pytest.mark.parametrize("width,raw", [
    (1, bytes([192, 64])),
    (2, struct.pack("<hh", 16384, -16384)),
    (3, (4194304).to_bytes(3, "little", signed=True) + (-4194304).to_bytes(3, "little", signed=True)),
    (4, struct.pack("<ii", 1073741824, -1073741824)),
])
def test_pcm_width_and_sign_preserve_audio_scale(width, raw):
    rate, samples = local_speech.decode_pcm(wav(width, 1, raw))
    assert rate == 16000
    assert list(samples) == pytest.approx([0.5, -0.5])


def test_stereo_downmix_keeps_sample_rate_and_duration():
    rate, samples = local_speech.decode_pcm(wav(2, 2, struct.pack("<hhhh", 16384, 0, 0, -16384), 48000))
    assert rate == 48000
    assert list(samples) == pytest.approx([0.25, -0.25])


def test_simplification_preserves_negation_numbers_and_english():
    assert local_speech.simplified("<|zh|><|Speech|>請不要改成3點，改為下午2點，PA 2.5 mg。") == "请不要改成3点，改为下午2点，PA 2.5 mg。"
    # Simplification must not invent the assigned expected test sentence.
    assert local_speech.simplified("請指揮父與鷹毀歸正常") == "请指挥父与鹰毁归正常"


def model_files(tmp_path, monkeypatch, name="sensevoice-int8"):
    monkeypatch.setenv("PA_STORAGE_ROOT", str(tmp_path))
    monkeypatch.setenv("PA_SPEECH_MODEL", name)
    directory = tmp_path / "models" / name
    directory.mkdir(parents=True)
    for file in ("model.int8.onnx", "tokens.txt"):
        (directory / file).touch()
    return directory


def test_silence_returns_no_invented_speech(tmp_path, monkeypatch):
    model_files(tmp_path, monkeypatch)
    result = local_speech.recognize(wav(2, 1, b"\x00\x00" * 1600))
    assert result["text"] == ""
    assert result["duration_seconds"] == pytest.approx(0.1)


def test_missing_model_does_not_download_or_fall_back(tmp_path, monkeypatch):
    monkeypatch.setenv("PA_STORAGE_ROOT", str(tmp_path))
    monkeypatch.setenv("PA_SPEECH_MODEL", "sensevoice-int8")
    with pytest.raises(FileNotFoundError):
        local_speech.recognize(wav(2, 1, struct.pack("<h", 1000) * 1600))
    assert list(tmp_path.iterdir()) == []


def test_recognizer_boundary_preserves_pcm_and_returns_simplified(tmp_path, monkeypatch):
    model_files(tmp_path, monkeypatch)
    calls = {}

    class Stream:
        result = SimpleNamespace(text="請不要取消明天下午三點的提醒。")

        def accept_waveform(self, rate, samples):
            calls["rate"] = rate
            calls["samples"] = list(samples)

    fake_model = SimpleNamespace(create_stream=Stream, decode_stream=lambda stream: None)

    def construct(**options):
        calls["options"] = options
        return fake_model

    import sys
    monkeypatch.setitem(sys.modules, "sherpa_onnx", SimpleNamespace(OfflineRecognizer=SimpleNamespace(from_sense_voice=construct)))
    monkeypatch.setitem(sys.modules, "numpy", SimpleNamespace(float32="f", frombuffer=lambda data, dtype: data))
    monkeypatch.setattr(local_speech, "_models", {})
    audio = wav(2, 1, struct.pack("<hh", 16384, -16384))
    result = local_speech.recognize(audio)
    assert calls["rate"] == 16000
    assert calls["samples"] == [0.5, -0.5]
    assert calls["options"]["language"] == "zh"
    assert result["text"] == "请不要取消明天下午三点的提醒。"
    assert result["script"] == "Hans"
