"""espeak-ng, la voix du système (installée avec Ubuntu) : le dernier secours de la voix,
même hors ligne. Une synthèse classique, robotique, pas un modèle d'IA : presque aucun calcul.
"""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import AsyncGenerator, AsyncIterator

import anyio.to_thread
import numpy as np

from ojarvis.voice.audio import OUTPUT_RATE, resample
from ojarvis.voice.tts import AudioChunk, TTSError


class EspeakTTS:
    """Une phrase après l'autre, lancée dans un fil à part."""

    name = "espeak"

    def __init__(self, *, voice: str = "fr", words_per_minute: int = 165) -> None:
        self._voice = voice
        self._speed = words_per_minute

    @property
    def available(self) -> bool:
        return shutil.which("espeak-ng") is not None

    async def warm_up(self) -> None:
        return None

    async def close(self) -> None:
        return None

    def _synthesize(self, sentence: str) -> bytes:
        binary = shutil.which("espeak-ng")
        if binary is None:
            raise TTSError("espeak-ng absent")
        # Le texte passe par l'entrée standard : une phrase qui commence par « - » n'est pas
        # prise pour une option.
        done = subprocess.run(  # noqa: S603 — binaire système, arguments fixes
            [binary, "-v", self._voice, "-s", str(self._speed), "--stdout"],
            input=sentence.encode(),
            capture_output=True,
            timeout=30,
            check=False,
        )
        wav = done.stdout
        if done.returncode != 0 or len(wav) <= 44:
            raise TTSError(f"espeak-ng a échoué (code {done.returncode})")
        rate = int.from_bytes(wav[24:28], "little")  # en-tête WAV, tailles laissées vides
        pcm = np.frombuffer(wav[44 : 44 + (len(wav) - 44) // 2 * 2], dtype=np.int16)
        return resample(pcm, rate, OUTPUT_RATE).tobytes()

    async def stream(self, sentences: AsyncIterator[str]) -> AsyncGenerator[AudioChunk]:
        async for sentence in sentences:
            pcm = await anyio.to_thread.run_sync(self._synthesize, sentence)
            if pcm:
                yield AudioChunk(pcm, OUTPUT_RATE)
