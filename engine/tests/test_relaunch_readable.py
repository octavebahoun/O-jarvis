"""Relancer une application avec l'accessibilité forcée : le dernier recours de lire_fenetre."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import cast

import httpx
import pytest

from ojarvis.core.errors import ConflictError, NotFoundError
from ojarvis.desktop import apps as applications
from ojarvis.tools import desktop
from ojarvis.tools.base import ToolContext
from ojarvis.tools.desktop import AppArgs, AppCatalog, RelaunchReadable, accessible_env

CTX = ToolContext(http=cast(httpx.AsyncClient, None), secret=lambda _: None, home=Path("/"))
CHAT = applications.AppEntry("org.example.Chat", "Discussion", "chat-app", Path("/x"))


@pytest.fixture
def launched(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, str] | None]]:
    calls: list[tuple[str, dict[str, str] | None]] = []

    async def launch(entry: applications.AppEntry, env: Mapping[str, str] | None = None) -> int:
        calls.append((entry.id, dict(env) if env is not None else None))
        return 1

    monkeypatch.setattr(applications, "launch", launch)
    monkeypatch.setattr(desktop, "RELAUNCH_PAUSE_S", 0)
    return calls


def tool() -> RelaunchReadable:
    base = {"PATH": "/usr/bin", "NO_AT_BRIDGE": "1", "LANG": "fr_FR.UTF-8"}
    return RelaunchReadable(AppCatalog(lambda: {CHAT.id: CHAT}), env=lambda: base)


async def test_the_app_is_closed_then_reopened_with_accessibility_forced(
    monkeypatch: pytest.MonkeyPatch, launched: list[tuple[str, dict[str, str] | None]]
) -> None:
    closed: list[str] = []

    async def close(entry: applications.AppEntry, *, wait_s: float = 5.0) -> tuple[int, int]:
        closed.append(entry.id)
        return 2, 0

    monkeypatch.setattr(applications, "close", close)
    relaunch = tool()
    assert "ce qui n'est pas enregistré peut être perdu" in relaunch.describe(
        AppArgs(nom="discussion")
    )
    out = await relaunch.run(AppArgs(nom="discussion"), CTX)
    assert closed == ["org.example.Chat"]
    (app_id, env), *_ = launched
    assert app_id == "org.example.Chat"
    assert env is not None
    assert env["ACCESSIBILITY_ENABLED"] == env["GNOME_ACCESSIBILITY"] == "1"
    assert env["QT_LINUX_ACCESSIBILITY_ALWAYS_ON"] == "1"
    assert "NO_AT_BRIDGE" not in env  # il couperait l'accessibilité
    assert env["LANG"] == "fr_FR.UTF-8"  # le reste de l'environnement suit
    assert "lire_fenetre" in out.text


async def test_an_app_that_does_not_close_is_not_relaunched(
    monkeypatch: pytest.MonkeyPatch, launched: list[tuple[str, dict[str, str] | None]]
) -> None:
    async def stuck(entry: applications.AppEntry, *, wait_s: float = 5.0) -> tuple[int, int]:
        return 1, 1

    monkeypatch.setattr(applications, "close", stuck)
    with pytest.raises(ConflictError) as still:
        await tool().run(AppArgs(nom="discussion"), CTX)
    assert still.value.code == "still_open"
    assert launched == []

    async def closed_already(
        entry: applications.AppEntry, *, wait_s: float = 5.0
    ) -> tuple[int, int]:
        raise NotFoundError("pas ouverte")

    monkeypatch.setattr(applications, "close", closed_already)
    await tool().run(AppArgs(nom="discussion"), CTX)
    assert [app_id for app_id, _ in launched] == ["org.example.Chat"]


async def test_launch_hands_the_environment_to_the_launcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = tmp_path / "seen"
    fake = tmp_path / "gtk-launch"
    fake.write_text(
        f'#!/bin/sh\nprintf "%s|%s" "$ACCESSIBILITY_ENABLED" "$NO_AT_BRIDGE" > {seen}\n'
    )
    fake.chmod(0o755)
    monkeypatch.setattr("shutil.which", lambda name: str(fake) if name == "gtk-launch" else None)
    await applications.launch(CHAT, env=accessible_env({"PATH": "/usr/bin", "NO_AT_BRIDGE": "1"}))
    assert seen.read_text() == "1|"
