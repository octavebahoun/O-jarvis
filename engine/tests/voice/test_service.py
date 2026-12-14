"""Service vocal et routes : sans audio réel dans les tests, le service reste éteint proprement."""

from __future__ import annotations

import json
import shutil
import subprocess
import types
from typing import Any

import anyio
import httpx
import pytest
from fastapi.testclient import TestClient

from ojarvis.events.bus import Event
from ojarvis.services import Services
from ojarvis.settings_store import Preferences
from ojarvis.testing.fixtures import Router
from ojarvis.testing.voice import FakeEcho, make_service
from ojarvis.voice.devices import EchoCancel, list_devices
from ojarvis.voice.model_sets import SENSITIVITY
from ojarvis.voice.turn import TurnReport
from tests.voice.fakes import (
    wait_until,
)


def test_status_without_audio_is_off_with_a_reason(client: TestClient) -> None:
    status = client.get("/v1/voice/status").json()
    assert status["state"] == "off"
    assert status["enabled"] is True  # réglage par défaut : la voix est voulue…
    assert status["error"] == "Audio désactivé pour ce lancement."  # …mais pas d'audio ici


def test_listen_needs_a_running_pipeline(client: TestClient) -> None:
    response = client.post("/v1/voice/listen")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "voice_off"
    assert client.post("/v1/voice/stop").status_code == 204


def test_voice_settings_are_validated(client: TestClient) -> None:
    ok = client.patch(
        "/v1/settings",
        json={"wake_sensitivity": "haute", "voice_engine": "cartesia", "voice_follow_up": False},
    )
    assert ok.status_code == 200
    assert ok.json()["wake_sensitivity"] == "haute"
    bad = client.patch("/v1/settings", json={"voice_name": "pas une voix ; rm -rf"})
    assert bad.status_code == 422
    edge = client.patch("/v1/settings", json={"voice_edge": "fr-CA-ThierryNeural"})
    assert edge.json()["voice_edge"] == "fr-CA-ThierryNeural"
    assert client.patch("/v1/settings", json={"voice_edge": "--rate=+90%"}).status_code == 422
    # Anciens réglages : Piper, retiré, laisse place à Edge ; Cartesia choisi à la main reste.
    assert Preferences.model_validate({"voice_engine": "piper"}).voice_engine == "edge"
    assert Preferences.model_validate({"voice_engine": "auto"}).voice_engine == "cartesia"
    assert Preferences().voice_engine == "edge"
    sneaky = {"voice_input_device": "alsa_input.pci aec_args=analog_gain_control=1"}
    assert client.patch("/v1/settings", json=sneaky).status_code == 422
    usb = {"voice_input_device": "alsa_input.usb-Logitech_USB_Headset-00.mono-fallback"}
    assert client.patch("/v1/settings", json=usb).status_code == 200
    assert client.patch("/v1/settings", json={"wake_sensitivity": "extrême"}).status_code == 422


def test_turning_voice_off_is_reflected(client: TestClient, services: Services) -> None:
    client.patch("/v1/settings", json={"voice_enabled": False})
    client.portal.call(services.voice.apply, services.preferences)  # type: ignore[union-attr]
    status = client.get("/v1/voice/status").json()
    assert status["enabled"] is False
    assert status["state"] == "off"


def test_cartesia_voices_are_listed_without_leaking_the_key(
    client: TestClient, upstream: dict[str, Router]
) -> None:
    seen: list[httpx.Request] = []

    def cartesia(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "data": [
                    {"id": "abc-123", "name": "Étienne", "language": "fr", "gender": "masculine"},
                    {"id": "def-456", "name": "Katie", "language": "en"},
                ]
            },
        )

    upstream["api.cartesia.ai"] = cartesia
    client.put("/v1/secrets/CARTESIA_API_KEY", json={"value": "sk_car_cle_de_test_123456"})
    voices = client.get("/v1/voice/voices").json()
    assert [v["name"] for v in voices] == ["Étienne"]
    assert seen[0].headers["X-API-Key"] == "sk_car_cle_de_test_123456"
    assert "sk_car" not in str(seen[0].url)


def test_voices_without_key_is_an_empty_list(client: TestClient) -> None:
    assert client.get("/v1/voice/voices").json() == []


def test_sensitivity_levels_are_ordered() -> None:
    assert SENSITIVITY["haute"][0] < SENSITIVITY["normale"][0] < SENSITIVITY["basse"][0]
    assert Preferences().wake_sensitivity == "normale"


