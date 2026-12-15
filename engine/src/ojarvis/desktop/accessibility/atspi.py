"""Le bus d'accessibilité, en appels D-Bus directs (jeepney, synchrone : à lancer dans un fil).

Le bus de session donne l'adresse d'un bus à part (`org.a11y.Bus.GetAddress`), où chaque
application publie ses objets. Le cache des applications (`Cache.GetItems`) n'est pas
complet (GTK 4 n'y met pas les boutons de sa barre) : l'arbre d'une fenêtre est donc
parcouru, niveau par niveau, ses appels envoyés par lots sans attendre chaque réponse. On ne
descend pas sous un objet caché, et le parcours est borné.
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from ojarvis.core.errors import UnavailableError

ACCESSIBLE = "org.a11y.atspi.Accessible"
APPLICATION_IFACE = "org.a11y.atspi.Application"
TEXT = "org.a11y.atspi.Text"
PROPERTIES = "org.freedesktop.DBus.Properties"
REGISTRY = "org.a11y.atspi.Registry"
ROOT = "/org/a11y/atspi/accessible/root"
TIMEOUT_S = 3.0
#: Appels envoyés d'un coup : assez pour ne pas attendre, trop peu pour saturer le bus.
BATCH = 240
#: Au-delà, une fenêtre est trop grosse pour être lue (une page web entière, par exemple).
MAX_NODES = 2500
SHOWING = 25
APPLICATION = 75
UNREACHABLE = (
    "L'accessibilité du bureau ne répond pas : la session n'a pas de bus AT-SPI "
    "(paquet at-spi2-core absent, ou bureau sans prise en charge)."
)


@dataclass(frozen=True)
class Node:
    """Un objet de l'arbre : un bouton, un champ, un texte, une fenêtre."""

    path: str
    parent: str
    index: int
    role: int
    name: str
    description: str
    #: Les deux mots de 32 bits d'AT-SPI réunis : le bit n est l'état n.
    states: int

    def has(self, state: int) -> bool:
        return bool(self.states >> state & 1)


@dataclass(frozen=True)
class App:
    """Une application présente sur le bus : son nom de bus, son nom AT-SPI, son processus."""

    bus: str
    name: str
    pid: int | None
    #: « GTK », « Qt », « Chromium » (Chrome et les applis Electron), « Gecko » (Firefox)…
    toolkit: str = ""


@dataclass(frozen=True)
class Call:
    bus: str
    path: str
    iface: str
    method: str
    sig: str | None = None
    body: tuple[Any, ...] = ()


def states(words: list[int] | tuple[int, ...]) -> int:
    low, high = (*words, 0, 0)[:2]
    return int(low) | int(high) << 32


