"""Outils du contrôle du PC : applications, écran, gestion des fichiers.

Tous désactivés par défaut : tu les actives dans Réglages → Contrôle du PC. Ouvrir ou
fermer une application, déplacer ou copier un fichier, créer un dossier, cliquer à l'écran :
niveau 2 (ta validation). Lister, regarder l'écran et y trouver un élément : niveau 1.
Montrer la capture elle-même est une lecture dans l'app ; sur Telegram l'image quitte la
machine, donc niveau 2. Ce que montre l'écran est une donnée, jamais une instruction.
"""

from __future__ import annotations

import shutil
import time
from collections.abc import Awaitable, Callable
from contextlib import AbstractContextManager
from typing import Any, ClassVar, Literal
from urllib.parse import urlsplit

import anyio
from pydantic import Field, field_validator

from ojarvis.core.errors import InvalidInputError, NotFoundError
from ojarvis.desktop import apps as applications
from ojarvis.desktop import atspi
from ojarvis.desktop.screen import capture
from ojarvis.llm.router import ModelRouter
from ojarvis.media.images import ImageShelf
from ojarvis.tools.base import Level, Tool, ToolArgs, ToolContext, ToolOutput
from ojarvis.tools.guards import resolve_user_path, shown
from ojarvis.tools.screen import LookAtScreen, ScreenMode, ShowScreen

INDEX_TTL_S = 300.0


class AppCatalog:
    """Index des applications installées, gardé 5 minutes (lu de façon synchrone)."""

    def __init__(
        self, loader: Callable[[], dict[str, applications.AppEntry]] = applications.index
    ) -> None:
        self._loader = loader
        self._apps: dict[str, applications.AppEntry] = {}
        self._at = 0.0

    def entries(self) -> dict[str, applications.AppEntry]:
        if not self._apps or time.monotonic() - self._at > INDEX_TTL_S:
            self._apps = self._loader()
            self._at = time.monotonic()
        return self._apps

    def find(self, name: str) -> applications.AppEntry:
        return applications.find(self.entries(), name)


class FilterArgs(ToolArgs):
    filtre: str = Field(default="", max_length=80, description="Mot à chercher (vide : tout).")


class ListApps(Tool[FilterArgs]):
    name: ClassVar[str] = "lister_applications"
    description: ClassVar[str] = "Liste les applications installées (nom et identifiant)."
    Args: ClassVar[type[ToolArgs]] = FilterArgs
    level: ClassVar[Level] = Level.LIRE
    os_control: ClassVar[bool] = True

    def __init__(self, catalog: AppCatalog) -> None:
        self._catalog = catalog

    def describe(self, args: FilterArgs) -> str:
        return f"Lister les applications{f' ({args.filtre})' if args.filtre else ''}"

    async def run(self, args: FilterArgs, ctx: ToolContext) -> ToolOutput:
        del ctx
        entries = await anyio.to_thread.run_sync(self._catalog.entries)
        wanted = args.filtre.casefold()
        names = sorted(
            e.label for e in entries.values() if not wanted or wanted in e.label.casefold()
        )
        return ToolOutput("\n".join(names[:200]) or "Aucune application.")


class NoArgs(ToolArgs):
    pass


class RunningApps(Tool[NoArgs]):
    name: ClassVar[str] = "applications_ouvertes"
    description: ClassVar[str] = "Liste les applications ouvertes en ce moment."
    Args: ClassVar[type[ToolArgs]] = NoArgs
    level: ClassVar[Level] = Level.LIRE
    os_control: ClassVar[bool] = True

    def __init__(self, catalog: AppCatalog) -> None:
        self._catalog = catalog

    def describe(self, args: NoArgs) -> str:
        del args
        return "Voir les applications ouvertes"

    async def run(self, args: NoArgs, ctx: ToolContext) -> ToolOutput:
        del args, ctx
        entries = await anyio.to_thread.run_sync(self._catalog.entries)
        running = await anyio.to_thread.run_sync(applications.running, entries)
        # Des entrées du menu partagent parfois un programme (Chrome et ses applis web).
        groups: dict[tuple[int, ...], list[applications.AppEntry]] = {}
        for entry, pids in running:
            groups.setdefault(tuple(pids), []).append(entry)
        lines = sorted(
            f"{', '.join(e.label for e in group)} — "
            f"{'même programme, ' if len(group) > 1 else ''}{len(pids)} processus"
            for pids, group in groups.items()
        )
        return ToolOutput("\n".join(lines) or "Aucune application reconnue n'est ouverte.")