def test_echo_cancel_without_pactl_is_a_soft_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    echo = EchoCancel()
    assert echo.load(None, None) is False
    echo.unload()  # sans module chargé : rien à faire, pas d'erreur


# ---------------------------------------------------------------- cycle de vie (sans vrai micro)


async def test_service_runs_a_turn_and_follows_settings() -> None:
    prefs = {"value": Preferences(voice_follow_up=False)}
    echo = FakeEcho(available=True)
    sources: list[str | None] = []
    service, _bus, chat = make_service(prefs, echo=echo, sources=sources)
    await service.start()
    assert service.status.echo_cancel is True
    assert sources == ["ojarvis_micro"]  # micro avec annulation d'écho
    await wait_until(lambda: service.status.last_latency_ms is not None)
    assert chat.calls[0]["channel"] == "voice"
    assert service.snapshot()["tts_engine"] == "faux"

    # Un seuil change : pas de redémarrage, le pipeline garde son micro.
    prefs["value"] = prefs["value"].model_copy(update={"wake_sensitivity": "haute"})
    await service.apply(prefs["value"])
    assert len(sources) == 1
    # Un autre profil de modèles : la voix ne change pas, rien ne redémarre.
    prefs["value"] = prefs["value"].model_copy(update={"model_profile": "meta"})
    await service.apply(prefs["value"])
    assert len(sources) == 1
    assert service._pipeline is not None
    assert service._pipeline.config.wake_threshold == SENSITIVITY["haute"][0]

    # Un autre micro : redémarrage.
    prefs["value"] = prefs["value"].model_copy(update={"voice_input_device": "Casque USB"})
    await service.apply(prefs["value"])
    assert echo.loads[-1] == ("Casque USB", None)
    assert len(sources) == 2

    # Voix coupée : tout s'arrête et l'écho est déchargé.
    prefs["value"] = prefs["value"].model_copy(update={"voice_enabled": False})
    await service.apply(prefs["value"])
    assert service.snapshot()["state"] == "off"
    assert echo.unloads >= 2
    assert service.listen_now() is False
    await service.close()


def test_the_voice_is_the_same_whatever_the_model_profile() -> None:
    prefs = {"value": Preferences()}
    service, _bus, _chat = make_service(prefs, echo=FakeEcho(available=True), sources=[])
    groq, cartesia = object(), object()
    service._parts.update({"cloud_stt": groq, "streaming_stt": cartesia})
    # Par défaut, Whisper sur le PC seul : ni Groq ni Cartesia.
    assert Preferences().voice_stt == "local"
    for profile in ("auto", "meta"):
        assert service._cloud_for(Preferences(model_profile=profile)) is None
        assert service._streaming_for(Preferences(model_profile=profile)) is None
        chosen = Preferences(model_profile=profile, voice_stt="groq")
        assert service._cloud_for(chosen) is groq
        assert service._streaming_for(chosen) is cartesia  # relais si la clé Groq manque


async def test_a_fallback_is_shown_until_the_chosen_voice_speaks_again() -> None:
    prefs = {"value": Preferences(voice_stt="groq")}
    service, bus, _chat = make_service(prefs, echo=FakeEcho(available=True), sources=[])
    events: list[Event] = []

    async def collect(event: Event) -> None:
        events.append(event)

    bus.subscribe("voice.tts_fallback", collect)
    service._on_tts_fallback("Edge : ClientConnectorError", "espeak")
    assert service.status.tts_fallback == "Edge : ClientConnectorError"
    await wait_until(lambda: bool(events))
    assert events[0].payload == {"reason": "Edge : ClientConnectorError", "engine": "espeak"}

    def turn(tts: str, stt: str) -> TurnReport:
        return TurnReport(
            "Bonjour", "Salut", 900.0, 300.0, False, 200.0, tts, None, None, False, stt
        )

    def fallbacks() -> tuple[bool, bool]:
        """Les deux messages de secours que montre Réglages › Voix."""
        return service.status.tts_fallback is not None, service.status.stt_fallback

    service._pipeline = types.SimpleNamespace(streaming_stt=None, cloud_stt=object())  # type: ignore[assignment]
    service._on_turn(turn("espeak", "groq"))
    # La voix du système parle encore ; Groq a transcrit : pas de secours de transcription.
    assert fallbacks() == (True, False)
    service._on_turn(turn("edge", "whisper"))
    # Edge parle de nouveau ; Whisper sur le PC a pris le relais de Groq.
    assert fallbacks() == (False, True)


