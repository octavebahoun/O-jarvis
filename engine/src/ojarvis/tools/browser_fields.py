"""Outils du navigateur de Jarvis pour les champs qui ne sont pas du texte (liste déroulante,
case à cocher, niveau 2) et pour faire défiler une page longue (niveau 1)."""

from __future__ import annotations

from typing import ClassVar, Literal

from pydantic import Field

from ojarvis.browser.page import MAX_ELEMENTS
from ojarvis.browser.session import BrowserSession
from ojarvis.tools.base import Level, Tool, ToolArgs, ToolContext, ToolOutput
from ojarvis.tools.browser import NUMBER_HELP, page_output, which


class ChooseArgs(ToolArgs):
    element: str = Field(min_length=1, max_length=200, description="Nom visible de la liste.")
    valeur: str = Field(
        min_length=1, max_length=200, description="Texte de l'option à choisir, tel qu'affiché."
    )
    numero: int | None = Field(default=None, ge=1, le=MAX_ELEMENTS, description=NUMBER_HELP)


class BrowserChoose(Tool[ChooseArgs]):
    name: ClassVar[str] = "navigateur_choisir"
    description: ClassVar[str] = (
        "Choisit une option dans une liste déroulante de la page ouverte (les options sont "
        "dans la vue de la page)."
    )
    Args: ClassVar[type[ToolArgs]] = ChooseArgs
    level: ClassVar[Level] = Level.AGIR

    def __init__(self, session: BrowserSession) -> None:
        self._session = session

    def describe(self, args: ChooseArgs) -> str:
        return f"Choisir « {args.valeur} » dans la liste {which(args.element, args.numero)}"

    async def run(self, args: ChooseArgs, ctx: ToolContext) -> ToolOutput:
        del ctx
        view = await self._session.choose(args.element, args.valeur, args.numero)
        return page_output(view, f"« {args.valeur} » choisi dans « {args.element} ».")


class CheckArgs(ToolArgs):
    element: str = Field(min_length=1, max_length=200, description="Nom visible de la case.")
    coche: bool = Field(default=True, description="true pour cocher, false pour décocher.")
    numero: int | None = Field(default=None, ge=1, le=MAX_ELEMENTS, description=NUMBER_HELP)


class BrowserCheck(Tool[CheckArgs]):
    name: ClassVar[str] = "navigateur_cocher"
    description: ClassVar[str] = (
        "Coche ou décoche une case de la page ouverte, ou choisit un bouton radio."
    )
    Args: ClassVar[type[ToolArgs]] = CheckArgs
    level: ClassVar[Level] = Level.AGIR

    def __init__(self, session: BrowserSession) -> None:
        self._session = session

    def describe(self, args: CheckArgs) -> str:
        verb = "Cocher" if args.coche else "Décocher"
        return f"{verb} {which(args.element, args.numero)} dans la page ouverte"

    async def run(self, args: CheckArgs, ctx: ToolContext) -> ToolOutput:
        del ctx
        view = await self._session.check(args.element, args.coche, args.numero)
        done = "cochée" if args.coche else "décochée"
        return page_output(view, f"« {args.element} » {done}.")


class ScrollArgs(ToolArgs):
    sens: Literal["bas", "haut"] = Field(default="bas", description="Vers le bas ou le haut.")


class BrowserScroll(Tool[ScrollArgs]):
    name: ClassVar[str] = "navigateur_defiler"
    description: ClassVar[str] = (
        "Fait défiler la page ouverte d'un écran et rend le texte de l'endroit où l'on "
        "arrive : pour lire la suite d'une page longue ou faire charger la suite d'un fil. "
        "Arrête-toi quand la position dit « bas de la page atteint »."
    )
    Args: ClassVar[type[ToolArgs]] = ScrollArgs
    level: ClassVar[Level] = Level.LIRE

    def __init__(self, session: BrowserSession) -> None:
        self._session = session

    def describe(self, args: ScrollArgs) -> str:
        return f"Faire défiler la page vers le {args.sens}"

    async def run(self, args: ScrollArgs, ctx: ToolContext) -> ToolOutput:
        del ctx
        return page_output(await self._session.scroll(args.sens == "bas"))
