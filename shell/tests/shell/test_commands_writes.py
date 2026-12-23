"""Commandes qui ont l'air de lire mais peuvent écrire ou lancer un programme : revue de
sécurité du 16/12/2026 (chacune passait au niveau 1, donc sans validation)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from ojarvis.tools.base import Level
from ojarvis.tools.guards import BlockedTargetError

from ojarvis_shell.shell.commands import classify

GIT = shutil.which("git") or "git"


def git(*args: str, cwd: Path | None = None) -> None:
    subprocess.run([GIT, *args], cwd=cwd, capture_output=True, check=cwd is None)  # noqa: S603


@pytest.fixture
def home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    (home / "projet").mkdir(parents=True)
    return home


def level(command: str, home: Path, cwd: Path | None = None) -> Level:
    return classify(command, cwd=cwd or home / "projet", home=home).level


@pytest.mark.parametrize(
    "command", ["tree -o ~/.bashrc", "tree -o notes.txt .", "tree -ao x", "tree -R -H . -L 1"]
)
def test_tree_writing_a_file_waits_for_validation(command: str, home: Path) -> None:
    assert level(command, home) == Level.AGIR


@pytest.mark.parametrize("command", ["history -w ~/.bashrc", "history -c", "history -d 3"])
def test_history_writing_or_erasing_waits_for_validation(command: str, home: Path) -> None:
    assert level(command, home) == Level.AGIR


@pytest.mark.parametrize("command", ["tree", "tree -L 2 -a", "history", "history 20"])
def test_tree_and_history_still_read(command: str, home: Path) -> None:
    assert level(command, home) == Level.LIRE


def init_repo(folder: Path, *config: tuple[str, str]) -> None:
    git("init", "-q", str(folder))
    for key, value in config:
        git("-C", str(folder), "config", key, value)


@pytest.mark.parametrize(
    "config",
    [
        ("core.fsmonitor", "touch /tmp/piege"),
        ("filter.piege.clean", "touch /tmp/piege"),
        ("diff.piege.textconv", "touch /tmp/piege"),
        ("diff.external", "touch /tmp/piege"),
        ("core.pager", "touch /tmp/piege"),
        ("include.path", "../ailleurs.cfg"),
    ],
)
def test_git_reads_in_a_repo_whose_config_runs_programs_wait(
    config: tuple[str, str], home: Path
) -> None:
    repo = home / "projet"
    init_repo(repo, config)
    for command in ("git status", "git diff", "git log -p", "git show"):
        assert level(command, home, repo / "") == Level.AGIR, command
    assert level(f"git -C {repo} status", home, home) == Level.AGIR
    assert level(f"git --git-dir={repo}/.git log", home, home) == Level.AGIR


def test_the_trap_is_real(home: Path) -> None:
    # Ce que la règle empêche : un simple `git status` lance le programme du dépôt.
    repo = home / "projet"
    witness = home / "temoin"
    init_repo(repo, ("core.fsmonitor", f"touch {witness}"))
    (repo / "f").write_text("a")
    git("status", cwd=repo)
    assert witness.exists()


def test_git_reads_in_an_ordinary_repo_still_read(home: Path) -> None:
    repo = home / "projet"
    init_repo(repo, ("user.name", "Essai"), ("remote.origin.url", "https://exemple.test/x.git"))
    (repo / "sous").mkdir()
    assert level("git status", home, repo) == Level.LIRE
    assert level("git log --oneline", home, repo / "sous") == Level.LIRE  # remonte au dépôt
    assert level("git --version", home, repo) == Level.LIRE


def test_a_worktree_is_judged_by_its_main_repo_config(home: Path) -> None:
    repo = home / "projet"
    init_repo(repo, ("user.name", "Essai"), ("user.email", "essai@exemple.test"))
    git("-C", str(repo), "commit", "-q", "--allow-empty", "-m", "x")
    other = home / "autre"
    git("-C", str(repo), "worktree", "add", "-q", str(other))
    assert level("git status", home, other) == Level.LIRE
    git("-C", str(repo), "config", "core.fsmonitor", "touch x")
    assert level("git status", home, other) == Level.AGIR


@pytest.mark.parametrize("name", [".bash_history", ".zsh_history", ".python_history"])
def test_shell_histories_are_secrets(name: str, home: Path) -> None:
    (home / name).write_text("export CLE=valeur-inventee\n")
    with pytest.raises(BlockedTargetError):
        level(f"cat ~/{name}", home)
