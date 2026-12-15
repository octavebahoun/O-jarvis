"""Trouver la fenêtre voulue et la lire (synchrone : à lancer dans un fil).

Sans nom, c'est la fenêtre au premier plan, hormis celle de Jarvis. Un nom désigne une
application (son nom du menu, « Fichiers ») ou un titre de fenêtre. Les fenêtres de premier
niveau sont lues seules d'abord ; l'arbre entier, seulement pour celle qui est choisie.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Protocol

from ojarvis.core.errors import NotFoundError
from ojarvis.desktop.accessibility.atspi import App, Node, connect
from ojarvis.desktop.accessibility.window import (
    ACTIVE,
    FIELD_KINDS,
    WindowView,
    clip,
    fold,
    view,
    windows,
    with_values,
)

#: Le compositeur et ses cadres : des fenêtres techniques, jamais celles d'une application.
IGNORED = frozenset({"gnome-shell", "mutter-x11-frames"})
MAX_FIELDS = 20
MAX_VALUE = 200
#: Chrome, les applis Electron et Firefox n'activent leur arbre qu'à la première question
#: d'un lecteur d'écran, et le remplissent en quelques secondes : on relit, en attendant.
LAZY = frozenset({"chromium", "gecko"})
#: En dessous, une fenêtre de ces toolkits dort encore (ses seuls boutons de fenêtre).
WAKE_MIN = 10
WAKE_EVERY_S = 0.5
WAKE_MAX_S = 8.0
WAKE_POLLS = 16
#: Une application qu'on vient d'ouvrir : sa fenêtre est attendue 5 s au plus.
APPEAR_POLLS = 10


class Bus(Protocol):
    """Ce que la lecture demande au bus d'accessibilité (`atspi.Atspi`)."""

    def applications(self) -> list[App]: ...
    def top(self, app: App) -> list[Node]: ...
    def tree(self, app: App, window: Node) -> list[Node]: ...
    def text(self, bus: str, path: str, limit: int) -> str: ...
    def node(self, bus: str, path: str) -> Node | None: ...


Sleep = Callable[[float], None]


@dataclass(frozen=True)
class Candidate:
    app: App
    label: str
    window: Node

    def describe(self) -> str:
        return f"{self.label} « {clip(self.window.name, 60)} »"


def candidates(bus: Bus, names: dict[int, str], own: set[int]) -> Iterator[Candidate]:
    for app in bus.applications():
        if app.name in IGNORED or app.pid in own:
            continue
        label = names.get(app.pid, app.name) if app.pid is not None else app.name
        for window in windows(bus.top(app)):
            yield Candidate(app, label, window)


def choose(found: list[Candidate], query: str) -> Candidate:
    listed = "; ".join(c.describe() for c in found[:12]) or "aucune"
    wanted = fold(query)
    if wanted:
        matches = [
            c for c in found if any(wanted in fold(x) for x in (c.label, c.app.name, c.window.name))
        ]
        if not matches:
            raise NotFoundError(
                f"Aucune fenêtre ne correspond à « {query} ». Ouvertes : {listed}.",
                code="window_not_found",
            )
    else:
        matches = [c for c in found if c.window.has(ACTIVE)]
        if not matches:
            raise NotFoundError(
                "Aucune fenêtre n'est au premier plan (hormis Jarvis) : dis laquelle lire. "
                f"Ouvertes : {listed}.",
                code="window_unknown",
            )
    return next((c for c in matches if c.window.has(ACTIVE)), matches[0])


def read(
    query: str,
    names: dict[int, str],
    *,
    own: set[int] | None = None,
    opener: Callable[[], AbstractContextManager[Bus]] = connect,
    sleep: Sleep = time.sleep,
) -> WindowView:
    """La fenêtre `query` (vide : celle au premier plan), avec la valeur de ses champs."""
    mine = own if own is not None else {os.getpid(), os.getppid()}
    with opener() as bus:
        chosen = appeared(bus, names, mine, query, sleep)
        shown = full(bus, chosen.app, chosen.label, chosen.window)
        if chosen.app.toolkit.casefold() in LAZY and len(shown.elements) < WAKE_MIN:
            shown = wake(bus, chosen, shown, sleep)
        return shown


def appeared(bus: Bus, names: dict[int, str], own: set[int], query: str, sleep: Sleep) -> Candidate:
    """La fenêtre voulue ; une application qu'on vient d'ouvrir n'a pas encore la sienne :
    on la cherche encore, 5 s au plus, avant de dire qu'elle n'existe pas."""
    for _ in range(APPEAR_POLLS):
        try:
            return choose(list(candidates(bus, names, own)), query)
        except NotFoundError as missing:
            if missing.code != "window_not_found":
                raise
        sleep(WAKE_EVERY_S)
    return choose(list(candidates(bus, names, own)), query)


def wake(bus: Bus, chosen: Candidate, shown: WindowView, sleep: Sleep) -> WindowView:
    """Relit la fenêtre toutes les demi-secondes jusqu'à ce qu'elle se remplisse et ne
    bouge plus (8 s au plus, lectures comprises) ; restée vide, elle dit quoi faire."""
    deadline = time.monotonic() + WAKE_MAX_S
    for _ in range(WAKE_POLLS):
        if time.monotonic() >= deadline:
            break  # le plafond compte aussi le temps des lectures
        sleep(WAKE_EVERY_S)
        window = bus.node(chosen.app.bus, chosen.window.path)
        if window is None:
            break  # fermée entre-temps : on rend ce qu'on a
        again = full(bus, chosen.app, chosen.label, window)
        if len(again.elements) >= WAKE_MIN and len(again.elements) == len(shown.elements):
            return again
        shown = again
    if len(shown.elements) < WAKE_MIN:
        shown.hint = (
            f"Presque rien de lisible après {WAKE_MAX_S:.0f} s d'attente : "
            f"{chosen.label} n'a pas réveillé son arbre d'accessibilité. Propose de la relancer "
            "avec l'accessibilité (relancer_lisible, avec validation) ; si c'est déjà fait, "
            "regarde l'écran (regarder_ecran)."
        )
    return shown


def full(bus: Bus, app: App, label: str, window: Node) -> WindowView:
    """Tout ce qu'affiche `window`, avec la valeur de ses champs (jamais un mot de passe)."""
    shown = view(label, app.bus, window, bus.tree(app, window))
    fields = [e for e in shown.elements if e.kind in FIELD_KINDS][:MAX_FIELDS]
    values = {e.path: bus.text(app.bus, e.path, MAX_VALUE) for e in fields}
    return with_values(shown, values)
