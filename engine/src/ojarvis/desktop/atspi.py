"""Accessibilité AT-SPI en D-Bus pur (jeepney) : lire l'arbre d'une application, y agir.

Le bus d'accessibilité n'est pas le bus de session : son adresse se demande à
org.a11y.Bus.GetAddress (elle n'est pas forcément sous XDG_RUNTIME_DIR). Rien ici ne
passe par le bac à sable : ces appels tournent dans le moteur, après ta validation pour agir.

- read_tree parcourt l'arbre d'une application (nom ou pid), numérote les éléments où agir
  (boutons, menus, entrées de menu, champs, onglets, liens…) et garde le relevé en mémoire
  sous un snapshot_id.
- act retrouve l'élément d'un relevé, revérifie qu'il est toujours là (même rôle, même nom,
  actif) et seulement alors déclenche son action (Action.DoAction), écrit dans un champ
  (EditableText) ou lui donne le focus (Component.GrabFocus). Pas de coordonnées : la
  souris ne bouge pas.

Le texte d'un champ mot de passe n'est jamais lu, et Jarvis n'y tape jamais.
"""

from __future__ import annotations

import re
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Protocol

from ojarvis.core.errors import InvalidInputError, NotFoundError, UnavailableError
from ojarvis.core.logs import get_logger

log = get_logger(__name__)

REGISTRY = "org.a11y.atspi.Registry"
ROOT_PATH = "/org/a11y/atspi/accessible/root"
NULL_PATH = "/org/a11y/atspi/null"
ACCESSIBLE = "org.a11y.atspi.Accessible"
ACTION = "org.a11y.atspi.Action"
COMPONENT = "org.a11y.atspi.Component"
EDITABLE_TEXT = "org.a11y.atspi.EditableText"
CALL_TIMEOUT_S = 2.0

#: Un relevé reste utilisable 10 minutes : le temps que tu valides le plan. Chaque action
#: revérifie de toute façon l'élément juste avant d'agir.
SNAPSHOT_TTL_S = 600.0
MAX_SNAPSHOTS = 20
MAX_NODES = 2500
MAX_DEPTH = 40

# États AT-SPI (AtspiStateType) : un bit par état, sur deux entiers de 32 bits.
STATE_CHECKED = 4
STATE_DEFUNCT = 6
STATE_EDITABLE = 7
STATE_ENABLED = 8
STATE_FOCUSED = 12
STATE_PRESSED = 20
STATE_SELECTED = 23
STATE_SENSITIVE = 24
STATE_SHOWING = 25
STATE_VISIBLE = 30

#: Rôles où l'on agit : numérotés. « menu » en fait partie (le « Fichier » d'une barre de
#: menus est un menu, pas une entrée de menu).
INTERACTIVE_ROLES = frozenset(
    {
        "push button",
        "button",
        "toggle button",
        "radio button",
        "check box",
        "menu",
        "menu item",
        "check menu item",
        "radio menu item",
        "tearoff menu item",
        "page tab",
        "link",
        "text",
        "entry",
        "password text",
        "spin button",
        "combo box",
        "slider",
        "list item",
        "tree item",
        "icon",
        "push button menu",
        "toggle button menu",
    }
)
#: Conteneurs : jamais numérotés même s'ils exposent une action.
CONTAINER_ROLES = frozenset(
    {
        "application",
        "frame",
        "window",
        "dialog",
        "filler",
        "panel",
        "scroll pane",
        "viewport",
        "layered pane",
        "split pane",
        "menu bar",
        "tool bar",
        "status bar",
        "page tab list",
        "separator",
        "label",
        "unknown",
        "invalid",
    }
)
MENU_ROLES = frozenset({"menu", "menu bar", "popup menu"})
WINDOW_ROLES = frozenset({"frame", "window", "dialog", "alert", "file chooser"})
PASSWORD_ROLE = "password text"  # noqa: S105 - un rôle AT-SPI, pas un secret
#: Actions qui « cliquent », dans l'ordre de préférence.
CLICK_ACTIONS = ("click", "press", "activate", "toggle", "jump", "open", "select")


