"""Bounded WAV validation before local speech recognition."""
import io
import wave
from fastapi import HTTPException

MAX_BYTES = 12 * 1024 * 1024


def validate(data):
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "audio exceeds 12 MiB")
    try:
        with wave.open(io.BytesIO(data), "rb") as clip:
            if clip.getnchannels() not in {1, 2} or clip.getsampwidth() not in {1, 2, 3, 4}:
                raise ValueError()
            rate = clip.getframerate()
            duration = clip.getnframes() / rate
            if not 8000 <= rate <= 48000 or not 0 < duration <= 60:
                raise ValueError()
            expected = clip.getnframes() * clip.getnchannels() * clip.getsampwidth()
            if len(clip.readframes(clip.getnframes())) != expected:
                raise ValueError()
    except (wave.Error, ValueError, EOFError, ZeroDivisionError):
        raise HTTPException(415, "valid PCM WAV, 8–48 kHz and at most 60 seconds required")
    return duration
