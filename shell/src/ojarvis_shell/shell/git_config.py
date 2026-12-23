"""La config d'un dépôt peut lancer un programme, même pour une simple lecture.

`git status` lance `core.fsmonitor` et les filtres (`filter.*.clean`) ; `git diff`, `log -p`
et `show` lancent `diff.external` et les convertisseurs (`diff.*.textconv`). Un dépôt reçu
en archive (son `.git/config` compris) peut donc faire lancer n'importe quoi à un `git status`.
Ta config globale (~/.gitconfig) reste la tienne : seule celle du dépôt est lue ici.
"""

from __future__ import annotations

import re
from pathlib import Path

#: Clés qui lancent un programme, ou en font lire d'autres (include). Comparées en minuscules,
#: telles qu'écrites dans le fichier (nom de section, puis clé).
RISKY_KEY = re.compile(
    r"^\s*(fsmonitor|textconv|clean|smudge|process|command|external|pager|editor|"
    r"sshcommand|program|askpass)\s*=",
    re.IGNORECASE | re.MULTILINE,
)
RISKY_SECTION = re.compile(
    r"^\s*\[\s*(include|includeif|filter|alias|pager)\b", re.IGNORECASE | re.MULTILINE
)
#: Au plus tant de dossiers remontés pour trouver le dépôt.
MAX_DEPTH = 40
#: Une config plus grosse n'est pas lue : on la tient pour risquée.
MAX_BYTES = 256 * 1024


def _git_dir(start: Path) -> Path | None:
    """Le dossier `.git` du dépôt qui contient `start` (un `.git` fichier : son `gitdir:`)."""
    folder = start
    for _ in range(MAX_DEPTH):
        marker = folder / ".git"
        if marker.is_dir():
            return marker
        if marker.is_file():
            text = marker.read_text(encoding="utf-8", errors="replace")
            found = re.match(r"\s*gitdir:\s*(.+)", text)
            if found is None:
                return marker  # illisible : lu comme une config, donc risqué
            target = Path(found.group(1).strip())
            return target if target.is_absolute() else (folder / target)
        if folder.parent == folder:
            return None
        folder = folder.parent
    return None


def runs_programs(start: Path, git_dir: Path | None = None) -> str | None:
    """Pourquoi la config du dépôt qui contient `start` (ou du `git_dir` donné par
    --git-dir) peut lancer un programme, sinon None."""
    try:
        git_dir = git_dir.resolve() if git_dir is not None else _git_dir(start.resolve())
        if git_dir is None:
            return None
        if git_dir.is_file():
            configs = [git_dir]
        else:
            configs = [git_dir / "config", git_dir / "config.worktree"]
        commondir = git_dir / "commondir"
        if commondir.is_file():  # un worktree : la config est celle du dépôt principal
            common = Path(commondir.read_text(encoding="utf-8").strip())
            configs.append((common if common.is_absolute() else git_dir / common) / "config")
        for config in configs:
            if not config.is_file():
                continue
            if config.stat().st_size > MAX_BYTES:
                return "la config de ce dépôt est trop grosse pour être vérifiée"
            text = config.read_text(encoding="utf-8", errors="replace")
            found = RISKY_KEY.search(text) or RISKY_SECTION.search(text)
            if found is not None:
                return f"la config de ce dépôt peut lancer un programme ({found.group(1)})"
    except OSError:
        return "la config de ce dépôt n'a pas pu être vérifiée"
    return None