class A11yError(UnavailableError):
    code = "a11y_unavailable"


class StaleElementError(InvalidInputError):
    """Le relevé est périmé ou l'élément a changé : relire l'arbre avant d'agir."""

    code = "a11y_stale"


class GoneElementError(StaleElementError):
    """L'objet n'existe plus (GTK recrée les entrées d'un menu quand il s'ouvre)."""


class Bus(Protocol):
    """Ce dont on a besoin d'une connexion D-Bus au bus d'accessibilité."""

    def call(  # noqa: PLR0917 - la forme d'un appel D-Bus
        self,
        bus_name: str,
        path: str,
        interface: str,
        method: str,
        signature: str = "",
        args: tuple[Any, ...] = (),
    ) -> tuple[Any, ...]: ...

    def prop(self, bus_name: str, path: str, interface: str, name: str) -> Any: ...


class JeepneyBus:
    """Connexion bloquante au bus d'accessibilité (jeepney)."""

    def __init__(self, connection: Any) -> None:
        self._connection = connection

    def call(  # noqa: PLR0917 - la forme d'un appel D-Bus
        self,
        bus_name: str,
        path: str,
        interface: str,
        method: str,
        signature: str = "",
        args: tuple[Any, ...] = (),
    ) -> tuple[Any, ...]:
        from jeepney import DBusAddress, new_method_call  # noqa: PLC0415
        from jeepney.wrappers import unwrap_msg  # noqa: PLC0415

        address = DBusAddress(path, bus_name=bus_name, interface=interface)
        message = new_method_call(address, method, signature or None, args)
        reply = self._connection.send_and_get_reply(message, timeout=CALL_TIMEOUT_S)
        return tuple(unwrap_msg(reply))

    def prop(self, bus_name: str, path: str, interface: str, name: str) -> Any:
        (variant,) = self.call(
            bus_name, path, "org.freedesktop.DBus.Properties", "Get", "ss", (interface, name)
        )
        return variant[1]


def bus_address() -> str:
    """Adresse du bus d'accessibilité, demandée au bus de session."""
    from jeepney import DBusAddress, new_method_call  # noqa: PLC0415
    from jeepney.io.blocking import open_dbus_connection  # noqa: PLC0415
    from jeepney.wrappers import DBusErrorResponse, unwrap_msg  # noqa: PLC0415

    try:
        with open_dbus_connection(bus="SESSION") as session:
            bus = DBusAddress("/org/a11y/bus", bus_name="org.a11y.Bus", interface="org.a11y.Bus")
            reply = session.send_and_get_reply(
                new_method_call(bus, "GetAddress"), timeout=CALL_TIMEOUT_S
            )
            (address,) = unwrap_msg(reply)
    except (OSError, TimeoutError, KeyError, DBusErrorResponse) as exc:
        raise A11yError(
            "Bus d'accessibilité introuvable : l'accessibilité du bureau est-elle activée ?"
        ) from exc
    if not address:
        raise A11yError("Le bus d'accessibilité n'a pas d'adresse.")
    return str(address)


@contextmanager
def open_bus() -> Iterator[Bus]:
    from jeepney.io.blocking import open_dbus_connection  # noqa: PLC0415

    address = bus_address()
    try:
        connection = open_dbus_connection(bus=address)
    except OSError as exc:
        raise A11yError("Connexion au bus d'accessibilité impossible.") from exc
    try:
        yield JeepneyBus(connection)
    finally:
        connection.close()


# --- lecture -------------------------------------------------------------------------------


def _states(bus: Bus, bus_name: str, path: str) -> set[int]:
    (words,) = bus.call(bus_name, path, ACCESSIBLE, "GetState")
    found: set[int] = set()
    for word_index, word in enumerate(words):
        for bit in range(32):
            if word & (1 << bit):
                found.add(word_index * 32 + bit)
    return found


