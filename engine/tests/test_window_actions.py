"""Cliquer et écrire dans une fenêtre lue, sur le faux bus d'accessibilité.

Chaque geste revérifie l'élément juste avant : même nom, même nature, affiché, pas grisé,
dans la même fenêtre. Sinon rien n'est fait.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import cast

import httpx
import pytest

from ojarvis.core.errors import ConflictError, EngineError, NotFoundError, UpstreamError
from ojarvis.desktop.accessibility import act
from ojarvis.desktop.accessibility.atspi import ROOT
from ojarvis.desktop.accessibility.reader import read
from ojarvis.desktop.accessibility.refs import WindowRefs
from ojarvis.tools.base import Level, ToolContext
from ojarvis.tools.windows import ClickArgs, ClickWindow, WriteArgs, WriteWindow
from tests.fake_atspi import MULTI_LINE, READ_ONLY, SHOWN, FakeApp, Obj, desktop, opener
from tests.fake_atspi import FakeConnection as Conn

CTX = ToolContext(http=cast(httpx.AsyncClient, None), secret=lambda _: None, home=Path("/"))


@pytest.fixture(autouse=True)
def no_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(act, "SETTLE_S", 0)
    monkeypatch.setattr("ojarvis.tools.windows.FRONT_EVERY_S", 0)


class FakeTypist:
    """Le clavier du bureau ; ramener une application met `front` devant (s'il y en a un)."""

    def __init__(self) -> None:
        self.typed: list[tuple[str, bool]] = []
        self.brought: list[str] = []
        self.front: Obj | None = None

    async def bring_forward(self, application: str) -> None:
        self.brought.append(application)
        if self.front is not None:
            self.front.states |= 1 << 1

    async def type_text(self, text: str, *, replace: bool) -> None:
        self.typed.append((text, replace))


class Window:
    """La fenêtre « Mes documents » lue, et les deux outils prêts à agir dessus."""

    def __init__(self, apps: list[FakeApp] | None = None) -> None:
        self.apps = apps or desktop()
        self.objects = self.apps[0].objects
        conn = Conn(self.apps)
        self.refs = WindowRefs()
        self.refs.remember(read("documents", {}, own={700}, opener=opener(conn)))
        self.typist = FakeTypist()
        self.click = ClickWindow(self.refs, opener(conn))
        self.write = WriteWindow(self.refs, opener(conn), self.typist)


async def test_a_click_goes_through_the_application_and_the_window_is_read_again() -> None:
    w = Window()
    args = ClickArgs(numero=1, element="retour")
    assert w.click.describe(args) == (
        "Cliquer sur « retour » (n° 1) dans « Mes documents » (files-app)"
    )
    out = await w.click.run(args, CTX)
    assert w.objects["/back"].done == ["Click"]
    assert out.text.startswith("Clic sur « Retour » (n° 1).\n\nFenêtre « Mes documents »")
    assert out.external is True
    # Un bouton menu sans action : c'est son bouton bascule intérieur qui est cliqué.
    await w.click.run(ClickArgs(numero=2, element="Menu principal"), CTX)
    assert w.objects["/menu_toggle"].done == ["Click"]
    # La case passe par son action « Toggle ».
    await w.click.run(ClickArgs(numero=4, element="fichiers caches"), CTX)
    assert w.objects["/box"].done == ["Toggle"]


async def test_nothing_is_done_on_a_greyed_or_misnamed_element() -> None:
    w = Window()
    with pytest.raises(ConflictError) as greyed:
        await w.click.run(ClickArgs(numero=5, element="Supprimer"), CTX)
    assert greyed.value.code == "element_disabled"
    with pytest.raises(ConflictError) as wrong:
        await w.click.run(ClickArgs(numero=1, element="Supprimer"), CTX)
    assert wrong.value.code == "element_mismatch"
    assert "est « Retour », pas « Supprimer »" in wrong.value.message
    with pytest.raises(NotFoundError) as unknown:
        await w.click.run(ClickArgs(numero=40, element="Retour"), CTX)
    assert unknown.value.code == "element_unknown"
    assert w.objects["/delete"].done == w.objects["/back"].done == []
    fresh = ClickWindow(WindowRefs(), opener(Conn(desktop())))
    with pytest.raises(NotFoundError) as unread:
        await fresh.run(ClickArgs(numero=1, element="Retour"), CTX)
    assert unread.value.code == "window_not_read"


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (lambda o: setattr(o["/back"], "name", "Précédent"), "element_changed"),
        (lambda o: setattr(o["/back"], "role", 62), "element_changed"),
        (lambda o: o["/bar"].children.remove("/back"), "element_moved"),
        (lambda o: o.pop("/back"), "element_gone"),
        (lambda o: setattr(o["/back"], "states", 1 << 24), "element_hidden"),
        (lambda o: setattr(o["/w"], "states", 0), "window_gone"),
    ],
)
async def test_the_element_is_checked_again_just_before_the_click(
    change: Callable[[dict[str, Obj]], object], code: str
) -> None:
    w = Window()
    change(w.objects)
    with pytest.raises(EngineError) as refused:
        await w.click.run(ClickArgs(numero=1, element="Retour"), CTX)
    assert refused.value.code == code
    assert w.objects.get("/back", Obj(0)).done == []


