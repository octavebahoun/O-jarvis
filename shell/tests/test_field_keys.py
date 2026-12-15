"""Écrire au clavier dans un champ GTK 4 (`ecrire_fenetre`) : Ctrl+A ou Fin, puis le texte."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from ojarvis_shell.desktop.field_keys import FieldTypist
from ojarvis_shell.desktop.pointer import (
    CONTROL,
    END,
    Chord,
    Key,
    KeyStep,
    Stream,
    Text,
    _Remote,
    keysym,
)
from tests.test_bring_window import portal


class Steps:
    def __init__(self) -> None:
        self.steps: list[KeyStep] = []

    async def keys(self, steps: Sequence[KeyStep]) -> None:
        self.steps += steps


async def test_replace_selects_everything_first_and_never_presses_enter() -> None:
    keyboard = Steps()
    typist = FieldTypist(keyboard)
    await typist.type_text("png", replace=True)
    assert keyboard.steps == [Chord(CONTROL, keysym("a")), Text("png")]
    keyboard.steps.clear()
    await typist.type_text("deux\nlignes", replace=False)
    assert keyboard.steps == [Key(END), Text("deux lignes")]  # pas d'Entrée


async def test_a_chord_holds_its_key_and_always_releases_it() -> None:
    sent: list[tuple[int, int]] = []

    class Recorded(_Remote):
        async def _notify(self, member: str, signature: str, *args: Any) -> None:
            del member, signature
            sent.append((args[0], args[1]))

    remote = Recorded(router=None, remote=None, session="s", stream=Stream(1, 10, 10))
    await remote.chord(CONTROL, keysym("a"))
    assert sent == [(CONTROL, 1), (97, 1), (97, 0), (CONTROL, 0)]


async def test_the_portal_session_plays_chords(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pointer, remote = portal(tmp_path, monkeypatch)
    await pointer.keys([Chord(CONTROL, keysym("a")), Text("ok")])
    assert remote.taps == [CONTROL << 32 | 97, ord("o"), ord("k")]