def _children(bus: Bus, bus_name: str, path: str) -> list[tuple[str, str]]:
    (children,) = bus.call(bus_name, path, ACCESSIBLE, "GetChildren")
    return [(str(b), str(p)) for b, p in children if p != NULL_PATH]


def _name(bus: Bus, bus_name: str, path: str) -> str:
    return str(bus.prop(bus_name, path, ACCESSIBLE, "Name") or "")


def _role(bus: Bus, bus_name: str, path: str) -> str:
    (role,) = bus.call(bus_name, path, ACCESSIBLE, "GetRoleName")
    return str(role)


def _interfaces(bus: Bus, bus_name: str, path: str) -> list[str]:
    (names,) = bus.call(bus_name, path, ACCESSIBLE, "GetInterfaces")
    return [str(n) for n in names]


def _actions(bus: Bus, bus_name: str, path: str) -> list[str]:
    (actions,) = bus.call(bus_name, path, ACTION, "GetActions")
    return [str(a[0]) for a in actions if str(a[0])]


def _extents(bus: Bus, bus_name: str, path: str) -> tuple[int, int, int, int] | None:
    try:
        (box,) = bus.call(bus_name, path, COMPONENT, "GetExtents", "u", (0,))
    except Exception:
        return None
    x, y, w, h = (int(v) for v in box)
    return (x, y, w, h)


def _pid(bus: Bus, bus_name: str) -> int | None:
    try:
        (pid,) = bus.call(
            "org.freedesktop.DBus",
            "/org/freedesktop/DBus",
            "org.freedesktop.DBus",
            "GetConnectionUnixProcessID",
            "s",
            (bus_name,),
        )
    except Exception:
        return None
    return int(pid)


@dataclass(frozen=True)
class AppInfo:
    bus_name: str
    path: str
    name: str
    pid: int | None
    windows: tuple[str, ...] = ()

    def label(self) -> str:
        pid = f" (pid {self.pid})" if self.pid is not None else ""
        titles = " ; ".join(f"« {t} »" for t in self.windows[:3]) if self.windows else ""
        return f"{self.name or '(sans nom)'}{pid}{' — ' + titles if titles else ''}"


def list_apps(bus: Bus) -> list[AppInfo]:
    apps: list[AppInfo] = []
    for bus_name, path in _children(bus, REGISTRY, ROOT_PATH):
        try:
            name = _name(bus, bus_name, path)
            windows = []
            for child_bus, child_path in _children(bus, bus_name, path)[:10]:
                title = _name(bus, child_bus, child_path)
                if title:
                    windows.append(title)
        except Exception:  # noqa: S112 - une application qui ne répond pas est ignorée
            continue
        apps.append(AppInfo(bus_name, path, name, _pid(bus, bus_name), tuple(windows)))
    return apps


def find_app(bus: Bus, wanted: str) -> AppInfo:
    apps = list_apps(bus)
    wanted = wanted.strip()
    if wanted.isdigit():
        matches = [a for a in apps if a.pid == int(wanted)]
    else:
        key = wanted.casefold()
        exact = [a for a in apps if a.name.casefold() == key]
        matches = exact or [
            a
            for a in apps
            if key in a.name.casefold() or any(key in w.casefold() for w in a.windows)
        ]
    if not matches:
        known = "\n".join(f"- {a.label()}" for a in apps) or "(aucune)"
        raise NotFoundError(
            f"Aucune application accessible ne correspond à « {wanted} ». Applications vues :\n"
            + known
        )
    if len(matches) > 1:
        listed = "\n".join(f"- {a.label()}" for a in matches)
        raise InvalidInputError(
            f"Plusieurs applications correspondent à « {wanted} » : précise le pid.\n{listed}"
        )
    return matches[0]


