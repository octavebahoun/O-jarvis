"""Agir sur un élément d'une fenêtre lue : cliquer, écrire (synchrone : à lancer dans un fil).

Un élément se désigne par son numéro ET son nom, tirés de la dernière lecture. Juste avant
d'agir, il est relu : même nom, même nature, affiché, pas grisé, et toujours dans la même
fenêtre ; sinon rien n'est fait. Le geste passe par les actions de l'application
(`Action.DoAction`, `EditableText`), jamais par des coordonnées : sous Wayland, les
positions qu'AT-SPI donne sont peu fiables. Sans action de clic, le clic à l'écran
(`cliquer_ecran`, portail du bureau) reste le recours.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import replace

from ojarvis.core.errors import ConflictError, NotFoundError, UpstreamError
from ojarvis.desktop.accessibility.atspi import ROOT, App, Atspi, Call, Node, connect
from ojarvis.desktop.accessibility.reader import full
from ojarvis.desktop.accessibility.refs import Target
from ojarvis.desktop.accessibility.window import (
    ACTIVE,
    EDITABLE,
    READ_ONLY,
    SENSITIVE,
    SHOWING,
    WindowView,
    clip,
    fold,
    kind_of,
    label_of,
    view,
)

ACTION = "org.a11y.atspi.Action"
ACCESSIBLE = "org.a11y.atspi.Accessible"
EDITABLE_TEXT = "org.a11y.atspi.EditableText"
TEXT = "org.a11y.atspi.Text"
MULTI_LINE = 17
#: Un champ de plusieurs lignes qui en contient plus (ou une seule ligne plus longue) tient
#: un document : jamais remplacé en entier.
LONG_TEXT = 200
#: Les actions qui valent un clic, selon les toolkits (GTK : « Click », Qt : « Press »…).
CLICKS = ("click", "press", "activate", "toggle", "jump", "open")
#: Au-delà, la remontée vers la fenêtre s'arrête : l'élément n'y est plus.
MAX_DEPTH = 80


def check(bus: Atspi, target: Target, path: str | None = None) -> Node:
    """Relit l'élément (ou son objet intérieur `path`) ; lève si rien ne doit être fait."""
    node = bus.node(target.bus, path or target.path)
    if node is None:
        raise NotFoundError(
            f"{target.named()} n'est plus dans la fenêtre : relis-la.", code="element_gone"
        )
    now = label_of(node, kind_of(node)) if path is None else clip(node.name or node.description)
    if fold(now) != fold(target.label):
        raise ConflictError(
            f"{target.named()} a changé : c'est maintenant « {now} ». Rien n'a été fait.",
            code="element_changed",
        )
    if path is None and kind_of(node) != target.kind:
        raise ConflictError(
            f"{target.named()} n'est plus un {target.kind} : rien n'a été fait.",
            code="element_changed",
        )
    if not node.has(SHOWING):
        raise ConflictError(
            f"{target.named()} n'est plus affiché : rien n'a été fait.", code="element_hidden"
        )
    if not node.has(SENSITIVE):
        raise ConflictError(
            f"{target.named()} est grisé : rien n'a été fait.", code="element_disabled"
        )
    _in_window(bus, target, path or target.path)
    return node


def _in_window(bus: Atspi, target: Target, path: str) -> None:
    window = bus.node(target.bus, target.window)
    if window is None or not window.has(SHOWING):
        raise NotFoundError(
            f"La fenêtre « {target.title} » est fermée ou cachée : rien n'a été fait.",
            code="window_gone",
        )
    current: str | None = path
    for _ in range(MAX_DEPTH):
        current = bus.parent(target.bus, current) if current else None
        if current == target.window:
            return
        if current in (None, ROOT, "/org/a11y/atspi/null"):
            break
    raise ConflictError(
        f"{target.named()} n'est plus dans la fenêtre « {target.title} » : rien n'a été fait.",
        code="element_moved",
    )


def click(bus: Atspi, target: Target) -> None:
    check(bus, target)
    for path in (target.path, *target.inner):
        index = _click_action(bus, target.bus, path)
        if index is None:
            continue
        if path != target.path:
            check(bus, target, path)
        done = bus.one(Call(target.bus, path, ACTION, "DoAction", "i", (index,)))[0]
        if not done:
            raise UpstreamError(f"{target.app} a refusé le clic sur {target.named()}.")
        return
    raise NotFoundError(
        f"{target.named()} n'a pas d'action de clic ({target.app} ne la publie pas) : "
        "clique-le à l'écran (cliquer_ecran).",
        code="no_click_action",
    )


def _click_action(bus: Atspi, app_bus: str, path: str) -> int | None:
    try:
        actions = bus.one(Call(app_bus, path, ACTION, "GetActions"))[0]
    except Exception:  # pas d'interface Action
        return None
    names = [str(name).casefold() for name, _desc, _keys in actions]
    return next((i for i, name in enumerate(names) if name in CLICKS), None)