async def test_an_echo_micro_invisible_to_portaudio_falls_back_to_the_default() -> None:
    """Ubuntu 24.04 : PortAudio sans PulseAudio ne voit pas les micros virtuels de PipeWire."""
    prefs = {"value": Preferences(voice_input_device="alsa_input.usb")}
    echo = FakeEcho(available=True)
    sources: list[str | None] = []
    service, _bus, _chat = make_service(prefs, echo=echo, sources=sources)
    service._sees = lambda name, _kind: name not in {"ojarvis_micro", "alsa_input.usb"}
    await service.start()
    assert service.status.echo_cancel is False
    assert echo.unloads == 1
    assert sources == [None]  # micro par défaut du système, pas d'erreur
    assert service.status.error is None
    await service.close()


async def test_without_echo_cancel_only_hey_jarvis_interrupts() -> None:
    prefs = {"value": Preferences()}
    service, _bus, _chat = make_service(prefs, echo=FakeEcho(available=False), sources=[])
    await service.start()
    assert service._pipeline is not None
    assert service._pipeline.config.barge_in is False
    assert service.listen_now() is True
    assert await service.interrupt() is True
    await service.close()


async def test_a_lost_microphone_is_reported_then_retried() -> None:
    prefs = {"value": Preferences()}
    sources: list[str | None] = []
    service, _bus, _chat = make_service(
        prefs, echo=FakeEcho(available=False), sources=sources, broken=True
    )
    service.retry_delays_s = (0.01,)
    await service.start()
    await wait_until(lambda: len(sources) >= 2)
    await wait_until(lambda: service.status.error is not None)
    assert service.snapshot()["error"] == "Micro ou haut-parleur introuvable."
    await service.close()


def test_devices_come_from_pipewire_with_readable_names(monkeypatch: pytest.MonkeyPatch) -> None:
    listing = {
        "sources": [
            {
                "name": "alsa_input.pci",
                "description": "(null)",
                "properties": {"device.description": "Audio interne", "device.class": "sound"},
            },
            {"name": "alsa_output.pci.monitor", "properties": {"device.class": "monitor"}},
            {"name": "ojarvis_micro", "description": "O-jarvis micro", "properties": {}},
        ],
        "sinks": [{"name": "alsa_output.pci", "description": "Haut-parleurs", "properties": {}}],
    }

    def fake_run(args: list[str], **_: Any) -> Any:
        return types.SimpleNamespace(stdout=json.dumps(listing[args[-1]]))

    monkeypatch.setattr(shutil, "which", lambda _name: "/usr/bin/pactl")
    monkeypatch.setattr(subprocess, "run", fake_run)
    assert list_devices() == {
        "inputs": [{"name": "alsa_input.pci", "label": "Audio interne"}],
        "outputs": [{"name": "alsa_output.pci", "label": "Haut-parleurs"}],
    }


def test_a_voice_setting_reaches_the_voice_service(
    client: TestClient, services: Services, monkeypatch: pytest.MonkeyPatch
) -> None:
    applied: list[str] = []

    async def record(prefs: Preferences) -> None:
        applied.append(prefs.voice_engine)

    monkeypatch.setattr(services.voice, "apply", record)
    assert client.patch("/v1/settings", json={"voice_engine": "cartesia"}).status_code == 200
    assert client.portal is not None
    client.portal.call(anyio.sleep, 0.05)  # la mise à jour part en arrière-plan
    assert applied == ["cartesia"]


def test_the_edge_voices_are_listed_and_kept_for_a_day(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []

    async def french_voices() -> list[dict[str, str]]:
        calls.append(1)
        return [
            {
                "id": "fr-FR-YvesNeural",
                "name": "Yves",
                "gender": "masculine",
                "description": "France",
            }
        ]

    monkeypatch.setattr("ojarvis.voice.service.french_voices", french_voices)
    first = client.get("/v1/voice/voices/edge")
    assert first.status_code == 200
    assert first.json()[0]["name"] == "Yves"
    assert client.get("/v1/voice/voices/edge").json() == first.json()
    assert calls == [1]  # la deuxième fois, la liste vient du cache


def test_dictation_needs_the_voice_to_run(client: TestClient) -> None:
    # #10 : sans voix allumée (ici, pas d'audio), le terminal reçoit une explication claire.
    response = client.post("/v1/voice/dictate", json={})
    assert response.status_code == 409
    assert "La voix est éteinte" in response.json()["error"]["message"]
    assert client.post("/v1/voice/say", json={"text": "Bonjour."}).json() == {"spoken": False}
