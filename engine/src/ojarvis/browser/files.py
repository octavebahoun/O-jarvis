"""Télécharger et envoyer des fichiers depuis le navigateur de Jarvis (#94).

- Un fichier téléchargé atterrit dans `Téléchargements/Jarvis`, 100 Mo au plus ; un nom
  déjà pris n'écrase rien (« rapport (2).pdf »). Hors de `navigateur_telecharger`, tout
  téléchargement est annulé : une page ne dépose rien sur ton disque toute seule.
- Le fichier n'est jamais ouvert ni exécuté : Jarvis dit son nom, sa taille et son type.
  Un PDF ou un texte peut ensuite être lu (`lire_fichier`), comme une page web non fiable.
- Envoyer : un fichier de ton dossier personnel, hors dossiers sensibles, désigné par toi.
"""

from __future__ import annotations

import contextlib
import mimetypes
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import anyio
import anyio.to_thread

from ojarvis.browser.page import _by_name, _field_by_name
from ojarvis.core.errors import InvalidInputError, NotFoundError
from ojarvis.tools.guards import resolve_user_path, shown

MAX_DOWNLOAD_BYTES = 100 * 1024 * 1024
MAX_UPLOAD_BYTES = 100 * 1024 * 1024
MAX_NAME = 120
#: Le temps qu'un clic a pour lancer un téléchargement ou ouvrir le choix d'un fichier.
START_TIMEOUT_MS = 15_000

_UNSAFE = re.compile(r"[\x00-\x1f\x7f/\\]")
_XDG_DOWNLOAD = re.compile(r'^XDG_DOWNLOAD_DIR="(.+)"\s*$', re.MULTILINE)

#: Les types que Jarvis sait nommer ; les autres gardent leur extension.
_KINDS = {
    "application/pdf": "PDF",
    "application/zip": "archive ZIP",
    "image/png": "image PNG",
    "image/jpeg": "image JPEG",
    "text/csv": "tableau CSV",
    "text/plain": "texte",
    "application/json": "JSON",
}


def download_dir(home: Path) -> Path:
    """`Téléchargements/Jarvis` : le dossier des téléchargements de ton bureau (son nom suit
    ta langue, lu dans `~/.config/user-dirs.dirs`), puis un sous-dossier à Jarvis."""
    base = home / "Downloads"
    try:
        found = _XDG_DOWNLOAD.search((home / ".config/user-dirs.dirs").read_text("utf-8"))
    except OSError:
        found = None
    if found:
        raw = found.group(1).replace("$HOME", str(home))
        if raw.startswith("/"):
            base = Path(raw)
    try:
        return resolve_user_path(str(base / "Jarvis"), home)
    except InvalidInputError:  # un dossier de téléchargements hors du dossier personnel
        return resolve_user_path(str(home / "Downloads" / "Jarvis"), home)


def safe_name(suggested: str) -> str:
    """Le nom proposé par le site, sans chemin, ni caractère de contrôle, ni point en tête
    (un fichier caché), ni longueur démesurée."""
    name = _UNSAFE.sub("_", suggested.rsplit("/", 1)[-1]).strip().lstrip(".").strip()
    if len(name) > MAX_NAME:
        stem, dot, suffix = name.rpartition(".")
        name = (stem[: MAX_NAME - len(suffix) - 1] + dot + suffix) if dot else name[:MAX_NAME]
    return name or "fichier"


def free_path(folder: Path, name: str) -> Path:
    """Un chemin libre : « rapport.pdf », sinon « rapport (2).pdf », « rapport (3).pdf »…"""
    candidate = folder / name
    stem, suffix = candidate.stem, candidate.suffix
    number = 2
    while candidate.exists():
        candidate = folder / f"{stem} ({number}){suffix}"
        number += 1
    return candidate


def kind_of(path: Path) -> str:
    mime, _ = mimetypes.guess_type(path.name)
    if mime in _KINDS:
        return _KINDS[mime]
    return f"fichier {path.suffix.lstrip('.').upper()}" if path.suffix else "fichier"


def size_text(size: int) -> str:
    if size < 1024:
        return f"{size} octets"
    if size < 1024 * 1024:
        return f"{size / 1024:.0f} Ko"
    return f"{size / 1024 / 1024:.1f} Mo".replace(".", ",")


