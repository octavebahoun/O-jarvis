"""Trouver la fenêtre voulue et la lire (synchrone : à lancer dans un fil).

Sans nom, c'est la fenêtre au premier plan, hormis celle de Jarvis. Un nom désigne une
application (son nom du menu, « Fichiers ») ou un titre de fenêtre. Les fenêtres de premier
niveau sont lues seules d'abord ; l'arbre entier, seulement pour celle qui est choisie.
"""

from __future__ import annotations

import os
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


class Bus(Protocol):
    """Ce que la lecture demande au bus d'accessibilité (`atspi.Atspi`)."""

    def applications(self) -> list[App]: ...
    def top(self, app: App) -> list[Node]: ...
    def tree(self, app: App, window: Node) -> list[Node]: ...
    def text(self, bus: str, path: str, limit: int) -> str: ...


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
) -> WindowView:
    """La fenêtre `query` (vide : celle au premier plan), avec la valeur de ses champs."""
    mine = own if own is not None else {os.getpid(), os.getppid()}
    with opener() as bus:
        chosen = choose(list(candidates(bus, names, mine)), query)
        return full(bus, chosen.app, chosen.label, chosen.window)


def full(bus: Bus, app: App, label: str, window: Node) -> WindowView:
    """Tout ce qu'affiche `window`, avec la valeur de ses champs (jamais un mot de passe)."""
    shown = view(label, app.bus, window, bus.tree(app, window))
    fields = [e for e in shown.elements if e.kind in FIELD_KINDS][:MAX_FIELDS]
    values = {e.path: bus.text(app.bus, e.path, MAX_VALUE) for e in fields}
    return with_values(shown, values)
