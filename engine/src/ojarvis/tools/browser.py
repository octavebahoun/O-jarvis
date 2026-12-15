"""Outils du navigateur de Jarvis : ouvrir et lire (niveau 1), cliquer, remplir et les touches
qui agissent (niveau 2).

Ouvrir une page d'un domaine où tu es connecté utilise tes cookies : niveau 2 aussi.
"""

from __future__ import annotations

from typing import ClassVar, Literal, Self
from urllib.parse import urlsplit

from pydantic import Field, model_validator

from ojarvis.browser.page import MAX_ELEMENTS, PageView
from ojarvis.browser.session import BrowserSession
from ojarvis.tools.base import Level, Tool, ToolArgs, ToolContext, ToolOutput


def page_output(view: PageView, extra: str = "") -> ToolOutput:
    text = view.render() + (f"\n\n{extra}" if extra else "")
    return ToolOutput(
        text,
        {"url": view.url, "titre": view.title, "session": view.identity},
        external=True,
        source=view.url,
    )


class OpenArgs(ToolArgs):
    url: str = Field(min_length=8, max_length=2000, description="Adresse http(s) à ouvrir.")


class BrowserOpen(Tool[OpenArgs]):
    name: ClassVar[str] = "navigateur_ouvrir"
    description: ClassVar[str] = (
        "Ouvre une page dans le navigateur de Jarvis et rend son texte et ses éléments "
        "numérotés (boutons, liens, champs). Sur un domaine autorisé dans les réglages, la session "
        "enregistrée est utilisée : niveau 2."
    )
    Args: ClassVar[type[ToolArgs]] = OpenArgs
    level: ClassVar[Level] = Level.LIRE

    def __init__(self, session: BrowserSession) -> None:
        self._session = session

    def level_for(self, args: OpenArgs) -> Level:
        return Level.AGIR if self._session.uses_identity(args.url) else Level.LIRE

    def describe(self, args: OpenArgs) -> str:
        if self._session.uses_identity(args.url):
            host = urlsplit(args.url).hostname or args.url
            return f"Ouvrir {args.url} avec ta session (cookies de {host})"
        return f"Ouvrir {args.url} dans le navigateur de Jarvis"

    async def run(self, args: OpenArgs, ctx: ToolContext) -> ToolOutput:
        del ctx
        return page_output(await self._session.goto(args.url))


class ReadArgs(ToolArgs):
    quoi: Literal["texte", "liens", "tableaux"] = Field(
        default="texte", description="texte de la page, liste des liens, ou tableaux."
    )


class BrowserRead(Tool[ReadArgs]):
    name: ClassVar[str] = "navigateur_lire"
    description: ClassVar[str] = (
        "Relit la page ouverte dans le navigateur de Jarvis : son texte, ses liens (avec "
        "leurs adresses) ou ses tableaux."
    )
    Args: ClassVar[type[ToolArgs]] = ReadArgs
    level: ClassVar[Level] = Level.LIRE

    def __init__(self, session: BrowserSession) -> None:
        self._session = session

    def describe(self, args: ReadArgs) -> str:
        what = {"texte": "le texte", "liens": "les liens", "tableaux": "les tableaux"}[args.quoi]
        return f"Lire {what} de la page ouverte"

    async def run(self, args: ReadArgs, ctx: ToolContext) -> ToolOutput:
        del ctx
        if args.quoi == "liens":
            view, links = await self._session.links()
            lines = [f"- {link['text']} → {link['href']}" for link in links]
            return page_output(view, "Liens :\n" + ("\n".join(lines) or "(aucun)"))
        if args.quoi == "tableaux":
            view, tables = await self._session.tables()
            blocks = ["\n".join(" | ".join(row) for row in table) for table in tables if table]
            return page_output(view, "Tableaux :\n" + ("\n\n".join(blocks) or "(aucun)"))
        return page_output(await self._session.current())


NUMBER_HELP = (
    "Son numéro [n] dans la dernière lecture de la page : à donner quand deux éléments "
    "portent le même nom. Le nom est alors revérifié avant d'agir."
)


def which(name: str, number: int | None) -> str:
    return f"« {name} »" + (f" (n° {number})" if number is not None else "")


class ClickArgs(ToolArgs):
    element: str = Field(
        min_length=1,
        max_length=200,
        description="Nom visible du bouton ou du lien, tel qu'il apparaît dans la page.",
    )
    numero: int | None = Field(default=None, ge=1, le=MAX_ELEMENTS, description=NUMBER_HELP)


class BrowserClick(Tool[ClickArgs]):
    name: ClassVar[str] = "navigateur_cliquer"
    description: ClassVar[str] = "Clique sur un bouton ou un lien de la page ouverte."
    Args: ClassVar[type[ToolArgs]] = ClickArgs
    level: ClassVar[Level] = Level.AGIR

    def __init__(self, session: BrowserSession) -> None:
        self._session = session

    def describe(self, args: ClickArgs) -> str:
        return f"Cliquer sur {which(args.element, args.numero)} dans la page ouverte"

    async def run(self, args: ClickArgs, ctx: ToolContext) -> ToolOutput:
        del ctx
        return page_output(await self._session.click(args.element, args.numero))


