"""Ce qu'une fenêtre contient, lu dans son arbre : éléments numérotés et textes (sans D-Bus).

Seul ce qui est affiché compte (état SHOWING) : un bouton caché ou hors de l'écran n'est
pas listé. Un élément grisé l'est, marqué comme tel : Jarvis sait qu'il existe et qu'il
ne répond pas. Un élément sans nom n'est pas numéroté : rien ne permettrait de le revérifier
(sauf un champ, « sans nom », qui doit le rester).
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field, replace

from ojarvis.desktop.accessibility.atspi import Node

# États AT-SPI (AtspiStateType).
ACTIVE = 1
CHECKED = 4
EDITABLE = 7
EXPANDED = 10
FOCUSED = 12
PRESSED = 20
SELECTED = 23
SENSITIVE = 24
SHOWING = 25
READ_ONLY = 43

#: Rôles AT-SPI (AtspiRole) des fenêtres de premier niveau.
WINDOW_ROLES = frozenset({16, 23, 69})  # dialog, frame, window
#: Rôle → ce que Jarvis en dit.
KINDS: dict[int, str] = {
    43: "bouton",
    129: "bouton",
    62: "bouton bascule",
    130: "interrupteur",
    7: "case",
    8: "case",
    44: "choix",
    45: "choix",
    11: "liste",
    79: "champ",
    52: "champ",
    76: "champ",
    40: "mot de passe",
    51: "curseur",
    88: "lien",
    33: "menu",
    35: "menu",
    37: "onglet",
    32: "élément",
    56: "élément",
    91: "élément",
    60: "terminal",
}
TEXT_ROLE = 61  # champ s'il est modifiable, texte sinon
#: Textes lus sans numéro : libellés, titres, paragraphes, barre d'état.
TEXT_ROLES = frozenset({29, 54, 73, 83, 116})
#: Champs dont la valeur est lue (jamais un mot de passe).
FIELD_KINDS = frozenset({"champ"})
UNNAMED = "sans nom"
MUTE = (
    "Rien de lisible : cette application ne publie pas son arbre d'accessibilité. Propose "
    "de la relancer avec l'accessibilité (relancer_lisible, avec validation) ; si c'est "
    "déjà fait, ou pour un jeu ou un dessin, regarde l'écran (regarder_ecran)."
)
MAX_ELEMENTS = 150
MAX_TEXTS = 40
MAX_LABEL = 80


def fold(text: str) -> str:
    """Pour comparer deux noms : sans accents, sans casse, espaces réduits."""
    decomposed = unicodedata.normalize("NFKD", text)
    plain = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(plain.casefold().split())


def clip(text: str, limit: int = MAX_LABEL) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


@dataclass(frozen=True)
class Element:
    ref: int
    kind: str
    label: str
    path: str
    detail: str = ""
    #: Les objets du même nom qu'il contient (le bouton bascule d'un bouton menu).
    inner: tuple[str, ...] = ()

    def line(self) -> str:
        tail = f" : {self.detail}" if self.detail else ""
        return f"- [{self.ref}] {self.kind} « {self.label} »{tail}"


@dataclass
class WindowView:
    app: str
    title: str
    bus: str
    window: str
    elements: list[Element] = field(default_factory=list)
    texts: list[str] = field(default_factory=list)
    truncated: bool = False
    #: Ce que Jarvis peut faire quand la fenêtre ne dit rien (relancer, regarder l'écran).
    hint: str = ""

    def render(self) -> str:
        lines = [f"Fenêtre « {self.title} » ({self.app})"]
        if self.elements:
            lines += ["", "Éléments :", *(e.line() for e in self.elements)]
        if self.truncated:
            lines.append(f"(liste coupée à {MAX_ELEMENTS} éléments)")
        if self.texts:
            lines += ["", "Textes :", *(f"- {t}" for t in self.texts)]
        if self.hint:
            lines += ["", self.hint]
        elif not self.elements and not self.texts:
            lines += ["", MUTE]
        return "\n".join(lines)


def children(nodes: list[Node]) -> dict[str, list[Node]]:
    """Les enfants de chaque objet, dans l'ordre de la fenêtre."""
    out: dict[str, list[Node]] = {}
    for node in nodes:
        out.setdefault(node.parent, []).append(node)
    for kids in out.values():
        kids.sort(key=lambda n: (n.index < 0, n.index, n.path))
    return out


