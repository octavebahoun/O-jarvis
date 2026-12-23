"""Lire une fenêtre par l'arbre d'accessibilité (AT-SPI), sur un faux bus D-Bus.

Le faux bus (`fake_atspi`) répond aux vrais messages jeepney : la lecture par
lots, les réponses d'erreur et le choix de la fenêtre sont testés sans bureau.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import httpx
import pytest

from ojarvis.core.errors import NotFoundError, UnavailableError
from ojarvis.desktop.accessibility import atspi
from ojarvis.desktop.accessibility.atspi import ROOT, Atspi, Node
from ojarvis.desktop.accessibility.reader import read
from ojarvis.desktop.accessibility.refs import WindowRefs
from ojarvis.desktop.accessibility.window import MAX_ELEMENTS, view
from ojarvis.tools.base import ToolContext
from ojarvis.tools.windows import ReadWindow, WindowArgs
from tests.fake_atspi import SHOWN, FakeConnection, Obj, desktop, opener


def test_the_window_lists_what_is_shown_numbered_with_its_state() -> None:
    conn = FakeConnection(desktop())
    shown = read("documents", {}, own={700}, opener=opener(conn))
    text = shown.render()
    assert text.splitlines()[0] == "Fenêtre « Mes documents » (files-app)"
    assert [(e.ref, e.kind, e.label) for e in shown.elements] == [
        (1, "bouton", "Retour"),
        (2, "bouton", "Menu principal"),  # son bouton bascule interne n'est pas répété
        (3, "champ", "Rechercher"),
        (4, "case", "Afficher les fichiers cachés"),
        (5, "bouton", "Supprimer"),
        (6, "mot de passe", "Mot de passe"),
    ]
    assert "- [3] champ « Rechercher » : « rapport »" in text
    assert "- [4] case « Afficher les fichiers cachés » : cochée" in text
    assert "- [5] bouton « Supprimer » : grisé" in text
    # Jamais la valeur d'un mot de passe ; ni un objet caché, ni un bouton sans nom.
    assert "secret" not in text
    assert "Fantôme" not in text
    # Un texte qui répète le nom d'un bouton n'est pas redit ; les autres le sont.
    assert shown.texts == ["3 éléments"]


def test_without_a_name_the_active_window_is_read_but_never_jarvis_itself() -> None:
    conn = FakeConnection(desktop())
    shown = read("", {600: "Terminal"}, own={700}, opener=opener(conn))
    assert (shown.app, shown.title) == ("Terminal", "Terminal — serveur")
    assert shown.elements[0].line() == "- [1] onglet « serveur » : ouvert"
    # Par son nom de menu aussi.
    assert read("terminal", {600: "Terminal"}, own={700}, opener=opener(conn)).app == "Terminal"


def test_an_unknown_window_says_which_ones_are_open() -> None:
    apps = desktop()
    conn = FakeConnection(apps)
    with pytest.raises(NotFoundError) as unknown:
        read("tableur", {}, own={700}, opener=opener(conn))
    assert unknown.value.code == "window_not_found"
    assert "files-app « Mes documents »" in unknown.value.message
    assert "O-jarvis" not in unknown.value.message
    # Rien au premier plan (Jarvis mis à part) : il faut dire laquelle.
    apps[1].objects["/t"].states = SHOWN
    with pytest.raises(NotFoundError) as none:
        read("", {}, own={700}, opener=opener(conn))
    assert none.value.code == "window_unknown"


def test_calls_go_out_in_batches_and_a_dead_object_is_skipped() -> None:
    apps = desktop()
    # Un objet détruit entre GetChildren et sa lecture : réponse d'erreur, ignorée.
    apps[0].objects["/bar"].children.append("/gone")
    conn = FakeConnection(apps, silent={"/menu_toggle"})
    bus = Atspi(conn)
    app = next(a for a in bus.applications() if a.name == "files-app")
    assert app.pid == 500
    window = next(n for n in bus.top(app) if n.name == "Mes documents")
    nodes = bus.tree(app, window)
    paths = {n.path for n in nodes}
    assert "/gone" not in paths
    assert "/menu_toggle" not in paths  # resté sans réponse : abandonné, pas attendu
    assert "/ghost" not in paths  # sous un objet caché : pas lu du tout
    assert {"/back", "/search", "/caption"} <= paths
    assert bus.text(app.bus, "/back", 50) == ""  # pas un champ : réponse d'erreur


def test_large_windows_are_cut(monkeypatch: pytest.MonkeyPatch) -> None:
    buttons = [Node(f"/b{i}", "/w", i, 43, f"Bouton {i}", "", SHOWN) for i in range(200)]
    window = Node("/w", ROOT, 0, 23, "Grande", "", SHOWN)
    shown = view("app", ":1.9", window, [window, *buttons])
    assert len(shown.elements) == MAX_ELEMENTS
    assert f"(liste coupée à {MAX_ELEMENTS} éléments)" in shown.render()
    empty = view("Chrome", ":1.9", window, [window])
    assert "ne publie pas son arbre d'accessibilité" in empty.render()
    monkeypatch.setattr(atspi, "MAX_NODES", 3)
    bus = Atspi(FakeConnection(desktop()))
    app = next(a for a in bus.applications() if a.name == "files-app")
    top = next(n for n in bus.top(app) if n.name == "Mes documents")
    assert len(bus.tree(app, top)) == 3


def test_no_accessibility_bus_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken() -> str:
        raise OSError("pas de bus")

    monkeypatch.setattr(atspi, "bus_address", broken)
    with pytest.raises(UnavailableError) as missing, atspi.connect():
        pass
    assert missing.value.code == "atspi_unavailable"


async def test_the_tool_marks_the_window_as_data() -> None:
    ctx = ToolContext(http=cast(httpx.AsyncClient, None), secret=lambda _: None, home=Path("/"))
    conn = FakeConnection(desktop())

    def reader(query: str, names: dict[int, str]) -> Any:
        return read(query, names, own={700}, opener=opener(conn))

    tool = ReadWindow(lambda: {500: "Fichiers"}, WindowRefs(), reader)
    assert tool.describe(WindowArgs()) == "Lire la fenêtre active"
    out = await tool.run(WindowArgs(fenetre="fichiers"), ctx)
    assert out.external is True
    assert out.source == "fenêtre « Mes documents »"
    assert out.data == {"application": "Fichiers", "fenetre": "Mes documents", "elements": 6}


def test_chrome_and_electron_are_woken_by_reading_and_waited_for() -> None:
    apps = desktop()
    apps[0].toolkit = "Chromium"
    apps[0].sleeping = {"/w": 3}  # trois lectures vides, puis l'arbre se remplit
    for n in range(8):  # assez d'éléments pour une fenêtre éveillée
        apps[0].objects[f"/b{n}"] = Obj(43, f"Onglet {n}", SHOWN)
        apps[0].objects["/bar"].children.append(f"/b{n}")
    waits: list[float] = []
    shown = read(
        "documents", {}, own={700}, opener=opener(FakeConnection(apps)), sleep=waits.append
    )
    assert len(shown.elements) == 14
    assert shown.hint == ""
    assert waits == [0.5] * 4  # vide, vide, plein, plein : stable

    apps = desktop()
    apps[0].toolkit = "Chromium"
    apps[0].sleeping = {"/w": 100}
    waits.clear()
    mute = read("documents", {}, own={700}, opener=opener(FakeConnection(apps)), sleep=waits.append)
    assert len(waits) == 16  # 8 s au plus
    assert "après 8 s d'attente" in mute.render()
    assert "relancer_lisible" in mute.hint
    assert "regarder_ecran" in mute.hint


def test_a_small_gtk_window_is_not_waited_for() -> None:
    waits: list[float] = []
    shown = read(
        "terminal", {}, own={700}, opener=opener(FakeConnection(desktop())), sleep=waits.append
    )
    assert len(shown.elements) == 1
    assert waits == []


def test_a_window_that_is_still_opening_is_waited_for() -> None:
    apps = desktop()
    apps[0].sleeping = {ROOT: 3}  # l'application vient d'être lancée : pas encore de fenêtre
    waits: list[float] = []
    conn = FakeConnection(apps)
    shown = read("documents", {}, own={700}, opener=opener(conn), sleep=waits.append)
    assert shown.title == "Mes documents"
    assert waits == [0.5] * 3
    waits.clear()
    with pytest.raises(NotFoundError):
        read("tableur", {}, own={700}, opener=opener(conn), sleep=waits.append)
    assert len(waits) == 10  # 5 s au plus
