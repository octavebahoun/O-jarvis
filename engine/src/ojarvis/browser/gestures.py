"""Les gestes du navigateur de Jarvis au-delà du texte : choisir dans une liste déroulante,
cocher une case. Chacun vérifie d'abord la nature de l'élément et la valeur voulue : rien
n'est fait au hasard (une option absente n'en fait pas choisir une autre)."""

from __future__ import annotations

from typing import Any

from ojarvis.browser.page import _CHOICE_JS
from ojarvis.browser.refs import fold
from ojarvis.core.errors import InvalidInputError

#: Les options montrées quand celle demandée n'existe pas.
SHOWN_OPTIONS = 15


async def choose(element: Any, value: str) -> str:
    """Choisit l'option `value` (son texte, sans tenir compte de la casse ni des accents).
    Rend le texte exact de l'option choisie."""
    info = await element.evaluate(_CHOICE_JS)
    if info["tag"] != "SELECT":
        raise InvalidInputError("Cet élément n'est pas une liste déroulante.", code="not_a_list")
    options: list[str] = info["options"]
    index = next((i for i, option in enumerate(options) if fold(option) == fold(value)), None)
    if index is None:
        shown = ", ".join(o for o in options[:SHOWN_OPTIONS] if o)
        raise InvalidInputError(
            f"« {value} » n'est pas dans la liste (choix : {shown}) : rien n'a été choisi.",
            code="unknown_option",
        )
    await element.select_option(index=index)
    return options[index]


async def check(element: Any, checked: bool) -> None:
    """Coche ou décoche une case ; choisit un bouton radio (qui ne se décoche pas seul)."""
    info = await element.evaluate(_CHOICE_JS)
    if info["tag"] != "INPUT" or info["type"] not in ("checkbox", "radio"):
        raise InvalidInputError("Cet élément n'est pas une case à cocher.", code="not_a_box")
    if info["type"] == "radio" and not checked:
        raise InvalidInputError(
            "Un bouton radio ne se décoche pas : choisis-en un autre du même groupe.",
            code="radio_uncheck",
        )
    await element.set_checked(checked)
