"""Un faux bus d'accessibilité : il répond aux vrais messages jeepney comme une application GTK.

Lecture (enfants, rôle, état, nom), actions (`GetActions`, `DoAction`) et texte (`GetText`,
`InsertText`, `SetTextContents`) : de quoi tester la couche D-Bus sans bureau.
"""

from __future__ import annotations

import itertools
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from jeepney import new_error, new_method_return
from jeepney.low_level import HeaderFields, Message

from ojarvis.desktop.accessibility import atspi
from ojarvis.desktop.accessibility.atspi import ROOT, Atspi

# États : bit n = état n (ACTIVE 1, CHECKED 4, EDITABLE 7, MULTI_LINE 17, SENSITIVE 24,
# SHOWING 25, READ_ONLY 43).
SHOWN = (1 << 24) | (1 << 25)
GREYED = 1 << 25
ACTIVE = SHOWN | (1 << 1)
CHECKED = SHOWN | (1 << 4)
EDITABLE = SHOWN | (1 << 7)
MULTI_LINE = EDITABLE | (1 << 17)
READ_ONLY = EDITABLE | (1 << 43)
TEXT_ROLES = (40, 61, 79)
UNKNOWN_METHOD = "org.freedesktop.DBus.Error.UnknownMethod"


@dataclass
class Obj:
    role: int
    name: str = ""
    states: int = SHOWN
    children: list[str] = field(default_factory=list)
    text: str = ""
    description: str = ""
    #: None : pas d'interface Action.
    actions: list[str] | None = None
    done: list[str] = field(default_factory=list)
    #: Le champ ignore ce qu'on lui écrit.
    stubborn: bool = False
    #: Un clic cache cet objet (une fenêtre qui se ferme).
    closes: str = ""
    #: Un champ GTK 4 d'une ligne : pas d'écriture par AT-SPI (EditableText), seulement le clavier.
    keyboard_only: bool = False


@dataclass
class FakeApp:
    bus: str
    name: str
    pid: int
    objects: dict[str, Obj]
    toolkit: str = "GTK"
    #: Objet → nombre de lectures de ses enfants qui reviennent vides (un arbre qui dort).
    sleeping: dict[str, int] = field(default_factory=dict)

    def parent_of(self, path: str) -> str:
        return next(
            (p for p, o in self.objects.items() if path in o.children), "/org/a11y/atspi/null"
        )


def desktop() -> list[FakeApp]:
    files = {
        ROOT: Obj(75, "files-app", 0, ["/w"]),
        "/w": Obj(23, "Mes documents", SHOWN, ["/bar", "/body", "/hidden"]),
        "/bar": Obj(39, "", SHOWN, ["/back", "/menu", "/search", "/nameless"]),
        "/back": Obj(43, "Retour", SHOWN, actions=["Click"]),
        "/menu": Obj(43, "Menu principal", SHOWN, ["/menu_toggle"], actions=[]),
        "/menu_toggle": Obj(62, "Menu principal", SHOWN, actions=["Click"]),
        "/search": Obj(79, "Rechercher", EDITABLE, text="rapport"),
        "/nameless": Obj(43, "", SHOWN),
        "/body": Obj(39, "", SHOWN, ["/back_label", "/box", "/delete", "/pwd", "/caption"]),
        "/back_label": Obj(29, "Retour", SHOWN),
        "/box": Obj(7, "Afficher les fichiers cachés", CHECKED, actions=["Toggle"]),
        "/delete": Obj(43, "Supprimer", GREYED, actions=["Click"]),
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


def refused(member: str, obj: Obj) -> bool:
    """L'objet n'a pas l'interface de cette méthode (Action, Text)."""
    if member in ("GetActions", "DoAction"):
        return obj.actions is None
    if member in ("InsertText", "SetTextContents") and obj.keyboard_only:
        return True
    return member in ("GetText", "InsertText", "SetTextContents") and obj.role not in TEXT_ROLES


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
        app = self.apps[dest]
        obj = app.objects.get(path)
        if obj is None:
            return new_error(msg, "org.freedesktop.DBus.Error.UnknownObject", "s", ("parti",))
        if refused(member, obj):
            return new_error(msg, UNKNOWN_METHOD, "s", ("interface absente",))
        signature, body = self._method(msg, app, path, obj)
        return new_method_return(msg, signature, body)

    def _method(
        self, msg: Message, app: FakeApp, path: str, obj: Obj
    ) -> tuple[str, tuple[Any, ...]]:
        member = msg.header.fields[HeaderFields.member]
        special = changed(msg, member, app, obj) or looked_up(msg, member, app, path)
        if special is not None:
            return special
        props = {"Name": ("s", obj.name), "Description": ("s", obj.description)}
        replies: dict[str, tuple[str, tuple[Any, ...]]] = {
            "GetChildren": ("a(so)", ([(app.bus, c) for c in obj.children],)),
            "GetRole": ("u", (obj.role,)),
            "GetState": ("au", ([obj.states & 0xFFFFFFFF, obj.states >> 32],)),
            "Get": ("v", (("s", obj.name),)),
            "GetAll": ("a{sv}", (props,)),
            "GetActions": ("a(sss)", ([(a, a, "") for a in obj.actions or []],)),
            "GetInterfaces": ("as", (interfaces(obj),)),
        }
        return replies[member]


Reply = tuple[str, tuple[Any, ...]]


def interfaces(obj: Obj) -> list[str]:
    names = ["org.a11y.atspi.Accessible", "org.a11y.atspi.Component"]
    if obj.actions is not None:
        names.append("org.a11y.atspi.Action")
    if obj.role in TEXT_ROLES:
        names.append("org.a11y.atspi.Text")
        if not obj.keyboard_only:
            names.append("org.a11y.atspi.EditableText")
    return names


def changed(msg: Message, member: str, app: FakeApp, obj: Obj) -> Reply | None:
    """Les méthodes qui changent l'objet : un clic (qui peut fermer une fenêtre), un texte."""
    if member == "DoAction":
        obj.done.append((obj.actions or [])[msg.body[0]])
        if obj.closes:
            app.objects[obj.closes].states = 0
        return "b", (True,)
    if member == "InsertText" and not obj.stubborn:
        at, text, _length = msg.body
        obj.text = obj.text[:at] + text + obj.text[at:]
    elif member == "SetTextContents" and not obj.stubborn:
        obj.text = msg.body[0]
    return ("b", (True,)) if member in ("InsertText", "SetTextContents") else None


def looked_up(msg: Message, member: str, app: FakeApp, path: str) -> Reply | None:
    """Les lectures qui dépendent de l'application : parent, toolkit, arbre qui dort, texte."""
    obj = app.objects[path]
    if member == "Get" and msg.body[1] == "Parent":
        return "v", (("(so)", (app.bus, app.parent_of(path))),)
    if member == "Get" and msg.body[1] == "ToolkitName":
        return "v", (("s", app.toolkit),)
    if member == "GetChildren" and app.sleeping.get(path, 0) > 0:
        app.sleeping[path] -= 1
        return "a(so)", ([],)
    if member == "GetText":
        start, end = msg.body
        return "s", (obj.text[start:] if end < 0 else obj.text[start:end],)
    return None


def opener(conn: FakeConnection) -> Any:
    @contextmanager
    def open_bus() -> Iterator[Atspi]:
        yield Atspi(conn)

    return open_bus