async def test_an_element_moved_to_another_window_is_not_clicked() -> None:
    w = Window()
    w.objects["/bar"].children.remove("/back")
    w.objects[ROOT].children.append("/w2")
    w.objects["/w2"] = Obj(23, "Autre fenêtre", SHOWN, ["/back"])
    with pytest.raises(ConflictError) as moved:
        await w.click.run(ClickArgs(numero=1, element="Retour"), CTX)
    assert moved.value.code == "element_moved"


async def test_without_a_click_action_the_screen_is_the_way() -> None:
    w = Window()
    w.objects["/back"].actions = None
    with pytest.raises(NotFoundError) as none:
        await w.click.run(ClickArgs(numero=1, element="Retour"), CTX)
    assert none.value.code == "no_click_action"
    assert "cliquer_ecran" in none.value.message


async def test_a_window_that_closes_after_the_click_is_said_and_forgotten() -> None:
    w = Window()
    w.objects["/back"].closes = "/w"
    out = await w.click.run(ClickArgs(numero=1, element="Retour"), CTX)
    assert out.text == "Clic sur « Retour » (n° 1). La fenêtre « Mes documents » s'est fermée."
    assert w.refs.view is None


async def test_writing_replaces_or_appends_and_is_read_back() -> None:
    w = Window()
    args = WriteArgs(numero=3, champ="Rechercher", texte="factures")
    assert w.write.describe(args) == (
        "Écrire « factures » en remplaçant le texte de « Rechercher » (n° 3) "
        "dans « Mes documents » (files-app)"
    )
    out = await w.write.run(args, CTX)
    assert w.objects["/search"].text == "factures"
    assert "- [3] champ « Rechercher » : « factures »" in out.text
    await w.write.run(WriteArgs(numero=3, champ="Rechercher", texte=" 2025", ajouter=True), CTX)
    assert w.objects["/search"].text == "factures 2025"
    w.objects["/search"].stubborn = True
    with pytest.raises(UpstreamError):
        await w.write.run(WriteArgs(numero=3, champ="Rechercher", texte="x"), CTX)