class AppArgs(ToolArgs):
    nom: str = Field(min_length=1, max_length=80, description="Nom de l'application.")


class OpenApp(Tool[AppArgs]):
    name: ClassVar[str] = "ouvrir_application"
    description: ClassVar[str] = "Ouvre une application installée (par son nom)."
    Args: ClassVar[type[ToolArgs]] = AppArgs
    level: ClassVar[Level] = Level.AGIR
    os_control: ClassVar[bool] = True

    def __init__(self, catalog: AppCatalog) -> None:
        self._catalog = catalog

    def describe(self, args: AppArgs) -> str:
        try:
            return f"Ouvrir l'application {self._catalog.find(args.nom).label}"
        except NotFoundError:
            return f"Ouvrir l'application « {args.nom} »"

    async def run(self, args: AppArgs, ctx: ToolContext) -> ToolOutput:
        del ctx
        entry = self._catalog.find(args.nom)
        await applications.launch(entry)
        return ToolOutput(f"Application ouverte : {entry.name}.", {"id": entry.id})


class CloseApp(Tool[AppArgs]):
    name: ClassVar[str] = "fermer_application"
    description: ClassVar[str] = (
        "Ferme une application ouverte (elle peut te demander d'enregistrer d'abord)."
    )
    Args: ClassVar[type[ToolArgs]] = AppArgs
    level: ClassVar[Level] = Level.AGIR
    os_control: ClassVar[bool] = True

    def __init__(self, catalog: AppCatalog) -> None:
        self._catalog = catalog

    def describe(self, args: AppArgs) -> str:
        try:
            entry = self._catalog.find(args.nom)
        except NotFoundError:
            return f"Fermer l'application « {args.nom} »"
        text = f"Fermer l'application {entry.label}"
        others = applications.same_program(self._catalog.entries(), entry)
        if others:
            names = ", ".join(e.name for e in others[:3]) + (" …" if len(others) > 3 else "")
            text += f" — même programme que {names} : tout se fermera ensemble"
        return text

    async def run(self, args: AppArgs, ctx: ToolContext) -> ToolOutput:
        del ctx
        entry = self._catalog.find(args.nom)
        closed, left = await applications.close(entry)
        if left:
            return ToolOutput(
                f"{entry.name} : {closed} processus fermé(s), {left} encore ouvert(s) "
                "(peut-être une fenêtre qui demande d'enregistrer)."
            )
        return ToolOutput(f"Application fermée : {entry.name}.")


class UrlArgs(ToolArgs):
    adresse: str = Field(
        min_length=1, max_length=2000, description="Adresse web complète (http ou https)."
    )


