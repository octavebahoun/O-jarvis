"""espeak-ng, la voix du système : le dernier secours, même hors ligne."""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import AsyncIterator
from typing import Any

import numpy as np
import pytest

from ojarvis.voice.audio import OUTPUT_RATE
from ojarvis.voice.tts import TTSError
from ojarvis.voice.tts_espeak import EspeakTTS


async def sentences(*items: str) -> AsyncIterator[str]:
    for item in items:
        yield item


def wav(rate: int, seconds: float) -> bytes:
    """Ce qu'écrit espeak-ng sur sa sortie : un en-tête WAV (tailles laissées vides) et le son."""
    pcm = np.zeros(int(rate * seconds), dtype=np.int16).tobytes()
    header = b"RIFF" + b"\xff" * 4 + b"WAVEfmt " + (16).to_bytes(4, "little")
    header += (1).to_bytes(2, "little") + (1).to_bytes(2, "little")
    header += rate.to_bytes(4, "little") + (rate * 2).to_bytes(4, "little")
    header += (2).to_bytes(2, "little") + (16).to_bytes(2, "little") + b"data" + b"\xff" * 4
    return header + pcm


class FakeEspeak:
    def __init__(self, *, code: int = 0, output: bytes | None = None) -> None:
        self.code = code
        self.output = wav(22_050, 1.0) if output is None else output
        self.calls: list[tuple[list[str], bytes]] = []

    def __call__(self, args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        self.calls.append((args, kwargs["input"]))
        return subprocess.CompletedProcess(args, self.code, stdout=self.output, stderr=b"")


@pytest.fixture
def espeak(monkeypatch: pytest.MonkeyPatch) -> FakeEspeak:
    fake = FakeEspeak()
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(subprocess, "run", fake)
    return fake


async def test_the_text_goes_through_standard_input_and_comes_back_at_24_khz(
    espeak: FakeEspeak,
) -> None:
    chunks = [chunk async for chunk in EspeakTTS().stream(sentences("-3 degrés dehors."))]
    args, sent = espeak.calls[0]
    assert sent == "-3 degrés dehors.".encode()
    assert "-3 degrés dehors." not in args  # jamais pris pour une option
    assert {chunk.rate for chunk in chunks} == {OUTPUT_RATE}
    assert sum(len(chunk.pcm) for chunk in chunks) / 2 == pytest.approx(OUTPUT_RATE, rel=0.01)


async def test_a_failing_espeak_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(subprocess, "run", FakeEspeak(code=1, output=b""))
    with pytest.raises(TTSError, match="code 1"):
        _ = [chunk async for chunk in EspeakTTS().stream(sentences("Bonjour."))]


async def test_without_espeak_the_voice_is_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    voice = EspeakTTS()
    assert not voice.available
    await voice.warm_up()
    await voice.close()
    with pytest.raises(TTSError, match="absent"):
        _ = [chunk async for chunk in voice.stream(sentences("Bonjour."))]


@pytest.mark.skipif(shutil.which("espeak-ng") is None, reason="espeak-ng absent")
async def test_the_real_system_voice_speaks_even_a_sentence_starting_with_a_dash() -> None:
    chunks = [chunk async for chunk in EspeakTTS().stream(sentences("-3 degrés dehors."))]
    assert sum(len(c.pcm) for c in chunks) > OUTPUT_RATE  # plus d'une demi-seconde de voix
    assert {c.rate for c in chunks} == {OUTPUT_RATE}
