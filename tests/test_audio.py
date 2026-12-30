import io
import wave
import pytest
from fastapi import HTTPException
from app.domain.audio import validate


def wav(seconds):
    output = io.BytesIO()
    with wave.open(output, "wb") as clip:
        clip.setnchannels(1)
        clip.setsampwidth(2)
        clip.setframerate(8000)
        clip.writeframes(b"\0\0" * (seconds * 8000))
    return output.getvalue()


def test_audio_duration_limit():
    assert validate(wav(1)) == 1
    with pytest.raises(HTTPException):
        validate(wav(61))


def test_invalid_or_truncated_wav():
    with pytest.raises(HTTPException):
        validate(b"not audio")
    with pytest.raises(HTTPException):
        validate(wav(1)[:-100])
