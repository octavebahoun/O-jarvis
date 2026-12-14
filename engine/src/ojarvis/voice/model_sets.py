"""Les modèles vocaux à télécharger (mot de réveil et Whisper), les mêmes quel que soit le
profil de modèles, et les seuils du mot de réveil selon la sensibilité choisie.
"""

from __future__ import annotations

from ojarvis.core.downloads import PinnedFile
from ojarvis.voice.stt import WHISPER_FILES, WHISPER_FOLDER
from ojarvis.voice.wake import WAKE_FILES

ModelSets = dict[str, tuple[str, dict[str, PinnedFile]]]

MODEL_SETS: ModelSets = {
    "reveil": ("openwakeword", WAKE_FILES),
    "transcription": (WHISPER_FOLDER, WHISPER_FILES),
}


#: Seuils du mot de réveil selon la sensibilité choisie dans Réglages.
SENSITIVITY: dict[str, tuple[float, float, bool]] = {
    "basse": (0.6, 0.3, False),
    "normale": (0.5, 0.15, True),
    "haute": (0.35, 0.1, True),
}