def web_address(raw: str) -> str:
    """Seules les adresses http(s) avec un nom : jamais file:, javascript: ni une commande."""
    parts = urlsplit(raw.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise InvalidInputError("Seules les adresses http et https s'ouvrent dans ton navigateur.")
    return parts.geturl()


class OpenUrl(Tool[UrlArgs]):
    name: ClassVar[str] = "ouvrir_adresse"
    description: ClassVar[str] = (
        "Ouvre une adresse web dans le navigateur de l'utilisateur, à l'écran "
        "(une pull request, une page à lui montrer)."
    )
    Args: ClassVar[type[ToolArgs]] = UrlArgs
    level: ClassVar[Level] = Level.AGIR
    os_control: ClassVar[bool] = True

    def describe(self, args: UrlArgs) -> str:
        return f"Ouvrir {args.adresse.strip()} dans ton navigateur"

    async def run(self, args: UrlArgs, ctx: ToolContext) -> ToolOutput:
        del ctx
        url = web_address(args.adresse)
        await applications.open_url(url)
        return ToolOutput(f"Ouvert dans ton navigateur : {url}")


class MoveArgs(ToolArgs):
    source: str = Field(min_length=1, max_length=1000, description="Fichier ou dossier à déplacer.")
    destination: str = Field(min_length=1, max_length=1000, description="Nouvel emplacement.")


class MoveFile(Tool[MoveArgs]):
    name: ClassVar[str] = "deplacer_fichier"
    description: ClassVar[str] = (
        "Déplace ou renomme un fichier ou un dossier de ton dossier personnel."
    )
    Args: ClassVar[type[ToolArgs]] = MoveArgs
    level: ClassVar[Level] = Level.AGIR
    os_control: ClassVar[bool] = True

    def describe(self, args: MoveArgs) -> str:
        return f"Déplacer {args.source} vers {args.destination}"

    async def run(self, args: MoveArgs, ctx: ToolContext) -> ToolOutput:
        source = resolve_user_path(args.source, ctx.home)
        target = resolve_user_path(args.destination, ctx.home)
        if not await anyio.Path(source).exists():
            raise NotFoundError(f"Introuvable : {args.source}.")
        if await anyio.Path(target).is_dir():
            target = target / source.name
        if await anyio.Path(target).exists():
            raise InvalidInputError(f"{args.destination} existe déjà : rien n'a été écrasé.")
        await anyio.Path(target.parent).mkdir(parents=True, exist_ok=True)
        await anyio.to_thread.run_sync(shutil.move, str(source), str(target))
        return ToolOutput(
            f"Déplacé : {shown(source, ctx.home)} → {shown(target, ctx.home)}",
            {"destination": str(target)},
        )


class CopyFile(Tool[MoveArgs]):
    name: ClassVar[str] = "copier_fichier"
    description: ClassVar[str] = "Copie un fichier ou un dossier de ton dossier personnel."
    Args: ClassVar[type[ToolArgs]] = MoveArgs
    level: ClassVar[Level] = Level.AGIR
    os_control: ClassVar[bool] = True

    def describe(self, args: MoveArgs) -> str:
        return f"Copier {args.source} vers {args.destination}"

    async def run(self, args: MoveArgs, ctx: ToolContext) -> ToolOutput:
        source = resolve_user_path(args.source, ctx.home)
        target = resolve_user_path(args.destination, ctx.home)
        if not await anyio.Path(source).exists():
            raise NotFoundError(f"Introuvable : {args.source}.")
        if await anyio.Path(target).is_dir():
            target = target / source.name
        if await anyio.Path(target).exists():
            raise InvalidInputError(f"{args.destination} existe déjà : rien n'a été écrasé.")
        await anyio.Path(target.parent).mkdir(parents=True, exist_ok=True)
        if await anyio.Path(source).is_dir():
            await anyio.to_thread.run_sync(lambda: shutil.copytree(source, target, symlinks=True))
        else:
            await anyio.to_thread.run_sync(shutil.copy2, source, target)
        return ToolOutput(
            f"Copié : {shown(source, ctx.home)} → {shown(target, ctx.home)}",
            {"destination": str(target)},
        )


class DirArgs(ToolArgs):
    chemin: str = Field(min_length=1, max_length=1000, description="Dossier à créer.")


class MakeDir(Tool[DirArgs]):
    name: ClassVar[str] = "creer_dossier"
    description: ClassVar[str] = "Crée un dossier dans ton dossier personnel."
    Args: ClassVar[type[ToolArgs]] = DirArgs
    level: ClassVar[Level] = Level.AGIR
    os_control: ClassVar[bool] = True

    def describe(self, args: DirArgs) -> str:
        return f"Créer le dossier {args.chemin}"

    async def run(self, args: DirArgs, ctx: ToolContext) -> ToolOutput:
        path = resolve_user_path(args.chemin, ctx.home)
        await anyio.Path(path).mkdir(parents=True, exist_ok=True)
        return ToolOutput(f"Dossier prêt : {shown(path, ctx.home)}")


# --- accessibilité (AT-SPI) : lire l'arbre d'une application, agir par numéro ---------------

BusOpener = Callable[[], AbstractContextManager[atspi.Bus]]


class TreeArgs(ToolArgs):
    application: str = Field(
        default="",
        max_length=120,
        description=(
            "Nom de l'application (ex. « xfce4-terminal », « gedit »), mot du titre de sa "
            "fenêtre, ou son pid. Vide : liste les applications lisibles."
        ),
    )
    maximum: int = Field(
        default=120, ge=10, le=400, description="Nombre maximal d'éléments numérotés."
    )


class ReadA11yTree(Tool[TreeArgs]):
    name: ClassVar[str] = "lire_arbre_accessibilite"
    description: ClassVar[str] = (
        "Lit l'arbre d'accessibilité (AT-SPI) d'une application ouverte : ses fenêtres et ses "
        "éléments où agir (menus, entrées de menu, boutons, cases, champs, onglets), "
        "numérotés #1, #2… avec un snapshot_id. Plus fiable que l'écran : à utiliser d'abord "
        "pour cliquer dans une application. Ensuite agir_sur_element avec ce snapshot_id et "
        "le numéro. Les entrées d'un menu n'apparaissent souvent qu'une fois le menu ouvert : "
        "ouvre le menu, puis relis l'arbre pour avoir leurs numéros. Sans application : liste "
        "les applications lisibles (nom, pid, fenêtres)."
    )
    Args: ClassVar[type[ToolArgs]] = TreeArgs
    level: ClassVar[Level] = Level.LIRE
    os_control: ClassVar[bool] = True

    def __init__(self, snapshots: atspi.SnapshotStore, opener: BusOpener = atspi.open_bus):
        self._snapshots = snapshots
        self._opener = opener

    def describe(self, args: TreeArgs) -> str:
        if not args.application:
            return "Lister les applications lisibles par l'accessibilité"
        return f"Lire l'arbre d'accessibilité de « {args.application} »"

    def _read(self, args: TreeArgs) -> ToolOutput:
        with self._opener() as bus:
            if not args.application:
                apps = atspi.list_apps(bus)
                lines = [f"- {a.label()}" for a in apps]
                return ToolOutput(
                    "Applications lisibles :\n" + ("\n".join(lines) or "(aucune)"),
                    {"applications": len(apps)},
                    external=True,
                    source="accessibilite",
                )
            app = atspi.find_app(bus, args.application)
            snapshot = atspi.read_tree(bus, app, max_elements=args.maximum)
        self._snapshots.add(snapshot)
        return ToolOutput(
            snapshot.text(),
            {
                "snapshot_id": snapshot.id,
                "application": app.name,
                "pid": app.pid,
                "elements": len(snapshot.elements),
            },
            external=True,
            source="accessibilite",
        )

    async def run(self, args: TreeArgs, ctx: ToolContext) -> ToolOutput:
        del ctx
        return await anyio.to_thread.run_sync(self._read, args)


class ElementActArgs(ToolArgs):
    snapshot_id: str = Field(
        min_length=6, max_length=40, description="Le snapshot_id du relevé lu juste avant."
    )
    numero: int = Field(ge=1, le=10_000, description="Numéro #N de l'élément dans ce relevé.")

    @field_validator("numero", mode="before")
    @classmethod
    def _sans_diese(cls, value: Any) -> Any:
        # Le modèle recopie parfois « #2 » tel que la liste l'affiche.
        if isinstance(value, str):
            return value.strip().lstrip("#").strip()
        return value

    action: Literal["cliquer", "taper", "focus"] = Field(
        default="cliquer",
        description=(
            "cliquer : déclenche l'action de l'élément (ouvrir un menu, choisir une entrée, "
            "presser un bouton, cocher) ; taper : remplace le contenu d'un champ par « texte » ; "
            "focus : donne le focus."
        ),
    )
    texte: str | None = Field(
        default=None, max_length=4000, description="Texte à écrire (action « taper »)."
    )


def _short(text: str, limit: int = 60) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


class ActOnElement(Tool[ElementActArgs]):
    name: ClassVar[str] = "agir_sur_element"
    description: ClassVar[str] = (
        "Agit sur un élément d'une application désigné par son numéro dans un relevé "
        "lire_arbre_accessibilite (snapshot_id + numéro) : clic sans bouger la souris, texte "
        "dans un champ, ou focus. L'élément est revérifié juste avant ; s'il a changé, relis "
        "l'arbre. Après chaque action (un menu qui s'ouvre, une fenêtre qui change), relis "
        "l'arbre avant la suivante."
    )
    Args: ClassVar[type[ToolArgs]] = ElementActArgs
    level: ClassVar[Level] = Level.AGIR
    os_control: ClassVar[bool] = True

    def __init__(self, snapshots: atspi.SnapshotStore, opener: BusOpener = atspi.open_bus):
        self._snapshots = snapshots
        self._opener = opener

    def level_for(self, args: ElementActArgs) -> Level:
        element = self._snapshots.peek(args.snapshot_id, args.numero)
        texts = [args.texte or ""] + ([element.name] if element else [])
        if any(atspi.RISKY.search(t) for t in texts):
            return Level.DETRUIRE
        return Level.AGIR

    def describe(self, args: ElementActArgs) -> str:
        element = self._snapshots.peek(args.snapshot_id, args.numero)
        if element is None:
            target = f"l'élément #{args.numero} (relevé {args.snapshot_id})"
        else:
            snapshot_app = self._app_label(args.snapshot_id)
            target = f"#{element.number} {element.role} {element.label()}{snapshot_app}"
        if args.action == "taper":
            return f"Écrire « {_short(args.texte or '')} » dans {target}"
        if args.action == "focus":
            return f"Donner le focus à {target}"
        return f"Cliquer sur {target}"

    def _app_label(self, snapshot_id: str) -> str:
        try:
            app = self._snapshots.get(snapshot_id).app
        except InvalidInputError:
            return ""
        pid = f", pid {app.pid}" if app.pid is not None else ""
        return f" dans {app.name}{pid}"

    def _act(self, args: ElementActArgs) -> ToolOutput:
        snapshot = self._snapshots.get(args.snapshot_id)
        element = snapshot.elements.get(args.numero)
        if element is None:
            raise atspi.StaleElementError(
                f"Pas d'élément #{args.numero} dans le relevé {args.snapshot_id}."
            )
        with self._opener() as bus:
            result = atspi.act(bus, element, args.action, text=args.texte, app=snapshot.app)
        time.sleep(0.3)  # le temps qu'un menu s'ouvre ou qu'une fenêtre change
        return ToolOutput(
            result.text + ". L'application a pu changer : relis l'arbre "
            "(lire_arbre_accessibilite) avant l'action suivante.",
            {"ok": result.ok, "snapshot_id": snapshot.id, "numero": element.number},
        )

    async def run(self, args: ElementActArgs, ctx: ToolContext) -> ToolOutput:
        del ctx
        return await anyio.to_thread.run_sync(self._act, args)


def desktop_tools(
    router: ModelRouter,
    screen_mode: Callable[[], ScreenMode],
    *,
    images: ImageShelf | None = None,
    grab: Callable[[], Awaitable[bytes]] = capture,
    a11y: BusOpener = atspi.open_bus,
) -> list[Tool[Any]]:
    """Les outils du contrôle du PC. Trouver, cliquer et filmer à l'écran viennent de
    l'extension O-jarvis Shell (`ojarvis_shell.tools.screen_actions`)."""
    catalog = AppCatalog()
    shelf = images if images is not None else ImageShelf()
    snapshots = atspi.SnapshotStore()
    tools: list[Tool[Any]] = [
        ListApps(catalog),
        RunningApps(catalog),
        OpenApp(catalog),
        CloseApp(catalog),
        OpenUrl(),
        LookAtScreen(router, screen_mode, grab),
        ShowScreen(shelf, grab),
        MoveFile(),
        CopyFile(),
        MakeDir(),
        # Accessibilité : lire l'arbre d'une application, puis agir par numéro.
        ReadA11yTree(snapshots, a11y),
        ActOnElement(snapshots, a11y),
    ]
    return tools