async def test_never_a_password_a_box_or_a_whole_document() -> None:
    w = Window()
    with pytest.raises(ConflictError) as password:
        await w.write.run(WriteArgs(numero=6, champ="Mot de passe", texte="1234"), CTX)
    assert password.value.code == "password_field"
    assert w.objects["/pwd"].text == "secret"
    with pytest.raises(ConflictError) as box:
        await w.write.run(WriteArgs(numero=4, champ="Afficher", texte="oui"), CTX)
    assert box.value.code == "not_a_field"
    # Un texte de plusieurs lignes déjà rempli : jamais effacé, seulement complété.
    apps = desktop()
    apps[0].objects["/search"] = Obj(61, "Rechercher", MULTI_LINE, text="ligne 1\nligne 2")
    doc = Window(apps)
    with pytest.raises(ConflictError) as erase:
        await doc.write.run(WriteArgs(numero=3, champ="Rechercher", texte="tout"), CTX)
    assert erase.value.code == "would_erase"
    await doc.write.run(WriteArgs(numero=3, champ="Rechercher", texte="\nfin", ajouter=True), CTX)
    assert doc.objects["/search"].text == "ligne 1\nligne 2\nfin"
    doc.objects["/search"].states = READ_ONLY
    with pytest.raises(ConflictError) as locked:
        await doc.write.run(WriteArgs(numero=3, champ="Rechercher", texte="x", ajouter=True), CTX)
    assert locked.value.code == "read_only"


async def test_an_unnamed_field_is_written_as_sans_nom_while_it_stays_unnamed() -> None:
    apps = desktop()
    # L'écran d'une calculatrice : sans nom, de plusieurs lignes mais court.
    apps[0].objects["/search"] = Obj(61, "", MULTI_LINE, text="42")
    w = Window(apps)
    field = w.refs.view.elements[2] if w.refs.view else None
    assert field is not None
    assert field.line() == "- [3] champ « sans nom » : « 42 »"
    await w.write.run(WriteArgs(numero=3, champ="sans nom", texte="12+30"), CTX)
    assert w.objects["/search"].text == "12+30"
    w.objects["/search"].name = "Nom ajouté"
    with pytest.raises(ConflictError) as renamed:
        await w.write.run(WriteArgs(numero=3, champ="sans nom", texte="1"), CTX)
    assert renamed.value.code == "element_changed"


async def test_in_a_plan_names_are_looked_up_in_the_window_read_after_the_last_step() -> None:
    # Un clic ouvre la recherche : le champ apparaît, les numéros bougent. Sans numéro,
    # l'étape suivante trouve le champ dans la fenêtre relue après le clic.
    apps = desktop()
    objects = apps[0].objects
    objects["/search"].states = 0  # pas encore affiché
    objects["/search"].name = ""
    objects["/back"].actions = ["Click"]
    w = Window(apps)
    assert (
        [e.kind for e in w.refs.view.elements if e.kind == "champ"] == [] if w.refs.view else False
    )
    objects["/search"].states = (1 << 24) | (1 << 25) | (1 << 7)  # le clic va l'afficher
    await w.click.run(ClickArgs(element="Retour"), CTX)
    args = WriteArgs(champ="", texte="png")
    assert w.write.describe(args).startswith(
        "Écrire « png » en remplaçant le texte de l'unique champ"
    )
    await w.write.run(args, CTX)
    assert objects["/search"].text == "png"


async def test_a_name_that_fits_several_elements_or_none_is_refused() -> None:
    apps = desktop()
    apps[0].objects["/caption"] = Obj(43, "Retour au début", SHOWN, actions=["Click"])
    w = Window(apps)
    # « Retour » est exactement le nom d'un seul : il gagne sur « Retour au début ».
    await w.click.run(ClickArgs(element="retour"), CTX)
    assert w.objects["/back"].done == ["Click"]
    with pytest.raises(ConflictError) as several:
        await w.click.run(ClickArgs(element="Ret"), CTX)
    assert several.value.code == "element_ambiguous"
    assert "n° 1 « Retour »" in several.value.message
    with pytest.raises(NotFoundError) as none:
        await w.write.run(WriteArgs(champ="Adresse", texte="x"), CTX)
    assert none.value.code == "element_unknown"
    assert "« Rechercher »" in none.value.message  # les champs qu'il y a


