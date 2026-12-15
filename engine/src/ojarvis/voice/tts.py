"""Synthèse vocale en flux : Edge TTS par défaut (`tts_edge.py`, en ligne, sans clé), Cartesia
Sonic au choix (en ligne, avec une clé), et espeak-ng, la voix du système, en dernier secours,
même hors ligne (`tts_espeak.py`). Rien ne calcule de voix sur le PC, sauf espeak-ng.

Chaque moteur reçoit les phrases au fil de l'eau et rend l'audio au fil de l'eau :
Jarvis commence à parler pendant que le modèle écrit encore la suite.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import time
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from ojarvis.core.logs import get_logger
from ojarvis.voice.audio import OUTPUT_RATE

log = get_logger(__name__)

CARTESIA_URL = "wss://api.cartesia.ai/tts/websocket"
CARTESIA_VERSION = "2026-08-14"
CARTESIA_MODEL = "sonic-3.6"
#: « Étienne » : voix masculine française, posée et précise.
DEFAULT_CARTESIA_VOICE = "c6ccfe32-6bee-484a-a8a2-7a51bee93f99"


@dataclass(frozen=True)
class AudioChunk:
    pcm: bytes  # PCM 16 bits mono, petit-boutiste
    rate: int


class TTSError(Exception):
    """Le moteur de synthèse a échoué ; `spoken` dit si du son est déjà sorti."""

    def __init__(self, message: str, *, spoken: bool = False) -> None:
        super().__init__(message)
        self.spoken = spoken


class Synthesizer(Protocol):
    name: str

    @property
    def available(self) -> bool: ...

    async def warm_up(self) -> None: ...

    def stream(self, sentences: AsyncIterator[str]) -> AsyncGenerator[AudioChunk]: ...

    async def close(self) -> None: ...


# --------------------------------------------------------------------------- Cartesia


class CartesiaTTS:
    """WebSocket gardée ouverte entre les tours ; une « context_id » par réponse."""

    name = "cartesia"

    def __init__(
        self,
        api_key: Callable[[], str | None],
        *,
        voice: Callable[[], str] = lambda: DEFAULT_CARTESIA_VOICE,
        connect: Callable[..., Any] | None = None,
        connect_timeout_s: float = 4.0,
    ) -> None:
        self._api_key = api_key
        self._voice = voice
        self._connect = connect
        self._connect_timeout_s = connect_timeout_s
        self._ws: Any = None
        self._lock = asyncio.Lock()

    @property
    def available(self) -> bool:
        return bool(self._api_key())

    async def _connection(self) -> Any:
        async with self._lock:
            if self._ws is not None and getattr(self._ws, "close_code", None) is None:
                return self._ws
            key = self._api_key()
            if not key:
                raise TTSError("clé Cartesia absente")
            connect = self._connect
            if connect is None:
                import websockets  # noqa: PLC0415

                connect = websockets.connect
            self._ws = await asyncio.wait_for(
                connect(
                    f"{CARTESIA_URL}?cartesia_version={CARTESIA_VERSION}",
                    additional_headers={"X-API-Key": key, "Cartesia-Version": CARTESIA_VERSION},
                    max_size=2**22,
                ),
                timeout=self._connect_timeout_s,
            )
            return self._ws

    async def warm_up(self) -> None:
        """Ouvre la connexion à l'avance (au mot de réveil) : 250 ms de gagnées sur le tour."""
        with contextlib.suppress(Exception):
            await self._connection()

    async def close(self) -> None:
        ws, self._ws = self._ws, None
        if ws is not None:
            with contextlib.suppress(Exception):
                await ws.close()

    def _request(self, context_id: str) -> dict[str, Any]:
        return {
            "model_id": CARTESIA_MODEL,
            "voice": {"mode": "id", "id": self._voice()},
            "language": "fr",
            "context_id": context_id,
            "output_format": {
                "container": "raw",
                "encoding": "pcm_s16le",
                "sample_rate": OUTPUT_RATE,
            },
        }

    @staticmethod
    async def _send_all(ws: Any, base: dict[str, Any], sentences: AsyncIterator[str]) -> None:
        first = True
        async for sentence in sentences:
            # Le premier morceau part sans attendre : c'est lui qui fixe la latence.
            delay = 0 if first else 400
            first = False
            message = {**base, "transcript": sentence + " ", "continue": True}
            await ws.send(json.dumps({**message, "max_buffer_delay_ms": delay}))
        await ws.send(json.dumps({**base, "transcript": "", "continue": False}))

    @staticmethod
    async def _receive(
        ws: Any, context_id: str, sender: asyncio.Task[None], spoken: list[bool]
    ) -> AsyncGenerator[AudioChunk]:
        while True:
            if sender.done() and sender.exception() is not None:
                raise TTSError("envoi vers Cartesia interrompu", spoken=bool(spoken))
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=8.0)
            except TimeoutError as exc:
                if not sender.done():
                    continue  # le modèle écrit encore : rien à dire pour l'instant
                raise TTSError("Cartesia ne répond plus", spoken=bool(spoken)) from exc
            message = json.loads(raw)
            if message.get("context_id") not in (None, context_id):
                continue
            kind = message.get("type")
            if kind == "chunk" and message.get("data"):
                spoken.append(True)
                yield AudioChunk(base64.b64decode(message["data"]), OUTPUT_RATE)
            elif kind == "done":
                return
            elif kind == "error":
                detail = message.get("title") or message.get("error_code") or "erreur"
                raise TTSError(f"Cartesia : {detail}", spoken=bool(spoken))

    async def stream(self, sentences: AsyncIterator[str]) -> AsyncGenerator[AudioChunk]:
        try:
            ws = await self._connection()
        except TTSError:
            raise
        except Exception as exc:
            raise TTSError(f"connexion Cartesia impossible : {type(exc).__name__}") from exc
        context_id = uuid.uuid4().hex
        spoken: list[bool] = []
        sender = asyncio.create_task(self._send_all(ws, self._request(context_id), sentences))
        finished = False
        try:
            async with contextlib.aclosing(self._receive(ws, context_id, sender, spoken)) as audio:
                async for chunk in audio:
                    yield chunk
            finished = True
        except TTSError:
            await self.close()
            raise
        except Exception as exc:
            await self.close()
            raise TTSError(f"Cartesia : {type(exc).__name__}", spoken=bool(spoken)) from exc
        finally:
            if not sender.done():
                sender.cancel()
            with contextlib.suppress(BaseException):
                await sender
            if not finished and self._ws is not None:
                with contextlib.suppress(Exception):
                    await self._ws.send(json.dumps({"context_id": context_id, "cancel": True}))


