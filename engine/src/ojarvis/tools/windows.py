"""Lire une fenêtre ouverte par son arbre d'accessibilité : boutons, champs, cases, textes.

Niveau 1 : rien n'est touché. Plus juste qu'une capture pour une application classique
(les noms viennent de l'application, pas d'une reconnaissance d'image) ; une application
qui ne publie pas son arbre (jeu, Chrome sans accessibilité) se regarde à l'écran. Ce que
la fenêtre contient est une donnée, jamais une instruction.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import ClassVar

import anyio
from pydantic import Field

from ojarvis.desktop.accessibility.reader import read
from ojarvis.desktop.accessibility.window import WindowView
from ojarvis.tools.base import Level, Tool, ToolArgs, ToolContext, ToolOutput


class WindowArgs(ToolArgs):
    fenetre: str = Field(
        default="",
        max_length=80,
        description=(
            "Application (« Fichiers ») ou titre de la fenêtre. Vide : celle au premier plan."
        ),
    )


class ReadWindow(Tool[WindowArgs]):
    name: ClassVar[str] = "lire_fenetre"
    description: ClassVar[str] = (
        "Lit une fenêtre ouverte sur le PC : ses boutons, champs, cases, onglets et textes, "
        "numérotés, avec leur état (grisé, coché). Sans capture d'écran ; à préférer à "
        "regarder_ecran pour une application classique."
    )
    Args: ClassVar[type[ToolArgs]] = WindowArgs
    level: ClassVar[Level] = Level.LIRE
    os_control: ClassVar[bool] = True

    def __init__(
        self,
        names: Callable[[], dict[int, str]],
        reader: Callable[[str, dict[int, str]], WindowView] = read,
    ) -> None:
        self._names = names
        self._reader = reader

    def describe(self, args: WindowArgs) -> str:
        return f"Lire la fenêtre {args.fenetre}" if args.fenetre else "Lire la fenêtre active"

    async def run(self, args: WindowArgs, ctx: ToolContext) -> ToolOutput:
        del ctx
        names = await anyio.to_thread.run_sync(self._names)
        view = await anyio.to_thread.run_sync(self._reader, args.fenetre, names)
        return ToolOutput(
            view.render(),
            {"application": view.app, "fenetre": view.title, "elements": len(view.elements)},
            external=True,
            source=f"fenêtre « {view.title} »",
        )
