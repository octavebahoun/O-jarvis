"""Écrire au clavier dans un champ qu'AT-SPI ne laisse pas modifier (GTK 4, une ligne).

`ecrire_fenetre` (moteur) a déjà vérifié le champ. Le clavier écrit dans la fenêtre qui est
devant : Jarvis l'y amène comme toi (Super, le nom de l'application, Entrée), et le moteur
vérifie qu'elle y est avant de taper. Le nom n'est tapé que si GNOME dit que la vue des
activités est ouverte. Puis Ctrl+A et le texte pour remplacer, Fin et le texte pour ajouter.
Jamais Entrée dans le champ : valider reste une autre étape, que tu vois passer.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from ojarvis_shell.desktop.overview import overview_active
from ojarvis_shell.desktop.pointer import (
    CONTROL,
    END,
    RETURN,
    SUPER,
    Check,
    Chord,
    Key,
    Keyboard,
    KeyStep,
    Pause,
    Text,
    keysym,
)

#: Le temps que la vue des activités s'ouvre, puis que la fenêtre arrive devant.
OVERVIEW_S = 0.8


class FieldTypist:
    """Le clavier du portail, prêté à `ecrire_fenetre`."""

    def __init__(
        self, keyboard: Keyboard, overview: Callable[[], Awaitable[bool]] = overview_active
    ) -> None:
        self._keyboard = keyboard
        self._overview = overview

    async def bring_forward(self, application: str) -> None:
        opened: list[KeyStep] = [] if await self._overview() else [Key(SUPER), Pause(OVERVIEW_S)]
        await self._keyboard.keys(
            [
                *opened,
                Check(
                    self._overview,
                    "La vue des activités de GNOME ne s'est pas ouverte : rien n'a été tapé.",
                ),
                Text(application),
                Pause(OVERVIEW_S),
                Key(RETURN),
                Pause(OVERVIEW_S),
            ]
        )

    async def type_text(self, text: str, *, replace: bool) -> None:
        first: KeyStep = Chord(CONTROL, keysym("a")) if replace else Key(END)
        # Un retour à la ligne serait la touche Entrée : il n'est jamais tapé.
        await self._keyboard.keys([first, Text(text.replace("\n", " "))])
