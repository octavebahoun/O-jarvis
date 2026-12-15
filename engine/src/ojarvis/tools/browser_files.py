"""Télécharger et envoyer un fichier depuis le navigateur de Jarvis (#94) : niveau 2.

Les deux touchent ton disque : un fichier y arrive, ou en sort vers un site. Chacun est
validé, puis écrit au journal (nom, taille, dossier). Le fichier téléchargé n'est jamais
ouvert ; un PDF ou un texte se lit ensuite avec `lire_fichier`, comme une page non fiable.
"""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar, Self

import anyio.to_thread
from pydantic import Field, model_validator

from ojarvis.browser.files import size_text, upload_path
from ojarvis.browser.page import MAX_ELEMENTS
from ojarvis.browser.session import BrowserSession
from ojarvis.core.errors import InvalidInputError, NotFoundError
from ojarvis.tools.base import Level, Tool, ToolArgs, ToolContext, ToolOutput
from ojarvis.tools.browser import NUMBER_HELP, page_output, which
from ojarvis.tools.guards import shown


class DownloadArgs(ToolArgs):
    element: str | None = Field(
        default=None,
        max_length=200,
        description="Nom du lien ou du bouton qui télécharge, dans la page ouverte.",
    )
    numero: int | None = Field(default=None, ge=1, le=MAX_ELEMENTS, description=NUMBER_HELP)
    url: str | None = Field(
        default=None,
        min_length=8,
        max_length=2000,
        description="Ou l'adresse http(s) du fichier lui-même (à la place d'un élément).",
    )

    @model_validator(mode="after")
    def one_source(self) -> Self:
        if (self.element is None) == (self.url is None):
            raise ValueError("Donne soit l'élément à cliquer, soit l'adresse du fichier.")
        if self.numero is not None and self.element is None:
            raise ValueError("Un numéro va avec le nom de l'élément.")
        return self


class BrowserDownload(Tool[DownloadArgs]):
    name: ClassVar[str] = "navigateur_telecharger"
    description: ClassVar[str] = (
        "Télécharge un fichier (en cliquant sur un lien ou un bouton de la page ouverte, ou à "
        "son adresse) dans Téléchargements/Jarvis, 100 Mo au plus. Le fichier n'est pas "
        "ouvert : un PDF ou un texte se lit ensuite avec lire_fichier."
    )
    Args: ClassVar[type[ToolArgs]] = DownloadArgs
    level: ClassVar[Level] = Level.AGIR

    def __init__(self, session: BrowserSession, home: Path) -> None:
        self._session = session
        self._home = home

    def describe(self, args: DownloadArgs) -> str:
        source = args.url if args.url else which(args.element or "", args.numero)
        return f"Télécharger le fichier de {source} dans Téléchargements/Jarvis"

    async def run(self, args: DownloadArgs, ctx: ToolContext) -> ToolOutput:
        del ctx
        saved = await self._session.download(args.element, args.numero, args.url)
        return ToolOutput(
            saved.describe(self._home),
            {"chemin": str(saved.path), "taille": saved.size, "type": saved.kind},
        )


class UploadArgs(ToolArgs):
    element: str = Field(
        min_length=1,
        max_length=200,
        description="Nom du champ de fichier, ou du bouton qui choisit un fichier.",
    )
    numero: int | None = Field(default=None, ge=1, le=MAX_ELEMENTS, description=NUMBER_HELP)
    chemin: str = Field(
        min_length=1,
        max_length=1000,
        description="Le fichier à envoyer, celui que l'utilisateur a désigné (~ = dossier perso).",
    )


class BrowserUpload(Tool[UploadArgs]):
    name: ClassVar[str] = "navigateur_envoyer_fichier"
    description: ClassVar[str] = (
        "Joint un fichier de ton PC à un formulaire de la page ouverte (champ de fichier ou "
        "bouton « Choisir un fichier »), sans l'envoyer : le formulaire part par un clic à "
        "part. Seulement le fichier que l'utilisateur a désigné ; jamais un dossier sensible."
    )
    Args: ClassVar[type[ToolArgs]] = UploadArgs
    level: ClassVar[Level] = Level.AGIR

    def __init__(self, session: BrowserSession, home: Path) -> None:
        self._session = session
        self._home = home

    def describe(self, args: UploadArgs) -> str:
        """Le chemin en entier, et la taille : tu vois ce qui sortirait de ton PC."""
        try:
            path = upload_path(args.chemin, self._home)
        except (InvalidInputError, NotFoundError, OSError):
            what = f"« {args.chemin} »"
        else:
            what = f"{shown(path, self._home)} ({size_text(path.stat().st_size)})"
        where = which(args.element, args.numero)
        return f"Joindre le fichier {what} par {where} dans la page ouverte"

    async def run(self, args: UploadArgs, ctx: ToolContext) -> ToolOutput:
        path = await anyio.to_thread.run_sync(upload_path, args.chemin, ctx.home)
        view = await self._session.upload(args.element, args.numero, path)
        page = page_output(view)
        # Ce qui a été joint d'abord : c'est la ligne que le journal garde.
        done = f"Fichier joint : {shown(path, ctx.home)}. Le formulaire n'est pas encore envoyé."
        return ToolOutput(f"{done}\n\n{page.text}", page.data, external=True, source=page.source)
