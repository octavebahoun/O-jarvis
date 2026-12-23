"""Les numéros des éléments d'une page : `[7] bouton « Ajouter »`.

Chaque lecture de la page numérote ses éléments visibles et garde les nœuds eux-mêmes
(une référence Playwright : une page ne peut pas en forger). Agir sur un numéro exige aussi
son nom, revérifié au dernier moment : si la page a changé depuis (le n° 7 est devenu
« Supprimer »), rien n'est fait. Le même principe que l'extension Chrome.
"""

from __future__ import annotations

import contextlib
import unicodedata
from typing import Any

from ojarvis.browser.page import _ELEMENTS_SCRIPT, _REF_CHECK_JS, MAX_ELEMENTS
from ojarvis.core.errors import NotFoundError


def fold(text: str) -> str:
    """Pour comparer deux noms : sans accents, sans casse, espaces réduits."""
    plain = unicodedata.normalize("NFKD", text)
    plain = "".join(c for c in plain if not unicodedata.combining(c))
    return " ".join(plain.casefold().split())


class ElementRefs:
    """Les nœuds numérotés de la dernière lecture, pour une seule page."""

    def __init__(self) -> None:
        self._page: Any = None
        self._nodes: Any = None

    async def capture(self, page: Any) -> list[dict[str, Any]]:
        """Numérote les éléments visibles de la page ; les anciens numéros ne valent plus."""
        await self.forget()
        result = await page.evaluate_handle(_ELEMENTS_SCRIPT, MAX_ELEMENTS)
        try:
            items = await result.evaluate("(r) => r.items")
            self._nodes = await result.get_property("nodes")
            self._page = page
        finally:
            with contextlib.suppress(Exception):
                await result.dispose()
        return list(items)

    async def forget(self) -> None:
        nodes, self._nodes, self._page = self._nodes, None, None
        if nodes is not None:
            with contextlib.suppress(Exception):  # page déjà fermée
                await nodes.dispose()

    async def find(self, page: Any, ref: int, label: str) -> Any:
        """L'élément n° `ref`, s'il est encore dans la page et s'appelle toujours `label`."""
        if self._nodes is None or self._page is not page:
            raise NotFoundError("Ces numéros ne valent plus : relis la page avant d'agir.")
        element = (await self._nodes.get_property(str(ref - 1))).as_element()
        if element is None:
            raise NotFoundError(f"Pas d'élément n° {ref} sur la page : relis-la avant d'agir.")
        state = await element.evaluate(_REF_CHECK_JS)
        if not state["connected"]:
            raise NotFoundError(
                f"L'élément n° {ref} n'est plus dans la page : relis-la avant d'agir."
            )
        if not fold(label) or fold(state["label"]) != fold(label):
            raise NotFoundError(
                f"L'élément n° {ref} est « {state['label']} », pas « {label} » : rien n'a été fait."
            )
        return element