def writable(bus: Atspi, target: Target) -> Node:
    """Un champ où Jarvis peut écrire, relu : jamais un mot de passe, ni en lecture seule."""
    if target.kind == "mot de passe":
        raise ConflictError(
            "Jarvis n'écrit jamais de mot de passe : tape-le toi-même.", code="password_field"
        )
    if target.kind != "champ":
        raise ConflictError(
            f"{target.named()} est un {target.kind}, pas un champ où écrire.",
            code="not_a_field",
        )
    node = check(bus, target)
    if node.has(READ_ONLY):
        raise ConflictError(
            f"{target.named()} est en lecture seule : rien n'a été fait.", code="read_only"
        )
    return node


def by_keyboard(bus: Atspi, target: Target) -> bool:
    """Vrai si le champ ne s'écrit qu'au clavier : GTK 4 ne publie pas l'écriture
    (`EditableText`) de ses champs d'une ligne."""
    node = writable(bus, target)
    try:
        interfaces = bus.one(Call(target.bus, target.path, ACCESSIBLE, "GetInterfaces"))[0]
    except Exception:  # un objet qui ne dit pas ses interfaces : on tente l'écriture directe
        return False
    if EDITABLE_TEXT in interfaces:
        return False
    if node.has(MULTI_LINE):
        raise ConflictError(
            f"{target.named()} est un texte de plusieurs lignes qui ne s'écrit qu'au clavier : "
            "Jarvis n'y tape pas (il pourrait tout remplacer). Rien n'a été tapé.",
            code="would_erase",
        )
    return True


def in_front(bus: Atspi, target: Target) -> bool:
    """La fenêtre du champ est-elle devant (celle qui reçoit le clavier) ?"""
    window = bus.node(target.bus, target.window)
    return window is not None and window.has(ACTIVE)


def write(bus: Atspi, target: Target, text: str, *, append: bool) -> None:
    node = writable(bus, target)
    if not node.has(EDITABLE):
        raise ConflictError(
            f"{target.named()} est en lecture seule : rien n'a été fait.", code="read_only"
        )
    before = _text(bus, target)
    if append:
        bus.one(
            Call(
                target.bus, target.path, EDITABLE_TEXT, "InsertText", "isi",
                (len(before), text, len(text)),
            )
        )  # fmt: skip
        expected = before + text
    else:
        if node.has(MULTI_LINE) and ("\n" in before.strip() or len(before) > LONG_TEXT):
            raise ConflictError(
                f"{target.named()} contient déjà un long texte : Jarvis ne l'efface pas, "
                "il peut écrire à la suite.",
                code="would_erase",
            )
        bus.one(Call(target.bus, target.path, EDITABLE_TEXT, "SetTextContents", "s", (text,)))
        expected = text
    if _text(bus, target) != expected:
        raise UpstreamError(f"{target.named()} n'a pas pris le texte voulu.")


def _text(bus: Atspi, target: Target) -> str:
    return str(bus.one(Call(target.bus, target.path, TEXT, "GetText", "ii", (0, -1)))[0])


#: Le temps que l'application réagisse avant de relire sa fenêtre.
SETTLE_S = 0.4


#: Un geste : sur le bus, vers la cible (peut-être retrouvée, voir `relocate`).
Gesture = Callable[[Atspi, Target], None]


def relocate(bus: Atspi, target: Target) -> Target:
    """Retrouve un élément recréé (un menu GTK qui se rouvre recrée ses entrées) : même
    type, même nom, même fenêtre. Un seul candidat, sinon rien n'est fait. (Idée d'Octave,
    PR #104.)"""
    window = bus.node(target.bus, target.window)
    if window is None or not window.has(SHOWING):
        raise NotFoundError(f"La fenêtre « {target.title} » s'est fermée.", code="window_gone")
    app = App(target.bus, target.app, None)
    fresh = view(target.app, target.bus, window, bus.tree(app, window))
    same = [
        e for e in fresh.elements if e.kind == target.kind and fold(e.label) == fold(target.label)
    ]
    if len(same) != 1:
        twins = " et plusieurs éléments lui ressemblent" if same else ""
        raise NotFoundError(
            f"{target.named()} n'est plus dans la fenêtre{twins} : relis-la. Rien n'a été fait.",
            code="element_gone",
        )
    return replace(target, path=same[0].path, inner=same[0].inner)


def perform(
    gesture: Gesture,
    target: Target,
    opener: Callable[[], AbstractContextManager[Atspi]] = connect,
) -> WindowView | None:
    """Fait le geste, puis relit la fenêtre ; None si elle s'est fermée."""
    with opener() as bus:
        try:
            gesture(bus, target)
        except NotFoundError as gone:
            if gone.code != "element_gone":
                raise
            gesture(bus, relocate(bus, target))  # revérifiée par le geste lui-même
        time.sleep(SETTLE_S)
        window = bus.node(target.bus, target.window)
        if window is None or not window.has(SHOWING):
            return None
        return full(bus, App(target.bus, target.app, None), target.app, window)
