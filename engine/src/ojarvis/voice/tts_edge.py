"""Edge TTS : les voix neuronales de Microsoft Edge, en ligne, gratuites et sans clé.

Aucun calcul sur le PC : la phrase part chez Microsoft et le son revient en MP3 (24 kHz,
mono), décodé au fil des morceaux par PyAV (déjà installé avec faster-whisper). Chaque
phrase ouvre sa propre connexion : environ 0,7 s avant le premier son (mesuré le 14/12/2026).

Ce service n'a pas d'API officielle : s'il change ou tombe, le moteur suivant de la chaîne
(espeak-ng, la voix du système) prend le relais.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, AsyncIterator, Callable, Iterable
from typing import Any

from ojarvis.core.logs import get_logger
from ojarvis.voice.audio import OUTPUT_RATE
from ojarvis.voice.tts import AudioChunk, TTSError

log = get_logger(__name__)

#: « Yves » : voix masculine française (France).
DEFAULT_EDGE_VOICE = "fr-FR-YvesNeural"

#: Les voix françaises d'Edge au 14/12/2026 : la liste montrée si celle en ligne ne répond pas.
FRENCH_VOICES: tuple[tuple[str, str], ...] = (
    ("fr-FR-YvesNeural", "masculine"),
    ("fr-FR-YvetteNeural", "feminine"),
    ("fr-CA-ThierryNeural", "masculine"),
    ("fr-CA-AntoineNeural", "masculine"),
    ("fr-CA-JeanNeural", "masculine"),
    ("fr-CA-SylvieNeural", "feminine"),
    ("fr-BE-GerardNeural", "masculine"),
    ("fr-BE-CharlineNeural", "feminine"),
    ("fr-CH-FabriceNeural", "masculine"),
    ("fr-CH-ArianeNeural", "feminine"),
)

_COUNTRIES = {"FR": "France", "CA": "Canada", "BE": "Belgique", "CH": "Suisse"}
_GENDERS = {"Male": "masculine", "Female": "feminine"}

#: Délais courts : si Edge traîne, le secours parle plutôt que de laisser un long silence.
CONNECT_TIMEOUT_S = 5
RECEIVE_TIMEOUT_S = 10


def describe(short_name: str, gender: str) -> dict[str, str]:
    """« fr-CA-ThierryNeural » : Thierry, Canada (même forme que les voix de Cartesia)."""
    _language, country, rest = short_name.split("-", 2)
    name = rest.removesuffix("Neural").removesuffix("Multilingual")
    return {
        "id": short_name,
        "name": name,
        "gender": gender,
        "description": _COUNTRIES.get(country, country),
    }


async def french_voices() -> list[dict[str, str]]:
    """Les voix françaises d'Edge, lues en ligne ; la liste connue si Microsoft ne répond pas."""
    known = [describe(voice, gender) for voice, gender in FRENCH_VOICES]
    try:
        import edge_tts  # noqa: PLC0415

        voices = await edge_tts.list_voices()
    except Exception as exc:
        log.warning("edge_voices_unavailable", error=type(exc).__name__)
        return known
    found = [
        describe(str(v["ShortName"]), _GENDERS.get(str(v["Gender"]), ""))
        for v in voices
        if str(v["Locale"]).startswith("fr-")
    ]
    return found or known


class Mp3Decoder:
    """MP3 → PCM 16 bits mono à 24 kHz, au fil des morceaux reçus."""

    def __init__(self) -> None:
        import av  # noqa: PLC0415

        self._codec: Any = av.CodecContext.create("mp3", "r")
        self._resampler: Any = av.AudioResampler(format="s16", layout="mono", rate=OUTPUT_RATE)

    def _convert(self, frames: Iterable[Any]) -> bytes:
        out = bytearray()
        for frame in frames:
            for converted in self._resampler.resample(frame):
                out += converted.to_ndarray().tobytes()
        return bytes(out)

    def _decode(self, packet: Any) -> bytes:
        import av  # noqa: PLC0415

        try:
            return self._convert(self._codec.decode(packet))
        except av.error.InvalidDataError:
            # Un en-tête ID3 ou une trame abîmée : on la saute, le reste du son est joué.
            return b""

    def feed(self, data: bytes) -> bytes:
        out = bytearray()
        for packet in self._codec.parse(data):
            out += self._decode(packet)
        return bytes(out)

    def finish(self) -> bytes:
        """La fin du son : ce que l'analyseur, le décodeur et le rééchantillonneur gardaient."""
        out = bytearray()
        for packet in self._codec.parse(None):
            out += self._decode(packet)
        out += self._decode(None)
        for converted in self._resampler.resample(None):
            out += converted.to_ndarray().tobytes()
        return bytes(out)


def _communicate(text: str, voice: str) -> Any:
    import edge_tts  # noqa: PLC0415

    return edge_tts.Communicate(
        text,
        voice,
        connect_timeout=CONNECT_TIMEOUT_S,
        receive_timeout=RECEIVE_TIMEOUT_S,
        max_retries=1,
        retry_delay=0.3,
    )


class EdgeTTS:
    """Une phrase après l'autre ; le son de chacune est joué dès ses premiers morceaux."""

    name = "edge"

    def __init__(
        self,
        *,
        voice: Callable[[], str] = lambda: DEFAULT_EDGE_VOICE,
        communicate: Callable[[str, str], Any] = _communicate,
    ) -> None:
        self._voice = voice
        self._communicate = communicate
        #: Voix refusées par Microsoft (retirées de son catalogue) : la voix par défaut parle.
        self._refused: set[str] = set()

    @property
    def available(self) -> bool:
        return True  # sans clé : s'il est injoignable, la chaîne passe au moteur suivant

    async def warm_up(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def _decode(self, sentence: str, voice: str) -> AsyncGenerator[bytes]:
        decoder = Mp3Decoder()
        async for message in self._communicate(sentence, voice).stream():
            if message.get("type") == "audio" and message.get("data"):
                pcm = decoder.feed(message["data"])
                if pcm:
                    yield pcm
        tail = decoder.finish()
        if tail:
            yield tail

    async def _say(self, sentence: str) -> AsyncGenerator[bytes]:
        from edge_tts.exceptions import ConnectionClosedBeforeAudio  # noqa: PLC0415

        voice = self._voice()
        if voice in self._refused:
            voice = DEFAULT_EDGE_VOICE
        try:
            async for pcm in self._decode(sentence, voice):
                yield pcm
        except ConnectionClosedBeforeAudio:
            # Une voix inconnue d'Edge : la connexion se ferme avant tout son.
            if voice == DEFAULT_EDGE_VOICE:
                raise
            log.warning("edge_voice_refused", voice=voice)
            self._refused.add(voice)
            async for pcm in self._decode(sentence, DEFAULT_EDGE_VOICE):
                yield pcm

    async def stream(self, sentences: AsyncIterator[str]) -> AsyncGenerator[AudioChunk]:
        spoken = False
        async for sentence in sentences:
            try:
                async for pcm in self._say(sentence):
                    spoken = True
                    yield AudioChunk(pcm, OUTPUT_RATE)
            except Exception as exc:
                raise TTSError(f"Edge : {type(exc).__name__}", spoken=spoken) from exc
