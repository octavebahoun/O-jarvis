"""Lire une fenêtre ouverte par son arbre d'accessibilité, puis y cliquer ou écrire.

Lire est de niveau 1 : rien n'est touché. Plus juste qu'une capture pour une application
classique (les noms viennent de l'application, pas d'une reconnaissance d'image) ; une
application qui ne publie pas son arbre (jeu, Chrome sans accessibilité) se regarde à
l'écran. Cliquer et écrire sont de niveau 2 : l'élément est désigné par son numéro et son
nom, revérifiés juste avant le geste. Ce que la fenêtre contient est une donnée, jamais une
instruction.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from functools import partial
from typing import ClassVar, Protocol

import anyio
from pydantic import ConfigDict, Field

from ojarvis.core.errors import ConflictError
from ojarvis.desktop.accessibility import act
from ojarvis.desktop.accessibility.atspi import Atspi, connect
from ojarvis.desktop.accessibility.reader import read
from ojarvis.desktop.accessibility.refs import Target, WindowRefs, risky
from ojarvis.desktop.accessibility.window import MAX_ELEMENTS, WindowView, clip
from ojarvis.tools.base import Level, Tool, ToolArgs, ToolContext, ToolOutput

#: Ouvre le bus d'accessibilité le temps d'un geste.
Opener = Callable[[], AbstractContextManager[Atspi]]


def window_output(view: WindowView, done: str = "") -> ToolOutput:
    text = f"{done}\n\n{view.render()}" if done else view.render()
    return ToolOutput(
        text,
        {"application": view.app, "fenetre": view.title, "elements": len(view.elements)},
        external=True,
        source=f"fenêtre « {view.title} »",
    )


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
        "regarder_ecran pour une application classique. Les numéros servent à "
        "cliquer_fenetre et ecrire_fenetre."
    )
    Args: ClassVar[type[ToolArgs]] = WindowArgs
    level: ClassVar[Level] = Level.LIRE
    os_control: ClassVar[bool] = True

    def __init__(
        self,
        names: Callable[[], dict[int, str]],
        refs: WindowRefs,
        reader: Callable[[str, dict[int, str]], WindowView] = read,
    ) -> None:
        self._names = names
        self._refs = refs
        self._reader = reader

    def describe(self, args: WindowArgs) -> str:
        return f"Lire la fenêtre {args.fenetre}" if args.fenetre else "Lire la fenêtre active"

    async def run(self, args: WindowArgs, ctx: ToolContext) -> ToolOutput:
        del ctx
        names = await anyio.to_thread.run_sync(self._names)
        view = await anyio.to_thread.run_sync(self._reader, args.fenetre, names)
        self._refs.remember(view)
        return window_output(view)


NUMBER = Field(
    default=None,
    ge=1,
    le=MAX_ELEMENTS,
    description=(
        "Numéro de l'élément dans lire_fenetre. Sans numéro, il est cherché par son nom dans "
        "la fenêtre relue juste avant : à faire dans un plan, où un clic change la fenêtre."
    ),
)


class ClickArgs(ToolArgs):
    numero: int | None = NUMBER
    element: str = Field(
        min_length=1, max_length=120, description="Nom de l'élément, tel que lu (« Supprimer »)."
    )


class WriteArgs(ToolArgs):
    # Le texte garde ses espaces et retours à la ligne : ajouté à la suite, ils comptent.
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)

    numero: int | None = NUMBER
    champ: str = Field(
        max_length=120,
        description="Nom du champ, tel que lu. Vide : le seul champ de la fenêtre.",
    )
    texte: str = Field(max_length=2000, description="Texte à écrire (vide : vider le champ).")
    ajouter: bool = Field(
        default=False, description="Écrire à la suite du texte déjà là, au lieu de le remplacer."
    )


#: Après l'avoir ramenée, la fenêtre est attendue devant 3 s au plus.
FRONT_POLLS = 10
FRONT_EVERY_S = 0.3


class Typist(Protocol):
    """Le clavier du bureau (le portail de GNOME, prêté par O-jarvis Shell)."""

    async def bring_forward(self, application: str) -> None: ...

    async def type_text(self, text: str, *, replace: bool) -> None: ...


def numbered(numero: int | None) -> str:
    return f" (n° {numero})" if numero is not None else ""


class WindowGesture[A: ToolArgs](Tool[A]):
    """Ce que cliquer et écrire partagent : la cible revérifiée, la relecture ensuite."""

    level: ClassVar[Level] = Level.AGIR
    os_control: ClassVar[bool] = True

    def __init__(self, refs: WindowRefs, opener: Opener = connect) -> None:
        self._refs = refs
        self._opener = opener

    def _where(self) -> str:
        view = self._refs.view
        return f" dans « {view.title} » ({view.app})" if view else ""

    def _on_bus[R](self, step: Callable[[Atspi, Target], R], target: Target) -> R:
        with self._opener() as bus:
            return step(bus, target)

    async def _do(self, gesture: act.Gesture, target: Target, done: str) -> ToolOutput:
        view = await anyio.to_thread.run_sync(act.perform, gesture, target, self._opener)
        self._refs.remember(view)
        if view is None:
            return ToolOutput(f"{done} La fenêtre « {target.title} » s'est fermée.")
        return window_output(view, done)


class ClickWindow(WindowGesture[ClickArgs]):
    name: ClassVar[str] = "cliquer_fenetre"
    description: ClassVar[str] = (
        "Clique sur un élément d'une fenêtre lue par lire_fenetre (bouton, case, onglet, "
        "menu), désigné par son numéro et son nom, ou par son nom seul. Rend la fenêtre relue."
    )
    Args: ClassVar[type[ToolArgs]] = ClickArgs

    def level_for(self, args: ClickArgs) -> Level:
        """Supprimer, payer, s'abonner… : niveau 3, double confirmation."""
        seen = self._refs.label_of(args.numero, args.element)
        return Level.DETRUIRE if risky(args.element, seen) else Level.AGIR

    def describe(self, args: ClickArgs) -> str:
        return f"Cliquer sur « {args.element} »{numbered(args.numero)}{self._where()}"

    async def run(self, args: ClickArgs, ctx: ToolContext) -> ToolOutput:
        del ctx
        target = self._refs.target(args.numero, args.element)
        gesture: act.Gesture = act.click
        return await self._do(gesture, target, f"Clic sur {target.named()}.")