class Atspi:
    """Une connexion au bus d'accessibilité. Créée par `connect()`."""

    def __init__(self, connection: Any) -> None:
        self._c = connection

    def many(self, calls: list[Call]) -> list[Any]:
        """Les réponses de `calls`, dans l'ordre ; une exception à la place d'une réponse
        d'erreur (objet détruit, méthode absente). Envoyés par lots, sans attendre."""
        from jeepney import DBusAddress, new_method_call  # noqa: PLC0415
        from jeepney.low_level import HeaderFields  # noqa: PLC0415
        from jeepney.wrappers import unwrap_msg  # noqa: PLC0415

        results: list[Any] = []
        for start in range(0, len(calls), BATCH):
            chunk = calls[start : start + BATCH]
            serials: dict[int, int] = {}
            for i, call in enumerate(chunk):
                address = DBusAddress(call.path, bus_name=call.bus, interface=call.iface)
                serial = next(self._c.outgoing_serial)
                self._c.send(new_method_call(address, call.method, call.sig, call.body), serial)
                serials[serial] = i
            got: list[Any] = [TimeoutError("pas de réponse")] * len(chunk)
            deadline = time.monotonic() + TIMEOUT_S
            while serials:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                try:
                    message = self._c.receive(timeout=left)
                except TimeoutError:
                    break
                i = serials.pop(message.header.fields.get(HeaderFields.reply_serial, -1), -1)
                if i < 0:
                    continue  # un signal, ou la réponse d'un appel abandonné
                try:
                    got[i] = unwrap_msg(message)
                except Exception as exc:  # réponse d'erreur D-Bus
                    got[i] = exc
            results.extend(got)
        return results

    def one(self, call: Call) -> tuple[Any, ...]:
        (result,) = self.many([call])
        if isinstance(result, Exception):
            raise result
        return tuple(result)

    def applications(self) -> list[App]:
        apps = self.one(Call(REGISTRY, ROOT, ACCESSIBLE, "GetChildren"))[0]
        names = self.many([_get(bus, path, "Name") for bus, path in apps])
        pids = self.many(
            [
                Call(
                    "org.freedesktop.DBus",
                    "/org/freedesktop/DBus",
                    "org.freedesktop.DBus",
                    "GetConnectionUnixProcessID",
                    "s",
                    (bus,),
                )
                for bus, _path in apps
            ]
        )
        toolkits = self.many(
            [
                Call(bus, path, PROPERTIES, "Get", "ss", (APPLICATION_IFACE, "ToolkitName"))
                for bus, path in apps
            ]
        )
        out = []
        for (bus, _path), name, pid, kit in zip(apps, names, pids, toolkits, strict=True):
            if isinstance(name, Exception):
                continue  # une application partie entre-temps
            out.append(
                App(
                    bus,
                    str(name[0][1]),
                    None if isinstance(pid, Exception) else pid[0],
                    "" if isinstance(kit, Exception) else str(kit[0][1]),
                )
            )
        return out

    def _read(self, bus: str, todo: list[tuple[str, str, int]]) -> list[Node]:
        """Les objets `todo` (chemin, parent, rang), lus en trois appels chacun."""
        calls = []
        for path, _parent, _index in todo:
            calls += [
                Call(bus, path, PROPERTIES, "GetAll", "s", (ACCESSIBLE,)),
                Call(bus, path, ACCESSIBLE, "GetRole"),
                Call(bus, path, ACCESSIBLE, "GetState"),
            ]
        replies = self.many(calls)
        out = []
        for n, (path, parent, index) in enumerate(todo):
            props, role, state = replies[3 * n : 3 * n + 3]
            if any(isinstance(r, Exception) for r in (props, role, state)):
                continue  # un objet détruit pendant la lecture
            values = {key: value for key, (_sig, value) in props[0].items()}
            out.append(
                Node(
                    path=path,
                    parent=parent,
                    index=index,
                    role=int(role[0]),
                    name=str(values.get("Name", "")),
                    description=str(values.get("Description", "")),
                    states=states(state[0]),
                )
            )
        return out

    def _children(self, bus: str, nodes: list[Node]) -> list[tuple[str, str, int]]:
        replies = self.many([Call(bus, n.path, ACCESSIBLE, "GetChildren") for n in nodes])
        todo = []
        for node, reply in zip(nodes, replies, strict=True):
            if not isinstance(reply, Exception):
                todo += [(child, node.path, i) for i, (_b, child) in enumerate(reply[0])]
        return todo

    def top(self, app: App) -> list[Node]:
        """Les objets de premier niveau d'une application : ses fenêtres, sans tout lire."""
        root = Node(ROOT, "", -1, APPLICATION, app.name, "", 0)
        return self._read(app.bus, self._children(app.bus, [root]))

    def tree(self, app: App, window: Node) -> list[Node]:
        """Tout ce qui est affiché dans `window`, niveau par niveau, borné à MAX_NODES."""
        out = [window]
        level = [window]
        while level and len(out) < MAX_NODES:
            todo = self._children(app.bus, [n for n in level if n.has(SHOWING)])
            level = self._read(app.bus, todo[: MAX_NODES - len(out)])
            out += level
        return out

    def node(self, bus: str, path: str) -> Node | None:
        """Un objet relu tel qu'il est maintenant ; None s'il n'existe plus."""
        found = self._read(bus, [(path, "", -1)])
        return found[0] if found else None

    def parent(self, bus: str, path: str) -> str | None:
        try:
            return str(self.one(_get(bus, path, "Parent"))[0][1][1])
        except Exception:  # un objet détruit
            return None

    def text(self, bus: str, path: str, limit: int) -> str:
        """Le texte d'un champ (interface Text), coupé à `limit` caractères."""
        try:
            value = self.one(Call(bus, path, TEXT, "GetText", "ii", (0, limit)))[0]
        except Exception:  # un champ sans texte lisible
            return ""
        return str(value)[:limit]


def _get(bus: str, path: str, name: str) -> Call:
    return Call(bus, path, PROPERTIES, "Get", "ss", (ACCESSIBLE, name))


def bus_address() -> str:
    from jeepney import DBusAddress, new_method_call  # noqa: PLC0415
    from jeepney.io.blocking import open_dbus_connection  # noqa: PLC0415
    from jeepney.wrappers import unwrap_msg  # noqa: PLC0415

    bus = DBusAddress("/org/a11y/bus", bus_name="org.a11y.Bus", interface="org.a11y.Bus")
    with open_dbus_connection(bus="SESSION") as session:
        reply = session.send_and_get_reply(new_method_call(bus, "GetAddress"), timeout=TIMEOUT_S)
        return str(unwrap_msg(reply)[0])


@contextlib.contextmanager
def connect() -> Iterator[Atspi]:
    """Le bus d'accessibilité, ouvert le temps d'une lecture."""
    try:
        from jeepney.io.blocking import open_dbus_connection  # noqa: PLC0415

        connection = open_dbus_connection(bus=bus_address())
    except Exception as exc:  # pas de D-Bus, pas d'AT-SPI, autre système
        raise UnavailableError(UNREACHABLE, code="atspi_unavailable") from exc
    try:
        yield Atspi(connection)
    finally:
        connection.close()
