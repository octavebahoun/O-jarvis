"""Écrire au clavier dans un champ GTK 4 (`ecrire_fenetre`) : Ctrl+A ou Fin, puis le texte."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
from ojarvis.core.errors import UnavailableError

from ojarvis_shell.desktop.field_keys import FieldTypist
from ojarvis_shell.desktop.pointer import (
    CONTROL,
    END,
    RETURN,
    SUPER,
    Check,
    Chord,
    Key,
    KeyStep,
    Pause,
    Stream,
    Text,
    _Remote,
    keysym,
)
from tests.test_bring_window import portal


class Steps:
    """Le clavier : rejoue les vérifications comme le portail (fausse : rien de plus)."""

    def __init__(self) -> None:
        self.steps: list[KeyStep] = []

    async def keys(self, steps: Sequence[KeyStep]) -> None:
        for step in steps:
            if isinstance(step, Check) and not await step.passed():
                raise UnavailableError(step.failure)
            self.steps.append(step)


def overview(*answers: bool) -> Callable[[], Awaitable[bool]]:
    left = list(answers)

    async def active() -> bool:
        return left.pop(0)

    return active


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


async def test_the_app_is_brought_forward_through_the_activities_overview() -> None:
    keyboard = Steps()
    await FieldTypist(keyboard, overview(False, True)).bring_forward("Fichiers")
    typed = [s for s in keyboard.steps if not isinstance(s, (Pause, Check))]
    assert typed == [Key(SUPER), Text("Fichiers"), Key(RETURN)]


async def test_an_open_overview_is_not_closed_by_super() -> None:
    keyboard = Steps()
    await FieldTypist(keyboard, overview(True, True)).bring_forward("Fichiers")
    assert Key(SUPER) not in keyboard.steps


async def test_nothing_is_typed_when_the_overview_does_not_open() -> None:
    keyboard = Steps()
    with pytest.raises(UnavailableError, match="vue des activités"):
        await FieldTypist(keyboard, overview(False, False)).bring_forward("Fichiers")
    assert Text("Fichiers") not in keyboard.steps