def windows(top: list[Node]) -> list[Node]:
    """Parmi les objets de premier niveau, les fenêtres affichées et nommées."""
    return [n for n in top if n.role in WINDOW_ROLES and n.has(SHOWING) and n.name.strip()]


def kind_of(node: Node) -> str | None:
    if node.role == TEXT_ROLE:
        return "champ" if node.has(EDITABLE) else None
    return KINDS.get(node.role)


def label_of(node: Node, kind: str | None) -> str:
    """Le nom affiché ; un champ sans nom (écran d'une calculatrice, recherche) s'appelle
    « sans nom » : il reste désignable, et doit rester sans nom pour être revérifié."""
    label = clip(node.name or node.description)
    return label or (UNNAMED if kind in FIELD_KINDS else "")


def detail_of(node: Node, kind: str) -> list[str]:
    parts = []
    if kind in ("case", "choix", "interrupteur"):
        on = node.has(CHECKED)
        parts.append(
            {"case": ("cochée", "non cochée"), "choix": ("choisi", "non choisi")}.get(
                kind, ("activé", "désactivé")
            )[0 if on else 1]
        )
    elif kind == "bouton bascule" and (node.has(PRESSED) or node.has(CHECKED)):
        parts.append("enfoncé")
    elif kind in ("élément", "onglet") and node.has(SELECTED):
        parts.append("sélectionné" if kind == "élément" else "ouvert")
    elif kind == "menu" and node.has(EXPANDED):
        parts.append("ouvert")
    if kind in FIELD_KINDS and node.has(READ_ONLY):
        parts.append("lecture seule")
    if node.has(FOCUSED):
        parts.append("au premier plan")
    if not node.has(SENSITIVE):
        parts.append("grisé")
    return parts


def view(app: str, bus: str, window: Node, nodes: list[Node]) -> WindowView:
    """Les éléments et textes affichés de `window`, dans l'ordre de l'arbre."""
    out = WindowView(app=app, title=clip(window.name), bus=bus, window=window.path)
    tree = children(nodes)
    labels: set[str] = set()
    texts: list[str] = []
    inners: dict[int, list[str]] = {}
    # Chaque objet porte le nom (et le rang) de l'élément qui le contient : un bouton menu
    # de GTK 4 contient un bouton bascule du même nom, listé une fois ; c'est ce dernier qui
    # porte l'action de clic, gardé comme chemin intérieur de l'élément.
    todo: list[tuple[Node, str, int]] = [(k, "", -1) for k in reversed(tree.get(window.path, []))]
    while todo:
        node, around, owner = todo.pop()
        kind = kind_of(node)
        label = label_of(node, kind)
        key = fold(label)
        context = (around, owner)
        if kind is not None and key and key != around:
            context = (key, -1)
        if node.has(SHOWING) and label:
            if kind is not None and key == around:
                if owner >= 0:
                    inners.setdefault(owner, []).append(node.path)
            elif kind is not None:
                if len(out.elements) >= MAX_ELEMENTS:
                    out.truncated = True
                else:
                    detail = "; ".join(detail_of(node, kind))
                    ref = len(out.elements) + 1
                    out.elements.append(Element(ref, kind, label, node.path, detail))
                    labels.add(key)
                    context = (key, ref - 1)
            elif node.role in TEXT_ROLES:
                texts.append(label)
        todo.extend((kid, *context) for kid in reversed(tree.get(node.path, [])))
    for owner, paths in inners.items():
        out.elements[owner] = replace(out.elements[owner], inner=tuple(paths))
    # Le libellé d'un bouton est aussi un texte de l'arbre : on ne le répète pas.
    seen: set[str] = set()
    for text in texts:
        key = fold(text)
        if key not in labels and key not in seen and len(out.texts) < MAX_TEXTS:
            seen.add(key)
            out.texts.append(text)
    return out


def with_values(view_: WindowView, values: dict[str, str]) -> WindowView:
    """Ajoute la valeur lue de chaque champ (vide : « vide »)."""
    for i, element in enumerate(view_.elements):
        if element.kind not in FIELD_KINDS or element.path not in values:
            continue
        value = clip(values[element.path], 120)
        shown = f"« {value} »" if value else "vide"
        detail = "; ".join(x for x in (shown, element.detail) if x)
        view_.elements[i] = replace(element, detail=detail)
    return view_