@dataclass(frozen=True)
class Element:
    number: int
    bus_name: str
    path: str
    role: str
    name: str
    actions: tuple[str, ...]
    rect: tuple[int, int, int, int] | None
    showing: bool
    enabled: bool
    checked: bool
    editable: bool
    in_menu: bool
    window: str

    def label(self) -> str:
        return f"« {self.name} »" if self.name else "(sans nom)"

    def line(self) -> str:
        name = f" {self.label()}"
        actions = f" [{', '.join(self.actions)}]" if self.actions else ""
        rect = ""
        if self.rect is not None and self.showing:
            x, y, w, h = self.rect
            rect = f" @{x},{y} {w}x{h}"
        flags = []
        if not self.showing:
            flags.append("caché (menu fermé)" if self.in_menu else "caché")
        if not self.enabled:
            flags.append("désactivé")
        if self.checked:
            flags.append("coché")
        if self.editable:
            flags.append("modifiable")
        extra = f" — {', '.join(flags)}" if flags else ""
        return f"#{self.number} {self.role}{name}{actions}{rect}{extra}"


@dataclass
class Snapshot:
    id: str
    app: AppInfo
    elements: dict[int, Element]
    windows: list[str]
    created: float = field(default_factory=time.monotonic)
    at: str = field(default_factory=lambda: time.strftime("%H:%M:%S"))
    truncated: bool = False

    def text(self) -> str:
        head = [
            f"Relevé d'accessibilité {self.id} ({self.at}) — {self.app.label()}",
            "Fenêtres : " + (" ; ".join(f"« {w} »" for w in self.windows) or "aucune"),
            f"{len(self.elements)} élément(s) numéroté(s) :",
        ]
        body = [e.line() for e in self.elements.values()]
        tail = []
        if self.truncated:
            tail.append("(liste tronquée : précise l'application ou augmente le maximum)")
        tail.append(
            "Pour agir : agir_sur_element avec ce snapshot_id et le numéro #N. Les entrées "
            "d'un menu fermé sont listées (cachées) : un plan peut ouvrir le menu puis cliquer "
            "l'entrée avec les numéros de ce même relevé. Après une action, relis l'arbre."
        )
        return "\n".join(head + body + tail)