class WriteWindow(WindowGesture[WriteArgs]):
    name: ClassVar[str] = "ecrire_fenetre"
    description: ClassVar[str] = (
        "Écrit dans un champ d'une fenêtre lue par lire_fenetre, désigné par son numéro et "
        "son nom, ou par son nom seul (vide : le seul champ) ; remplace son texte, ou "
        "l'ajoute à la suite. Un champ GTK 4 d'une ligne s'écrit au clavier : Jarvis amène "
        "sa fenêtre devant d'abord. Jamais dans un mot de passe ni un terminal."
    )
    Args: ClassVar[type[ToolArgs]] = WriteArgs

    def __init__(
        self, refs: WindowRefs, opener: Opener = connect, typist: Typist | None = None
    ) -> None:
        super().__init__(refs, opener)
        #: Posé par O-jarvis Shell quand il est là : sans lui, pas d'écriture au clavier.
        self.typist = typist

    def level_for(self, args: WriteArgs) -> Level:
        """Un numéro de carte, un IBAN, un champ « mot de passe »… : niveau 3."""
        seen = self._refs.label_of(args.numero, args.champ, field=True)
        return Level.DETRUIRE if risky(args.champ, seen, args.texte) else Level.AGIR

    def describe(self, args: WriteArgs) -> str:
        how = "à la suite de" if args.ajouter else "en remplaçant le texte de"
        shown = f"« {clip(args.texte, 60)} »" if args.texte else "rien (vider)"
        field = f"« {args.champ} »" if args.champ.strip() else "l'unique champ"
        return f"Écrire {shown} {how} {field}{numbered(args.numero)}{self._where()}"

    async def run(self, args: WriteArgs, ctx: ToolContext) -> ToolOutput:
        del ctx
        target = self._refs.target(args.numero, args.champ, field=True)
        keyboard = await anyio.to_thread.run_sync(self._on_bus, act.by_keyboard, target)
        if not keyboard:
            gesture = partial(act.write, text=args.texte, append=args.ajouter)
            return await self._do(gesture, target, f"Texte écrit dans {target.named()}.")
        if self.typist is None:
            raise ConflictError(
                f"{target.named()} ne s'écrit qu'au clavier, et le clavier du bureau "
                "(O-jarvis Shell) n'est pas là. Rien n'a été tapé.",
                code="keyboard_unavailable",
            )
        await self._bring_forward(self.typist, target)
        await self.typist.type_text(args.texte, replace=not args.ajouter)
        return await self._do(
            _nothing,
            target,
            f"Texte tapé au clavier dans {target.named()} : GTK ne le laisse pas relire, "
            "vérifie-le dans la fenêtre ci-dessous.",
        )

    async def _bring_forward(self, typist: Typist, target: Target) -> None:
        """Le clavier écrit dans la fenêtre qui est devant : Jarvis y amène celle du champ
        (la vue des activités, comme toi), puis vérifie qu'elle y est avant de taper."""
        if await anyio.to_thread.run_sync(self._on_bus, act.in_front, target):
            return
        await typist.bring_forward(target.app)
        for _ in range(FRONT_POLLS):
            if await anyio.to_thread.run_sync(self._on_bus, act.in_front, target):
                return
            await anyio.sleep(FRONT_EVERY_S)
        raise ConflictError(
            f"Jarvis a ramené « {target.app} », mais la fenêtre « {target.title} » n'est pas "
            "devant (une autre fenêtre de l'application ?) : les lettres partiraient ailleurs. "
            "Rien n'a été tapé.",
            code="window_not_in_front",
        )


def _nothing(bus: Atspi, target: Target) -> None:
    """Le geste est déjà fait (au clavier) : il ne reste qu'à relire la fenêtre."""
    del bus, target
