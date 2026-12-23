"""Désigner un élément de la dernière fenêtre lue : par son numéro et son nom, ou par son
nom seul. Dans un plan, la fenêtre change entre deux étapes (un clic ouvre une recherche) :
le nom seul est cherché dans la fenêtre relue après l'étape d'avant.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ojarvis.core.errors import ConflictError, NotFoundError
from ojarvis.desktop.accessibility.window import Element, WindowView, fold

#: Ce qui engage ou détruit : niveau 3 (double confirmation), comme dans Chrome. La liste
#: vient de la PR #104 d'Octave.
RISKY = re.compile(
    r"pa(?:y|yer|iement)|achet|achat|command|checkout|\bbuy|order|purchase|abonn|subscri"
    r"|supprim|effac|delete|remove|résili|virement|transf|mot de passe|password|carte|card"
    r"|cvv|cvc|iban|bancaire|formater|vider la corbeille|empty trash",
    re.IGNORECASE,
)


def risky(*texts: str) -> bool:
    return any(RISKY.search(text) for text in texts)


#: Ce qu'écrire peut viser (un mot de passe est visé, puis refusé avec la raison).
FIELDS = frozenset({"champ", "mot de passe"})


@dataclass(frozen=True)
class Target:
    """Un élément de la dernière lecture, avec ce qu'il faut pour le revérifier."""

    ref: int
    kind: str
    label: str
    path: str
    inner: tuple[str, ...]
    bus: str
    window: str
    title: str
    app: str

    def named(self) -> str:
        return f"« {self.label} » (n° {self.ref})"


class WindowRefs:
    """La dernière fenêtre lue : ses numéros ne valent que pour elle."""

    def __init__(self) -> None:
        self._view: WindowView | None = None

    def remember(self, view: WindowView | None) -> None:
        self._view = view

    @property
    def view(self) -> WindowView | None:
        return self._view

    def label_of(self, ref: int | None, label: str, *, field: bool = False) -> str:
        """Le nom de l'élément visé, tel que lu (vide si la cible n'est pas trouvée) : pour
        décider du niveau avant ta validation, sans rien lever."""
        try:
            return self.target(ref, label, field=field).label
        except (NotFoundError, ConflictError):
            return ""

    def target(self, ref: int | None, label: str, *, field: bool = False) -> Target:
        """L'élément n° `ref` s'il porte bien ce nom ; sans numéro, celui qui porte ce nom
        dans la dernière lecture (dans un plan, la fenêtre relue après l'étape d'avant).
        `field` : seuls les champs comptent, et un nom vide désigne le seul champ."""
        view = self._view
        if view is None:
            raise NotFoundError(
                "Lis d'abord la fenêtre (lire_fenetre) : les numéros viennent de sa lecture.",
                code="window_not_read",
            )
        element = _by_ref(view, ref, label) if ref is not None else _by_name(view, label, field)
        return Target(
            element.ref, element.kind, element.label, element.path, element.inner,
            view.bus, view.window, view.title, view.app,
        )  # fmt: skip


def _by_ref(view: WindowView, ref: int, label: str) -> Element:
    element = next((e for e in view.elements if e.ref == ref), None)
    if element is None:
        raise NotFoundError(
            f"Pas d'élément n° {ref} dans « {view.title} » : relis la fenêtre.",
            code="element_unknown",
        )
    if not same(label, element.label):
        raise ConflictError(
            f"L'élément n° {ref} est « {element.label} », pas « {label} » : rien n'a été fait.",
            code="element_mismatch",
        )
    return element


def _by_name(view: WindowView, label: str, field: bool) -> Element:
    pool = [e for e in view.elements if not field or e.kind in FIELDS]
    if label.strip():
        found = [e for e in pool if same(label, e.label)]
    else:  # « le seul champ » : un mot de passe n'y compte pas, il ne s'écrit jamais
        found = [e for e in pool if e.kind == "champ"]
    exact = [e for e in found if fold(e.label) == fold(label)]
    found = exact or found
    what = "champ" if field else "élément"
    if not found:
        known = ", ".join(f"« {e.label} »" for e in pool[:8]) or "aucun"
        raise NotFoundError(
            f"Aucun {what} « {label} » dans « {view.title} » (il y a : {known}).",
            code="element_unknown",
        )
    if len(found) > 1:
        listed = ", ".join(f"n° {e.ref} « {e.label} »" for e in found[:6])
        raise ConflictError(
            f"Plusieurs {what}s conviennent dans « {view.title} » ({listed}) : "
            "précise le numéro. Rien n'a été fait.",
            code="element_ambiguous",
        )
    return found[0]


def same(wanted: str, actual: str) -> bool:
    """Le nom donné est celui de l'élément, ou une partie (« Supprimer » pour « Supprimer
    le fichier »), sans compter casse ni accents."""
    a, b = fold(wanted), fold(actual)
    return bool(a) and a in b