async def test_a_gtk4_field_is_typed_once_jarvis_has_brought_its_window_in_front() -> None:
    apps = desktop()
    apps[0].objects["/search"].keyboard_only = True
    w = Window(apps)
    args = WriteArgs(champ="Rechercher", texte="png")
    # La fenêtre n'est pas devant, et la ramener n'y met pas la bonne : rien n'est tapé.
    with pytest.raises(ConflictError) as behind:
        await w.write.run(args, CTX)
    assert behind.value.code == "window_not_in_front"
    assert w.typist.brought == ["files-app"]
    assert w.typist.typed == []
    # Ramenée, elle est devant : le texte est tapé.
    w.typist.front = w.objects["/w"]
    out = await w.write.run(args, CTX)
    assert w.typist.brought == ["files-app", "files-app"]
    assert w.typist.typed == [("png", True)]
    assert out.text.startswith("Texte tapé au clavier dans « Rechercher » (n° 3)")
    await w.write.run(WriteArgs(champ="Rechercher", texte=" 2025", ajouter=True), CTX)
    assert w.typist.typed[-1] == (" 2025", False)
    w.write.typist = None
    with pytest.raises(ConflictError) as no_keyboard:
        await w.write.run(args, CTX)
    assert no_keyboard.value.code == "keyboard_unavailable"
    w.objects["/search"].states = MULTI_LINE
    with pytest.raises(ConflictError) as document:
        await w.write.run(args, CTX)
    assert document.value.code == "would_erase"


async def test_an_element_recreated_by_the_app_is_found_again() -> None:
    # Un menu GTK qui se rouvre recrée ses entrées : l'ancien objet n'existe plus, un nouveau
    # porte le même nom. Jarvis le retrouve (un seul candidat) et clique dessus. (PR #104)
    apps = desktop()
    w = Window(apps)
    objects = w.objects
    objects["/back2"] = objects.pop("/back")
    objects["/bar"].children[objects["/bar"].children.index("/back")] = "/back2"
    await w.click.run(ClickArgs(numero=1, element="Retour"), CTX)
    assert objects["/back2"].done == ["Click"]


async def test_a_recreated_element_with_a_twin_is_not_guessed() -> None:
    apps = desktop()
    w = Window(apps)
    objects = w.objects
    back = objects.pop("/back")
    objects["/b1"] = back
    objects["/b2"] = Obj(43, "Retour", SHOWN, actions=["Click"])
    bar = objects["/bar"].children
    bar[bar.index("/back")] = "/b1"
    bar.append("/b2")
    with pytest.raises(NotFoundError) as twins:
        await w.click.run(ClickArgs(numero=1, element="Retour"), CTX)
    assert twins.value.code == "element_gone"
    assert "plusieurs éléments lui ressemblent" in twins.value.message
    assert back.done == []
    assert objects["/b2"].done == []


def test_paying_deleting_or_a_card_number_ask_for_a_double_confirmation() -> None:
    apps = desktop()
    apps[0].objects["/trash"] = Obj(43, "Supprimer le fichier", SHOWN, actions=["Click"])
    apps[0].objects["/bar"].children.append("/trash")
    w = Window(apps)
    assert w.click.level_for(ClickArgs(element="Retour")) is Level.AGIR
    assert w.click.level_for(ClickArgs(element="Supprimer")) is Level.DETRUIRE
    # Le nom lu compte, pas seulement celui que le modèle donne.
    view = w.refs.view
    assert view is not None
    trash = next(e for e in view.elements if e.label == "Supprimer le fichier")
    assert w.click.level_for(ClickArgs(numero=trash.ref, element="le fichier")) is Level.DETRUIRE
    plain = WriteArgs(champ="Rechercher", texte="png")
    assert w.write.level_for(plain) is Level.AGIR
    card = WriteArgs(champ="Rechercher", texte="ma carte 4970 1012")
    assert w.write.level_for(card) is Level.DETRUIRE