@dataclass(frozen=True, slots=True)
class Saved:
    path: Path
    size: int
    kind: str

    def describe(self, home: Path) -> str:
        return (
            f"Fichier téléchargé : {shown(self.path, home)} ({size_text(self.size)}, "
            f"{self.kind}). Jarvis ne l'a pas ouvert."
        )


async def go_to_file(page: Any, address: str) -> None:
    """Aller à l'adresse d'un fichier : Chromium lève « Download is starting », attendu."""
    with contextlib.suppress(Exception):
        await page.goto(address, timeout=START_TIMEOUT_MS)


def _timed_out(exc: Exception) -> bool:
    return "Timeout" in type(exc).__name__ or "Timeout" in str(exc)


async def fetch(page: Any, trigger: Callable[[], Awaitable[Any]], folder: Path) -> Saved:
    """Fait le geste `trigger` (un clic, une adresse) et range le téléchargement qu'il lance."""
    try:
        async with page.expect_download(timeout=START_TIMEOUT_MS) as started:
            await trigger()
        download = await started.value
    except Exception as exc:
        if not _timed_out(exc):
            raise
        raise NotFoundError(
            "Aucun téléchargement n'a démarré : ce n'est pas un lien vers un fichier.",
            code="no_download",
        ) from None
    return await save(download, folder)


async def save(download: Any, folder: Path) -> Saved:
    """Range un téléchargement terminé dans `folder`, ou le supprime s'il est trop gros."""
    failure = await download.failure()
    if failure:
        raise NotFoundError(f"Le téléchargement a échoué ({failure}).", code="download_failed")
    temporary = anyio.Path(await download.path())
    size = (await temporary.stat()).st_size
    if size > MAX_DOWNLOAD_BYTES:
        await download.delete()
        raise InvalidInputError(
            f"Fichier trop gros ({size_text(size)}, 100 Mo au plus) : il a été supprimé.",
            code="download_too_big",
        )
    await anyio.Path(folder).mkdir(parents=True, exist_ok=True)
    target = await anyio.to_thread.run_sync(
        free_path, folder, safe_name(download.suggested_filename)
    )
    await download.save_as(target)
    await download.delete()
    return Saved(target, size, kind_of(target))


def upload_path(raw: str, home: Path) -> Path:
    """Le fichier à envoyer : dans ton dossier personnel, hors dossiers sensibles, un vrai
    fichier (pas un dossier), 100 Mo au plus."""
    path = resolve_user_path(raw, home)
    if not path.is_file():
        raise NotFoundError(f"Fichier introuvable : {shown(path, home)}.", code="file_missing")
    if path.stat().st_size > MAX_UPLOAD_BYTES:
        raise InvalidInputError("Fichier trop gros pour être envoyé (100 Mo au plus).")
    return path


#: L'élément est-il un champ de fichier (`<input type=file>`) ?
_FILE_INPUT_JS = "(el) => el.tagName === 'INPUT' && (el.type || '').toLowerCase() === 'file'"


async def file_target(page: Any, target: str) -> Any:
    """Le champ de fichier qui porte ce libellé, sinon le bouton de ce nom qui en choisit un
    (un champ de fichier est souvent caché derrière un bouton « Choisir un fichier »)."""
    try:
        return await _field_by_name(page, target)
    except NotFoundError:
        return await _by_name(page, target)


async def attach(page: Any, element: Any, path: Path) -> None:
    """Joint `path` par un champ de fichier, ou par le bouton qui ouvre le choix d'un
    fichier (la fenêtre de choix est interceptée : rien d'autre n'est choisi)."""
    if await element.evaluate(_FILE_INPUT_JS):
        await element.set_input_files(path)
        return
    try:
        async with page.expect_file_chooser(timeout=START_TIMEOUT_MS) as chooser:
            await element.click()
    except Exception as exc:
        if not _timed_out(exc):
            raise
        raise InvalidInputError(
            "Cet élément n'ouvre pas le choix d'un fichier : rien n'a été envoyé.",
            code="not_a_file_field",
        ) from None
    await (await chooser.value).set_files(path)
