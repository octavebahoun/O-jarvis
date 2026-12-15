"""Lire une fenêtre par l'arbre d'accessibilité (AT-SPI), sur un faux bus D-Bus.

Le faux bus répond aux vrais messages jeepney comme une application GTK : la lecture par
lots, les réponses d'erreur et le choix de la fenêtre sont testés sans bureau.
"""

from __future__ import annotations

import itertools
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from jeepney import new_error, new_method_return
from jeepney.low_level import HeaderFields, Message

from ojarvis.core.errors import NotFoundError, UnavailableError
from ojarvis.desktop.accessibility import atspi
from ojarvis.desktop.accessibility.atspi import ROOT, Atspi, Node
from ojarvis.desktop.accessibility.reader import read
from ojarvis.desktop.accessibility.window import MAX_ELEMENTS, view
from ojarvis.tools.base import ToolContext
from ojarvis.tools.windows import ReadWindow, WindowArgs

# États : bit n = état n (ACTIVE 1, CHECKED 4, EDITABLE 7, FOCUSED 12, SENSITIVE 24,
# SHOWING 25).
SHOWN = (1 << 24) | (1 << 25)
GREYED = 1 << 25
ACTIVE = SHOWN | (1 << 1)
CHECKED = SHOWN | (1 << 4)
EDITABLE = SHOWN | (1 << 7)


@dataclass
class Obj:
    role: int
    name: str = ""
    states: int = SHOWN
    children: list[str] = field(default_factory=list)
    text: str = ""
    description: str = ""


@dataclass
class FakeApp:
    bus: str
    name: str
    pid: int
    objects: dict[str, Obj]


def desktop() -> list[FakeApp]:
    files = {
        ROOT: Obj(75, "files-app", 0, ["/w"]),
        "/w": Obj(23, "Mes documents", SHOWN, ["/bar", "/body", "/hidden"]),
        "/bar": Obj(39, "", SHOWN, ["/back", "/menu", "/search", "/nameless"]),
        "/back": Obj(43, "Retour", SHOWN),
        "/menu": Obj(43, "Menu principal", SHOWN, ["/menu_toggle"]),
        "/menu_toggle": Obj(62, "Menu principal", SHOWN),
        "/search": Obj(79, "Rechercher", EDITABLE, text="rapport"),
        "/nameless": Obj(43, "", SHOWN),
        "/body": Obj(39, "", SHOWN, ["/back_label", "/box", "/delete", "/pwd", "/caption"]),
        "/back_label": Obj(29, "Retour", SHOWN),
        "/box": Obj(7, "Afficher les fichiers cachés", CHECKED),
        "/delete": Obj(43, "Supprimer", GREYED),
        "/pwd": Obj(40, "Mot de passe", EDITABLE, text="secret"),
        "/caption": Obj(29, "3 éléments", SHOWN),
        "/hidden": Obj(39, "", 0, ["/ghost"]),
        "/ghost": Obj(43, "Fantôme", SHOWN),
    }
    term = {
        ROOT: Obj(75, "term-app", 0, ["/t"]),
        "/t": Obj(69, "Terminal — serveur", ACTIVE, ["/tab"]),
        "/tab": Obj(37, "serveur", SHOWN | (1 << 23)),
    }
    own = {
        ROOT: Obj(75, "o-jarvis", 0, ["/j"]),
        "/j": Obj(69, "O-jarvis", ACTIVE),
    }
    return [
        FakeApp(":1.5", "files-app", 500, files),
        FakeApp(":1.6", "term-app", 600, term),
        FakeApp(":1.7", "o-jarvis", 700, own),
    ]


class FakeConnection:
    """Répond aux messages jeepney comme le bus d'accessibilité."""

    def __init__(self, apps: list[FakeApp], *, silent: set[str] | None = None) -> None:
        self.apps = {a.bus: a for a in apps}
        self.outgoing_serial = itertools.count(1)
        self.inbox: deque[Message] = deque()
        self.sent = 0
        self.silent = silent or set()

    def send(self, message: Message, serial: int) -> None:
        self.sent += 1
        message.header.serial = serial
        reply = self._answer(message)
        if reply is not None:
            self.inbox.append(reply)

    def receive(self, *, timeout: float | None = None) -> Message:
        del timeout
        if not self.inbox:
            raise TimeoutError
        return self.inbox.popleft()

    def _answer(self, msg: Message) -> Message | None:
        f = msg.header.fields
        dest, path, member = (
            f[HeaderFields.destination],
            f[HeaderFields.path],
            f[HeaderFields.member],
        )
        if member == "GetConnectionUnixProcessID":
            app = self.apps.get(msg.body[0])
            return new_method_return(msg, "u", (app.pid,)) if app else None
        if dest == atspi.REGISTRY:
            kids = [(bus, ROOT) for bus in self.apps]
            return new_method_return(msg, "a(so)", (kids,))
        if path in self.silent:
            return None
        obj = self.apps[dest].objects.get(path)
        if obj is None:
            return new_error(msg, "org.freedesktop.DBus.Error.UnknownObject", "s", ("parti",))
        return self._method(msg, member, dest, obj)

    def _method(self, msg: Message, member: str, dest: str, obj: Obj) -> Message:
        if member == "GetText" and obj.role not in (40, 79):
            return new_error(msg, "org.freedesktop.DBus.Error.UnknownMethod", "s", ("non",))
        props = {"Name": ("s", obj.name), "Description": ("s", obj.description)}
        replies: dict[str, tuple[str, tuple[Any, ...]]] = {
            "GetChildren": ("a(so)", ([(dest, c) for c in obj.children],)),
            "GetRole": ("u", (obj.role,)),
            "GetState": ("au", ([obj.states & 0xFFFFFFFF, obj.states >> 32],)),
            "Get": ("v", (("s", obj.name),)),
            "GetAll": ("a{sv}", (props,)),
            "GetText": ("s", (obj.text,)),
        }
        signature, body = replies[member]
        return new_method_return(msg, signature, body)


def opener(conn: FakeConnection) -> Any:
    @contextmanager
    def open_bus() -> Iterator[Atspi]:
        yield Atspi(conn)

    return open_bus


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

    tool = ReadWindow(lambda: {500: "Fichiers"}, reader)
    assert tool.describe(WindowArgs()) == "Lire la fenêtre active"
    out = await tool.run(WindowArgs(fenetre="fichiers"), ctx)
    assert out.external is True
    assert out.source == "fenêtre « Mes documents »"
    assert out.data == {"application": "Fichiers", "fenetre": "Mes documents", "elements": 6}
