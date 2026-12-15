"""Écrire au clavier dans un champ qu'AT-SPI ne laisse pas modifier (GTK 4, une ligne).

`ecrire_fenetre` (moteur) a déjà vérifié le champ et que sa fenêtre est devant ; ici, le
portail de GNOME tape : Ctrl+A puis le texte pour remplacer, Fin puis le texte pour ajouter.
Jamais Entrée : valider reste une autre étape, que tu vois passer.
"""

from __future__ import annotations

from ojarvis_shell.desktop.pointer import CONTROL, END, Chord, Key, Keyboard, KeyStep, Text, keysym


class FieldTypist:
    """Le clavier du portail, prêté à `ecrire_fenetre`."""

    def __init__(self, keyboard: Keyboard) -> None:
        self._keyboard = keyboard

    async def type_text(self, text: str, *, replace: bool) -> None:
        first: KeyStep = Chord(CONTROL, keysym("a")) if replace else Key(END)
        # Un retour à la ligne serait la touche Entrée : il n'est jamais tapé.
        await self._keyboard.keys([first, Text(text.replace("\n", " "))])
