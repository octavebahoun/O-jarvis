"""Le texte d'un PDF, lu dans un processus à part : un fichier piégé (téléchargé d'un site)
ne fait ni boucler ni gonfler le moteur. 20 s, 1 Go de mémoire, 50 pages au plus ; le PDF
n'est jamais exécuté (pypdf ne lance aucun script) et son texte reste une donnée externe.
"""

from __future__ import annotations

import asyncio
import contextlib
import sys
from pathlib import Path

from ojarvis.core.errors import InvalidInputError

TIMEOUT_S = 20.0
MAX_PAGES = 50
MAX_MEMORY = 1024 * 1024 * 1024
PDF_MAGIC = b"%PDF-"


async def pdf_text(path: Path, limit: int) -> str:
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-I", "-m", "ojarvis.tools.pdf_text", str(path), str(limit),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )  # fmt: skip
    try:
        out, _ = await asyncio.wait_for(process.communicate(), TIMEOUT_S)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        await process.wait()
        raise InvalidInputError("Ce PDF est trop long à lire (20 s au plus).") from None
    if process.returncode != 0:
        raise InvalidInputError("Ce PDF est illisible (abîmé, chiffré ou piégé).")
    text = out.decode("utf-8", "replace").strip()
    return text or "(Ce PDF ne contient pas de texte : c'est peut-être une image scannée.)"


def _main(path: str, limit: int) -> None:
    import resource  # noqa: PLC0415 - le processus fils seulement

    resource.setrlimit(resource.RLIMIT_AS, (MAX_MEMORY, MAX_MEMORY))
    from pypdf import PdfReader  # noqa: PLC0415

    reader = PdfReader(path)
    if reader.is_encrypted:
        sys.exit(2)
    parts: list[str] = []
    size = 0
    for number, page in enumerate(reader.pages, start=1):
        if number > MAX_PAGES:
            parts.append(f"[…PDF coupé après {MAX_PAGES} pages]")
            break
        text = (page.extract_text() or "").strip()
        parts.append(f"— page {number} —\n{text}")
        size += len(text)
        if size >= limit:
            parts.append("[…PDF tronqué]")
            break
    sys.stdout.write("\n\n".join(parts)[: limit + 200])


if __name__ == "__main__":
    _main(sys.argv[1], int(sys.argv[2]))