class FillArgs(ToolArgs):
    champ: str = Field(
        min_length=1, max_length=200, description="Nom visible du champ (libellé ou indication)."
    )
    valeur: str = Field(max_length=5000, description="Texte à écrire dans le champ.")
    numero: int | None = Field(default=None, ge=1, le=MAX_ELEMENTS, description=NUMBER_HELP)


class BrowserFill(Tool[FillArgs]):
    name: ClassVar[str] = "navigateur_remplir"
    description: ClassVar[str] = (
        "Écrit un texte dans un champ de la page ouverte (jamais un mot de passe ni une carte)."
    )
    Args: ClassVar[type[ToolArgs]] = FillArgs
    level: ClassVar[Level] = Level.AGIR
    dynamic_fields: ClassVar[tuple[str, ...]] = ("valeur",)

    def __init__(self, session: BrowserSession) -> None:
        self._session = session

    def describe(self, args: FillArgs) -> str:
        value = args.valeur if len(args.valeur) <= 80 else args.valeur[:77] + "…"
        return f"Écrire « {value} » dans le champ {which(args.champ, args.numero)}"

    async def run(self, args: FillArgs, ctx: ToolContext) -> ToolOutput:
        del ctx
        view = await self._session.fill(args.champ, args.valeur, args.numero)
        return page_output(view, f"Champ « {args.champ} » rempli.")


#: Les touches permises, par leur nom en français : pas de raccourci libre (Ctrl+…).
KEYS: dict[str, str] = {
    "Entrée": "Enter",
    "Échap": "Escape",
    "Tab": "Tab",
    "Maj+Tab": "Shift+Tab",
    "Espace": "Space",
    "Retour arrière": "Backspace",
    "Flèche haut": "ArrowUp",
    "Flèche bas": "ArrowDown",
    "Flèche gauche": "ArrowLeft",
    "Flèche droite": "ArrowRight",
    "Page suivante": "PageDown",
    "Page précédente": "PageUp",
    "Début": "Home",
    "Fin": "End",
}

Key = Literal[
    "Entrée",
    "Échap",
    "Tab",
    "Maj+Tab",
    "Espace",
    "Retour arrière",
    "Flèche haut",
    "Flèche bas",
    "Flèche gauche",
    "Flèche droite",
    "Page suivante",
    "Page précédente",
    "Début",
    "Fin",
]

#: Ces touches ne font que se déplacer dans la page : elles n'envoient, ne cochent et
#: n'effacent rien. Les autres (Entrée, Espace, flèches, Retour arrière) peuvent agir.
MOVING_KEYS = frozenset(
    {"Échap", "Tab", "Maj+Tab", "Page suivante", "Page précédente", "Début", "Fin"}
)


class KeyArgs(ToolArgs):
    touche: Key = Field(description="La touche : Entrée pour valider une recherche, Échap…")
    element: str | None = Field(
        default=None,
        min_length=1,
        max_length=200,
        description="Nom de l'élément où appuyer (sinon : là où est le curseur de la page).",
    )
    numero: int | None = Field(default=None, ge=1, le=MAX_ELEMENTS, description=NUMBER_HELP)

    @model_validator(mode="after")
    def _number_with_name(self) -> Self:
        # Sur un élément précis : son numéro, et son nom revérifié au dernier moment.
        if (self.element is None) != (self.numero is None):
            raise ValueError("un élément précis se désigne par son nom et son numéro ensemble")
        return self


class BrowserKey(Tool[KeyArgs]):
    name: ClassVar[str] = "navigateur_touche"
    description: ClassVar[str] = (
        "Appuie sur une touche dans la page ouverte : Entrée pour valider une recherche ou un "
        "formulaire sans bouton, Échap pour fermer une fenêtre, Tab pour passer au champ "
        "suivant. Sur un élément précis : son nom et son numéro."
    )
    Args: ClassVar[type[ToolArgs]] = KeyArgs
    level: ClassVar[Level] = Level.AGIR

    def __init__(self, session: BrowserSession) -> None:
        self._session = session

    def level_for(self, args: KeyArgs) -> Level:
        return Level.LIRE if args.touche in MOVING_KEYS else Level.AGIR

    def describe(self, args: KeyArgs) -> str:
        where = f" sur {which(args.element, args.numero)}" if args.element else ""
        return f"Appuyer sur {args.touche}{where} dans la page ouverte"

    async def run(self, args: KeyArgs, ctx: ToolContext) -> ToolOutput:
        del ctx
        view = await self._session.press(KEYS[args.touche], args.element, args.numero)
        return page_output(view, f"Touche {args.touche} appuyée.")