# --------------------------------------------------------------------------- repli


@dataclass
class _Replay:
    """Garde les phrases déjà lues pour pouvoir les redonner au moteur de secours."""

    source: AsyncIterator[str]
    seen: list[str] = field(default_factory=list)
    exhausted: bool = False

    async def live(self) -> AsyncIterator[str]:
        async for sentence in self.source:
            self.seen.append(sentence)
            yield sentence
        self.exhausted = True

    async def from_index(self, index: int) -> AsyncIterator[str]:
        for sentence in self.seen[index:]:
            yield sentence
        if not self.exhausted:
            async for sentence in self.live():
                yield sentence


class FallbackTTS:
    """Les moteurs dans l'ordre : le premier disponible parle ; s'il échoue, même en cours de
    réponse, le suivant reprend à la phrase en cours.

    `first` nomme le moteur choisi dans Réglages : ceux d'avant dans la liste sont sautés.
    Après un échec, un moteur est mis de côté pendant `cooldown_s` : les réponses suivantes
    partent directement sur le suivant, sans attendre un nouvel échec.
    """

    name = "auto"

    def __init__(
        self,
        *engines: Synthesizer,
        cooldown_s: float = 60.0,
        on_fallback: Callable[[str, str], None] | None = None,
        first: Callable[[], str | None] = lambda: None,
    ) -> None:
        self.engines = engines
        self._cooldown_s = cooldown_s
        self._degraded_until: dict[str, float] = {}
        self._on_fallback = on_fallback
        self._first = first
        self.last_engine: str | None = None

    @property
    def available(self) -> bool:
        return any(engine.available for engine in self.engines)

    def chain(self) -> list[Synthesizer]:
        """Les moteurs à essayer pour la prochaine réponse, dans l'ordre."""
        engines = list(self.engines)
        names = [engine.name for engine in engines]
        first = self._first()
        if first in names:
            engines = engines[names.index(first) :]
        ready = [engine for engine in engines if engine.available]
        now = time.monotonic()
        rested = [e for e in ready if now >= self._degraded_until.get(e.name, 0.0)]
        # Tous mis de côté : le dernier disponible (la voix du système) parle quand même.
        return rested or ready[-1:] or engines[-1:]

    async def warm_up(self) -> None:
        await self.chain()[0].warm_up()

    async def close(self) -> None:
        for engine in self.engines:
            await engine.close()

    async def stream(self, sentences: AsyncIterator[str]) -> AsyncGenerator[AudioChunk]:
        replay = _Replay(sentences)
        chain = self.chain()
        start = 0
        for position, engine in enumerate(chain):
            self.last_engine = engine.name
            try:
                async with contextlib.aclosing(engine.stream(replay.from_index(start))) as chunks:
                    async for chunk in chunks:
                        yield chunk
                return
            except TTSError as error:
                if position == len(chain) - 1:
                    raise
                self._degraded_until[engine.name] = time.monotonic() + self._cooldown_s
                log.warning("tts_fallback", engine=engine.name, error=str(error))
                if self._on_fallback is not None:
                    self._on_fallback(str(error), chain[position + 1].name)
                # Déjà parlé : on reprend à la phrase en cours ; sinon là où ce moteur a commencé.
                if error.spoken:
                    start = max(len(replay.seen) - 1, start)
