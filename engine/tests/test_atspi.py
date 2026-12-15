"""Accessibilité AT-SPI : lire l'arbre d'une application, agir par numéro (D-Bus simulé)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from ojarvis.core.errors import InvalidInputError, NotFoundError
from ojarvis.desktop import atspi
from ojarvis.tools.base import Level
from ojarvis.tools.desktop import ActOnElement, ElementActArgs, ReadA11yTree, TreeArgs

SHOWING = (1 << atspi.STATE_SHOWING) | (1 << atspi.STATE_VISIBLE)
ENABLED = (1 << atspi.STATE_ENABLED) | (1 << atspi.STATE_SENSITIVE)


class Node:
    def __init__(
        self,
        role: str,
        name: str = "",
        *,
        children: list[str] | None = None,
        states: int = SHOWING | ENABLED,
        actions: tuple[str, ...] = (),
        editable: bool = False,
    ) -> None:
        self.role = role
        self.name = name
        self.children = children or []
        self.states = states
        self.actions = actions
        self.editable = editable
        self.text = ""
        self.done: list[str] = []


class FakeBus:
    """Un bureau minimal : un terminal (barre de menus, menu File, bouton, champ mot de passe)."""

    def __init__(self) -> None:
        self.nodes: dict[tuple[str, str], Node] = {
            (":1.5", "/app"): Node("application", "xfce4-terminal", children=["/win"]),
            (":1.5", "/win"): Node("frame", "Terminal", children=["/bar", "/ok", "/pw", "/entry"]),
            (":1.5", "/bar"): Node("menu bar", children=["/file"]),
            (":1.5", "/file"): Node("menu", "File", children=["/newtab"], actions=("click",)),
            (":1.5", "/newtab"): Node("menu item", "Open Tab", states=ENABLED, actions=("click",)),
            (":1.5", "/ok"): Node("push button", "OK", actions=("press", "click")),
            (":1.5", "/pw"): Node("password text", "Mot de passe", editable=True),
            (":1.5", "/entry"): Node("text", "Nom", editable=True),
            (":1.9", "/app"): Node("application", "gedit", children=[]),
        }
        self.pids = {":1.5": 4242, ":1.9": 77}

    def call(  # noqa: PLR0911, PLR0912, PLR0917 - un bus simulé
        self,
        bus_name: str,
        path: str,
        interface: str,
        method: str,
        signature: str = "",
        args: tuple[Any, ...] = (),
    ) -> tuple[Any, ...]:
        del signature
        if method == "GetConnectionUnixProcessID":
            return (self.pids[args[0]],)
        if (bus_name, path) == (atspi.REGISTRY, atspi.ROOT_PATH):
            return ([(":1.5", "/app"), (":1.9", "/app")],)
        node = self.nodes[(bus_name, path)]
        if method == "GetChildren":
            return ([(bus_name, c) for c in node.children],)
        if method == "GetRoleName":
            return (node.role,)
        if method == "GetState":
            return ([node.states & 0xFFFFFFFF, node.states >> 32],)
        if method == "GetInterfaces":
            names = [atspi.ACCESSIBLE, atspi.COMPONENT]
            if node.actions:
                names.append(atspi.ACTION)
            if node.editable:
                names.append(atspi.EDITABLE_TEXT)
            return (names,)
        if method == "GetActions":
            return ([(a, "", "") for a in node.actions],)
        if method == "GetExtents":
            return ((10, 20, 30, 40),)
        if method == "DoAction":
            node.done.append(node.actions[args[0]])
            return (True,)
        if method == "GrabFocus":
            node.done.append("focus")
            return (True,)
        if method == "SetTextContents":
            node.text = args[0]
            return (True,)
        raise AssertionError(f"appel inattendu : {interface}.{method}")

    def prop(self, bus_name: str, path: str, interface: str, name: str) -> Any:
        del interface
        assert name == "Name"
        return self.nodes[(bus_name, path)].name


@pytest.fixture
def bus() -> FakeBus:
    return FakeBus()


def opener_for(bus: FakeBus) -> Any:
    @contextmanager
    def opener() -> Iterator[FakeBus]:
        yield bus

    return opener


def test_reading_numbers_menus_buttons_and_fields(bus: FakeBus) -> None:
    app = atspi.find_app(bus, "4242")
    assert app.name == "xfce4-terminal"
    snapshot = atspi.read_tree(bus, app)
    lines = [e.line() for e in snapshot.elements.values()]
    assert lines[0] == "#1 menu « File » [click] @10,20 30x40"  # le menu lui-même est numéroté
    assert lines[1].startswith("#2 menu item « Open Tab » [click]")
    assert "caché (menu fermé)" in lines[1]
    assert lines[2].startswith("#3 push button « OK »")
    assert "Terminal" in snapshot.windows
    assert "snapshot" not in snapshot.text() or snapshot.id in snapshot.text()


def test_finding_an_app_by_name_or_pid(bus: FakeBus) -> None:
    assert atspi.find_app(bus, "gedit").pid == 77
    assert atspi.find_app(bus, "Terminal").name == "xfce4-terminal"  # titre de fenêtre
    with pytest.raises(NotFoundError, match="Applications vues"):
        atspi.find_app(bus, "photoshop")


def test_clicking_rechecks_then_uses_the_action(bus: FakeBus) -> None:
    snapshot = atspi.read_tree(bus, atspi.find_app(bus, "4242"))
    result = atspi.act(bus, snapshot.elements[3], atspi.ACT_CLICK)
    assert result.ok
    assert bus.nodes[(":1.5", "/ok")].done == ["click"]  # « click » avant « press »
    # Une entrée d'un menu fermé s'active quand même.
    atspi.act(bus, snapshot.elements[2], atspi.ACT_CLICK)
    assert bus.nodes[(":1.5", "/newtab")].done == ["click"]


def test_a_changed_or_hidden_element_is_refused(bus: FakeBus) -> None:
    snapshot = atspi.read_tree(bus, atspi.find_app(bus, "4242"))
    bus.nodes[(":1.5", "/ok")].name = "Supprimer"
    with pytest.raises(atspi.StaleElementError, match="a changé"):
        atspi.act(bus, snapshot.elements[3], atspi.ACT_CLICK)
    bus.nodes[(":1.5", "/ok")].name = "OK"
    bus.nodes[(":1.5", "/ok")].states = ENABLED  # plus affiché
    with pytest.raises(atspi.StaleElementError, match="plus visible"):
        atspi.act(bus, snapshot.elements[3], atspi.ACT_CLICK)
    bus.nodes[(":1.5", "/ok")].states = SHOWING  # désactivé
    with pytest.raises(atspi.StaleElementError, match="désactivé"):
        atspi.act(bus, snapshot.elements[3], atspi.ACT_CLICK)
    assert bus.nodes[(":1.5", "/ok")].done == []


def test_typing_never_goes_into_a_password_field(bus: FakeBus) -> None:
    snapshot = atspi.read_tree(bus, atspi.find_app(bus, "4242"))
    by_role = {e.role: e for e in snapshot.elements.values()}
    with pytest.raises(InvalidInputError, match="mot de passe"):
        atspi.act(bus, by_role["password text"], atspi.ACT_TYPE, text="secret")
    assert bus.nodes[(":1.5", "/pw")].text == ""
    atspi.act(bus, by_role["text"], atspi.ACT_TYPE, text="Octave")
    assert bus.nodes[(":1.5", "/entry")].text == "Octave"


def test_snapshots_expire() -> None:
    now = [0.0]
    store = atspi.SnapshotStore(ttl=60, clock=lambda: now[0])
    snapshot = atspi.Snapshot("abc123", atspi.AppInfo(":1", "/", "x", 1), {}, [])
    store.add(snapshot)
    assert store.get("abc123") is snapshot
    now[0] = 61
    with pytest.raises(atspi.StaleElementError, match="périmé"):
        store.get("abc123")
    with pytest.raises(atspi.StaleElementError, match="inconnu"):
        store.get("zzz999")


async def test_tools_read_then_act_with_validation_levels(bus: FakeBus) -> None:
    store = atspi.SnapshotStore()
    reader = ReadA11yTree(store, opener_for(bus))
    actor = ActOnElement(store, opener_for(bus))
    assert reader.level == Level.LIRE
    assert reader.os_control
    assert actor.level == Level.AGIR
    assert actor.os_control

    listing = await reader.run(TreeArgs(), None)  # type: ignore[arg-type]
    assert "xfce4-terminal (pid 4242)" in listing.text
    out = await reader.run(TreeArgs(application="xfce4-terminal"), None)  # type: ignore[arg-type]
    assert out.external
    snapshot_id = out.data["snapshot_id"]

    args = actor.parse({"snapshot_id": snapshot_id, "numero": 1})
    assert isinstance(args, ElementActArgs)
    assert actor.describe(args) == ("Cliquer sur #1 menu « File » dans xfce4-terminal, pid 4242")
    assert actor.level_for(args) == Level.AGIR
    done = await actor.run(args, None)  # type: ignore[arg-type]
    assert done.data["ok"]
    assert "relis l'arbre" in done.text
    assert bus.nodes[(":1.5", "/file")].done == ["click"]

    bus.nodes[(":1.5", "/ok")].name = "Supprimer le profil"
    risky = await reader.run(TreeArgs(application="4242"), None)  # type: ignore[arg-type]
    numero = next(
        n
        for n, e in store.get(risky.data["snapshot_id"]).elements.items()
        if e.name.startswith("Sup")
    )
    risky_args = actor.parse({"snapshot_id": risky.data["snapshot_id"], "numero": numero})
    assert actor.level_for(risky_args) == Level.DETRUIRE

    stale = actor.parse({"snapshot_id": "inconnu00", "numero": 1})
    with pytest.raises(atspi.StaleElementError):
        await actor.run(stale, None)  # type: ignore[arg-type]


def test_a_menu_entry_recreated_when_the_menu_opens_is_found_again(bus: FakeBus) -> None:
    app = atspi.find_app(bus, "4242")
    snapshot = atspi.read_tree(bus, app)
    entry = snapshot.elements[2]
    # GTK recrée « Open Tab » sous un autre chemin quand le menu s'ouvre.
    node = bus.nodes.pop((":1.5", "/newtab"))
    node.states = SHOWING | ENABLED
    bus.nodes[(":1.5", "/newtab2")] = node
    bus.nodes[(":1.5", "/file")].children = ["/newtab2"]
    with pytest.raises(atspi.GoneElementError):
        atspi.act(bus, entry, atspi.ACT_CLICK)  # sans l'application : on ne cherche pas
    result = atspi.act(bus, entry, atspi.ACT_CLICK, app=app)
    assert result.ok
    assert node.done == ["click"]
    # Deux candidats identiques : on refuse plutôt que deviner.
    twin = Node("menu item", "Open Tab", actions=("click",))
    bus.nodes[(":1.5", "/newtab3")] = twin
    bus.nodes[(":1.5", "/file")].children = ["/newtab2", "/newtab3"]
    bus.nodes.pop((":1.5", "/newtab2"))
    bus.nodes[(":1.5", "/newtab4")] = Node("menu item", "Open Tab", actions=("click",))
    bus.nodes[(":1.5", "/file")].children = ["/newtab3", "/newtab4"]
    with pytest.raises(atspi.StaleElementError, match="plusieurs"):
        atspi.act(bus, entry, atspi.ACT_CLICK, app=app)


def test_the_number_may_be_written_like_the_list(bus: FakeBus) -> None:
    actor = ActOnElement(atspi.SnapshotStore(), opener_for(bus))
    args = actor.parse({"snapshot_id": "abcdef12", "numero": "#2"})
    assert isinstance(args, ElementActArgs)
    assert args.numero == 2