class SnapshotStore:
    """Les derniers relevés, en mémoire seulement."""

    def __init__(
        self, ttl: float = SNAPSHOT_TTL_S, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._ttl = ttl
        self._clock = clock
        self._items: dict[str, Snapshot] = {}
        self._lock = threading.Lock()

    def add(self, snapshot: Snapshot) -> None:
        with self._lock:
            snapshot.created = self._clock()
            self._items[snapshot.id] = snapshot
            while len(self._items) > MAX_SNAPSHOTS:
                self._items.pop(next(iter(self._items)))

    def get(self, snapshot_id: str) -> Snapshot:
        with self._lock:
            snapshot = self._items.get(snapshot_id.strip())
            if snapshot is None:
                raise StaleElementError(
                    f"Relevé {snapshot_id} inconnu : relis l'arbre (lire_arbre_accessibilite)."
                )
            if self._clock() - snapshot.created > self._ttl:
                self._items.pop(snapshot.id, None)
                raise StaleElementError(
                    f"Relevé {snapshot_id} périmé : relis l'arbre (lire_arbre_accessibilite)."
                )
            return snapshot

    def peek(self, snapshot_id: str, number: int) -> Element | None:
        """Pour décrire une action sans lever d'erreur."""
        with self._lock:
            snapshot = self._items.get(snapshot_id.strip())
        return snapshot.elements.get(number) if snapshot else None


def _numbered(role: str, actions: list[str], interfaces: list[str]) -> bool:
    if role in CONTAINER_ROLES:
        return False
    if role in INTERACTIVE_ROLES:
        return True
    return bool(actions) or EDITABLE_TEXT in interfaces


def read_tree(bus: Bus, app: AppInfo, *, max_elements: int = 120) -> Snapshot:  # noqa: PLR0912
    """Parcourt l'arbre de l'application et numérote les éléments où agir."""
    elements: dict[int, Element] = {}
    windows: list[str] = []
    visited = 0
    truncated = False
    # Pile : (bus, chemin, profondeur, dans un menu, fenêtre)
    stack: list[tuple[str, str, int, bool, str]] = [
        (b, p, 1, False, "") for b, p in reversed(_children(bus, app.bus_name, app.path))
    ]
    while stack:
        bus_name, path, depth, in_menu, window = stack.pop()
        visited += 1
        if visited > MAX_NODES or len(elements) >= max_elements:
            truncated = True
            break
        try:
            role = _role(bus, bus_name, path)
            name = _name(bus, bus_name, path)
            states = _states(bus, bus_name, path)
        except Exception:  # noqa: S112 - un élément disparu en cours de route
            continue
        if STATE_DEFUNCT in states:
            continue
        showing = STATE_SHOWING in states
        if depth == 1 and role in WINDOW_ROLES:
            window = name
            if showing or STATE_VISIBLE in states:
                windows.append(name or role)
        # Hors d'un menu, une branche cachée n'est pas parcourue (onglets en arrière-plan…).
        if not showing and not in_menu and depth > 1:
            continue
        try:
            interfaces = _interfaces(bus, bus_name, path)
        except Exception:
            interfaces = []
        actions: list[str] = []
        if ACTION in interfaces:
            try:
                actions = _actions(bus, bus_name, path)
            except Exception:
                actions = []
        if _numbered(role, actions, interfaces):
            number = len(elements) + 1
            elements[number] = Element(
                number=number,
                bus_name=bus_name,
                path=path,
                role=role,
                # Un champ mot de passe : seulement son libellé, jamais son contenu.
                name=name,
                actions=tuple(actions),
                rect=_extents(bus, bus_name, path) if COMPONENT in interfaces else None,
                showing=showing,
                enabled=STATE_ENABLED in states or STATE_SENSITIVE in states,
                checked=STATE_CHECKED in states,
                editable=EDITABLE_TEXT in interfaces and role != PASSWORD_ROLE,
                in_menu=in_menu,
                window=window,
            )
        if depth >= MAX_DEPTH:
            continue
        try:
            children = _children(bus, bus_name, path)
        except Exception:  # noqa: S112
            continue
        child_in_menu = in_menu or role in MENU_ROLES
        for child_bus, child_path in reversed(children):
            stack.append((child_bus, child_path, depth + 1, child_in_menu, window))
    return Snapshot(
        id=uuid.uuid4().hex[:12],
        app=app,
        elements=elements,
        windows=windows,
        truncated=truncated,
    )


# --- action --------------------------------------------------------------------------------

ACT_CLICK = "cliquer"
ACT_TYPE = "taper"
ACT_FOCUS = "focus"


def pick_action(actions: tuple[str, ...] | list[str], wanted: str | None = None) -> int:
    lowered = [a.casefold() for a in actions]
    if wanted:
        if wanted.casefold() in lowered:
            return lowered.index(wanted.casefold())
        available = ", ".join(actions) or "aucune"
        raise InvalidInputError(
            f"Action « {wanted} » absente ; actions de l'élément : {available}."
        )
    for candidate in CLICK_ACTIONS:
        if candidate in lowered:
            return lowered.index(candidate)
    if actions:
        return 0
    raise InvalidInputError("Cet élément n'a aucune action : on ne peut pas cliquer dessus.")


def recheck(bus: Bus, element: Element) -> set[int]:
    """L'élément est-il toujours le même, présent et actif ? Sinon : relire l'arbre."""
    try:
        role = _role(bus, element.bus_name, element.path)
        name = _name(bus, element.bus_name, element.path)
        states = _states(bus, element.bus_name, element.path)
    except Exception as exc:
        raise GoneElementError(
            f"#{element.number} a disparu (fenêtre fermée ?) : relis l'arbre."
        ) from exc
    if STATE_DEFUNCT in states:
        raise GoneElementError(f"#{element.number} a disparu : relis l'arbre.")
    if role != element.role or name != element.name:
        raise StaleElementError(
            f"#{element.number} a changé (était {element.role} « {element.name} », "
            f"maintenant {role} « {name} ») : relis l'arbre avant d'agir."
        )
    if STATE_ENABLED not in states and STATE_SENSITIVE not in states:
        raise StaleElementError(f"#{element.number} « {element.name} » est désactivé.")
    # Une entrée de menu fermé peut s'activer ; un autre élément caché, non.
    if STATE_SHOWING not in states and not element.in_menu:
        raise StaleElementError(
            f"#{element.number} « {element.name} » n'est plus visible : relis l'arbre."
        )
    return states


@dataclass(frozen=True)
class ActResult:
    text: str
    ok: bool


def relocate(bus: Bus, app: AppInfo, element: Element) -> Element:
    """Retrouve un élément recréé (même rôle, même nom, même fenêtre) : un seul candidat,
    sinon on refuse et il faut relire l'arbre."""
    fresh = read_tree(bus, app, max_elements=400)
    same = [
        e
        for e in fresh.elements.values()
        if e.role == element.role and e.name == element.name and e.bus_name == element.bus_name
    ]
    if len(same) > 1:
        same = [e for e in same if e.window == element.window]
    if len(same) != 1:
        raise StaleElementError(
            f"#{element.number} « {element.name} » a disparu"
            + (" et plusieurs éléments lui ressemblent" if same else "")
            + " : relis l'arbre (lire_arbre_accessibilite)."
        )
    return same[0]


def act(
    bus: Bus,
    element: Element,
    kind: str,
    *,
    text: str | None = None,
    action_name: str | None = None,
    app: AppInfo | None = None,
) -> ActResult:
    numero = element.number
    try:
        recheck(bus, element)
    except GoneElementError:
        if app is None:
            raise
        # Un menu qui s'ouvre recrée ses entrées : on retrouve la même, revérifiée.
        element = relocate(bus, app, element)
        recheck(bus, element)
    target = f"#{numero} {element.role} {element.label()}"
    if kind == ACT_CLICK:
        actions = _actions(bus, element.bus_name, element.path)
        index = pick_action(actions, action_name)
        (done,) = bus.call(element.bus_name, element.path, ACTION, "DoAction", "i", (index,))
        verb = actions[index]
        return ActResult(
            f"Action « {verb} » faite sur {target}"
            + ("" if done else " (l'application a répondu « non fait »)"),
            bool(done),
        )
    if kind == ACT_FOCUS:
        (done,) = bus.call(element.bus_name, element.path, COMPONENT, "GrabFocus")
        return ActResult(f"Focus donné à {target}", bool(done))
    if kind == ACT_TYPE:
        if element.role == PASSWORD_ROLE:
            raise InvalidInputError("Jarvis ne tape jamais dans un champ mot de passe.")
        if text is None:
            raise InvalidInputError("Le texte à taper manque.")
        if EDITABLE_TEXT not in _interfaces(bus, element.bus_name, element.path):
            raise InvalidInputError(f"{target} n'est pas un champ où écrire.")
        try:
            bus.call(element.bus_name, element.path, COMPONENT, "GrabFocus")
        except Exception:
            log.debug("a11y_focus_failed", path=element.path)
        (done,) = bus.call(
            element.bus_name, element.path, EDITABLE_TEXT, "SetTextContents", "s", (text,)
        )
        return ActResult(
            f"Texte écrit dans {target} ({len(text)} caractères)"
            + ("" if done else " (l'application a répondu « non fait »)"),
            bool(done),
        )
    raise InvalidInputError(f"Action inconnue : {kind}.")


#: Ce qui engage ou détruit : niveau 3 (double confirmation), comme dans Chrome.
RISKY = re.compile(
    r"pa(?:y|yer|iement)|achet|achat|command|checkout|\bbuy|order|purchase|abonn|subscri"
    r"|supprim|effac|delete|remove|résili|virement|transf|mot de passe|password|carte|card"
    r"|cvv|cvc|iban|bancaire|formater|vider la corbeille|empty trash",
    re.IGNORECASE,
)
