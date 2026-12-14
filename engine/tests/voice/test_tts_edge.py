"""Edge TTS : le MP3 décodé au fil des morceaux, la voix retirée remplacée, la liste des voix.

Aucun appel réseau : `communicate` est remplacé par un faux service qui rend du vrai MP3,
encodé ici par PyAV."""

from __future__ import annotations

import io
from collections.abc import AsyncGenerator, AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import aiohttp
import av
import numpy as np
import pytest
from edge_tts.exceptions import ConnectionClosedBeforeAudio

from ojarvis.voice import tts_edge
from ojarvis.voice.audio import OUTPUT_RATE
from ojarvis.voice.tts import AudioChunk, TTSError
from ojarvis.voice.tts_edge import (
    DEFAULT_EDGE_VOICE,
    FRENCH_VOICES,
    EdgeTTS,
    Mp3Decoder,
    describe,
    french_voices,
)


def mp3(seconds: float) -> bytes:
    """Une tonalité en MP3 24 kHz mono, comme ce que renvoie Edge."""
    buffer = io.BytesIO()
    with av.open(buffer, "w", format="mp3") as container:
        stream: Any = container.add_stream("libmp3lame", rate=OUTPUT_RATE, layout="mono")
        t = np.arange(int(seconds * OUTPUT_RATE)) / OUTPUT_RATE
        samples = (0.3 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
        frame = av.AudioFrame.from_ndarray(samples[None, :], format="fltp", layout="mono")
        frame.rate = OUTPUT_RATE
        for packet in stream.encode(frame):
            container.mux(packet)
        for packet in stream.encode(None):
            container.mux(packet)
    return buffer.getvalue()


SOUND = mp3(1.0)


async def sentences(*items: str) -> AsyncIterator[str]:
    for item in items:
        yield item


@dataclass
class FakeEdge:
    """Le service d'Edge : rend le MP3 en plusieurs morceaux, ou échoue comme demandé."""

    refused: set[str] = field(default_factory=set)
    fail_on: str | None = None
    calls: list[tuple[str, str]] = field(default_factory=list)

    def __call__(self, text: str, voice: str) -> Any:
        self.calls.append((text, voice))
        return self

    async def stream(self) -> AsyncGenerator[dict[str, Any]]:
        text, voice = self.calls[-1]
        if voice in self.refused:
            raise ConnectionClosedBeforeAudio("fermé avant tout son")
        if text == self.fail_on:
            raise aiohttp.ClientConnectionError("réseau coupé")
        yield {"type": "SentenceBoundary", "text": text}
        for start in range(0, len(SOUND), 1500):
            yield {"type": "audio", "data": SOUND[start : start + 1500]}


async def test_edge_plays_each_sentence_as_its_mp3_pieces_arrive() -> None:
    edge = EdgeTTS(communicate=FakeEdge())
    chunks = [chunk async for chunk in edge.stream(sentences("Un.", "Deux."))]
    assert {chunk.rate for chunk in chunks} == {OUTPUT_RATE}
    assert len(chunks) > 2  # plusieurs morceaux par phrase, joués sans attendre la fin
    seconds = sum(len(chunk.pcm) for chunk in chunks) / 2 / OUTPUT_RATE
    assert seconds == pytest.approx(2.0, abs=0.2)


async def test_the_chosen_voice_is_sent_to_edge() -> None:
    fake = FakeEdge()
    edge = EdgeTTS(voice=lambda: "fr-CA-ThierryNeural", communicate=fake)
    _ = [chunk async for chunk in edge.stream(sentences("Bonjour."))]
    assert fake.calls == [("Bonjour.", "fr-CA-ThierryNeural")]


async def test_a_voice_edge_no_longer_knows_gives_way_to_the_default_voice() -> None:
    fake = FakeEdge(refused={"fr-FR-HenriNeural"})
    edge = EdgeTTS(voice=lambda: "fr-FR-HenriNeural", communicate=fake)
    chunks = [chunk async for chunk in edge.stream(sentences("Un.", "Deux."))]
    assert chunks
    # Refusée une fois : la phrase suivante part directement avec la voix par défaut.
    assert [voice for _text, voice in fake.calls] == [
        "fr-FR-HenriNeural",
        DEFAULT_EDGE_VOICE,
        DEFAULT_EDGE_VOICE,
    ]


async def test_the_default_voice_refused_is_a_failure() -> None:
    edge = EdgeTTS(communicate=FakeEdge(refused={DEFAULT_EDGE_VOICE}))
    with pytest.raises(TTSError, match="ConnectionClosedBeforeAudio") as caught:
        _ = [chunk async for chunk in edge.stream(sentences("Un."))]
    assert not caught.value.spoken


async def test_a_network_failure_says_whether_jarvis_had_already_spoken() -> None:
    edge = EdgeTTS(communicate=FakeEdge(fail_on="Deux."))
    heard: list[AudioChunk] = []

    async def listen() -> None:
        async for chunk in edge.stream(sentences("Un.", "Deux.")):
            heard.append(chunk)

    with pytest.raises(TTSError, match="ClientConnectionError") as caught:
        await listen()
    assert heard
    assert caught.value.spoken  # la chaîne de secours reprendra à la phrase en cours


async def test_edge_needs_no_key_and_nothing_to_warm_up_or_close() -> None:
    edge = EdgeTTS(communicate=FakeEdge())
    assert edge.available
    await edge.warm_up()
    await edge.close()


def test_the_decoder_skips_an_unreadable_piece_and_keeps_the_rest() -> None:
    decoder = Mp3Decoder()
    pcm = decoder.feed(b"ID3\x04\x00\x00\x00\x00\x00\x00") + decoder.feed(SOUND)
    pcm += decoder.finish()
    assert len(pcm) / 2 / OUTPUT_RATE == pytest.approx(1.0, abs=0.1)


def test_a_voice_is_described_by_its_name_and_country() -> None:
    assert describe("fr-CA-ThierryNeural", "masculine") == {
        "id": "fr-CA-ThierryNeural",
        "name": "Thierry",
        "gender": "masculine",
        "description": "Canada",
    }


async def test_the_french_voices_are_read_online(monkeypatch: pytest.MonkeyPatch) -> None:
    async def list_voices() -> list[dict[str, str]]:
        return [
            {"ShortName": "fr-BE-GerardNeural", "Gender": "Male", "Locale": "fr-BE"},
            {"ShortName": "en-US-AvaNeural", "Gender": "Female", "Locale": "en-US"},
            {"ShortName": "fr-CH-ArianeNeural", "Gender": "Female", "Locale": "fr-CH"},
        ]

    monkeypatch.setattr("edge_tts.list_voices", list_voices)
    voices = await french_voices()
    assert [(v["name"], v["gender"], v["description"]) for v in voices] == [
        ("Gerard", "masculine", "Belgique"),
        ("Ariane", "feminine", "Suisse"),
    ]


async def test_without_internet_the_known_voices_are_offered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def list_voices() -> list[dict[str, str]]:
        raise aiohttp.ClientConnectionError("hors ligne")

    monkeypatch.setattr("edge_tts.list_voices", list_voices)
    voices = await french_voices()
    assert [v["id"] for v in voices] == [voice for voice, _gender in FRENCH_VOICES]
    assert voices[0]["name"] == "Yves"
    assert voices[0]["id"] == tts_edge.DEFAULT_EDGE_VOICE
