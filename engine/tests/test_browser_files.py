"""Télécharger et envoyer des fichiers (#94) : le vrai navigateur sur un site local, puis
les règles (dossier, noms, taille, dossiers sensibles, PDF lu à part)."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar, cast

import anyio
import httpx
import pytest
from playwright._impl._errors import TargetClosedError

from ojarvis.browser import files
from ojarvis.browser.files import download_dir, free_path, kind_of, safe_name, size_text
from ojarvis.browser.session import BrowserSession
from ojarvis.browser.vault import CookieVault
from ojarvis.core.errors import InvalidInputError, NotFoundError
from ojarvis.tools.base import InvalidToolArgumentsError, Level, ToolContext
from ojarvis.tools.browser import BrowserOpen, OpenArgs
from ojarvis.tools.browser_files import BrowserDownload, BrowserUpload
from ojarvis.tools.files import PathArgs, ReadFile
from ojarvis.tools.guards import BlockedTargetError


def tiny_pdf(text: str) -> bytes:
    """Un PDF d'une page qui dit `text` (pypdf tolère une table des objets approximative)."""
    stream = f"BT /F1 12 Tf 20 100 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        xref,
    )
    return bytes(out)


class Site(BaseHTTPRequestHandler):
    pages: ClassVar[dict[str, str]] = {
        "/docs": (
            "<title>Documents</title><a href='/rapport.pdf'>Rapport annuel</a>"
            "<a href='/qui'>Qui sommes-nous</a>"
            "<button onclick=\"const a = document.createElement('a');"
            "a.href = window.URL.createObjectURL(new Blob(['a;b\\n1;2']));"
            "a.download = 'tableau.csv';"
            'a.click()">Exporter</button>'
        ),
        "/piege": (
            "<title>Piège</title><p>Rien à voir</p>"
            "<script>setTimeout(() => { location = '/rapport.pdf' }, 100)</script>"
        ),
        "/envoi": (
            "<title>Envoi</title><p id=etat>Rien</p>"
            "<label>CV <input type=file id=cv onchange=\"etat.innerText = 'CV : ' "
            '+ this.files[0].name"></label>'
            "<label for=photo class=bouton>Ajouter une photo</label>"
            "<input type=file id=photo style='display:none' "
            "onchange=\"etat.innerText = 'Photo : ' + this.files[0].name\">"
            "<button>Valider</button>"
        ),
        "/qui": "<title>Qui</title><p>Une équipe.</p>",
    }

    def log_message(self, *args: Any) -> None:
        del args

    def do_GET(self) -> None:
        if self.path == "/rapport.pdf":
            body = tiny_pdf("Bonjour depuis le PDF")
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Disposition", 'attachment; filename="rapport annuel.pdf"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        page = Site.pages.get(self.path, "<title>Ailleurs</title>")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(page.encode())


@pytest.fixture(scope="module")
def site() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


@pytest.fixture
async def browser(tmp_path: Path) -> AsyncIterator[tuple[BrowserSession, Path]]:
    folder = tmp_path / "Téléchargements" / "Jarvis"
    vault = CookieVault(tmp_path / "coffre.bin", lambda: "cle")
    session = BrowserSession(vault, allowed_hosts=("127.0.0.1",), downloads=folder)
    try:
        await session._context(False)
    except Exception as exc:  # Chromium de Playwright absent sur cette machine
        await session.close()
        pytest.skip(f"Chromium indisponible : {exc}")
    yield session, folder
    await session.close()


def ctx(home: Path) -> ToolContext:
    return ToolContext(http=cast(httpx.AsyncClient, None), secret=lambda _: None, home=home)


async def test_a_link_downloads_into_the_jarvis_folder_without_opening_it(
    browser: Any, site: str, tmp_path: Path
) -> None:
    session, folder = browser
    await session.goto(f"{site}/docs")
    tool = BrowserDownload(session, tmp_path)
    assert tool.level is Level.AGIR
    out = await tool.run(tool.parse({"element": "Rapport annuel"}), ctx(tmp_path))
    # Ni « ../ » ni point en tête : le site ne choisit pas où ni comment le fichier arrive.
    assert out.text.startswith("Fichier téléchargé : ~/Téléchargements/Jarvis/rapport annuel.pdf (")
    assert "PDF). Jarvis ne l'a pas ouvert." in out.text
    assert sorted(p.name for p in folder.iterdir()) == ["rapport annuel.pdf"]
    # Une deuxième fois : rien n'est écrasé.
    await tool.run(tool.parse({"element": "Rapport annuel"}), ctx(tmp_path))
    assert (folder / "rapport annuel (2).pdf").exists()
    # Le PDF se lit ensuite, à part et comme une donnée externe.
    read = await ReadFile().run(
        PathArgs.model_validate({"chemin": str(folder / "rapport annuel.pdf")}),
        ctx(tmp_path),
    )
    assert "Bonjour depuis le PDF" in read.text
    assert read.external


async def test_a_button_and_a_file_address_download_too(
    browser: Any, site: str, tmp_path: Path
) -> None:
    session, folder = browser
    await session.goto(f"{site}/docs")
    saved = await session.download("Exporter", None, None)
    assert saved.path == folder / "tableau.csv"
    assert saved.kind == "tableau CSV"
    by_url = await session.download(None, None, f"{site}/rapport.pdf")
    assert by_url.path.name == "rapport annuel.pdf"
    # Ouvrir l'adresse d'un fichier comme une page : Jarvis dit d'utiliser l'outil dédié.
    with pytest.raises(InvalidInputError, match="navigateur_telecharger"):
        await BrowserOpen(session).run(
            OpenArgs.model_validate({"url": f"{site}/rapport.pdf"}), ctx(tmp_path)
        )
    with pytest.raises(NotFoundError) as nothing:
        await session.download("Qui sommes-nous", None, None)  # une page, pas un fichier
    assert nothing.value.code == "no_download"


async def gone(download: Any) -> bool:
    """Le téléchargement ne laisse rien : annulé, ou son fichier effacé."""
    try:
        if await download.failure():  # annulé
            return True
        return not await anyio.Path(await download.path()).exists()
    except TargetClosedError:  # effacé : Playwright ne le connaît plus
        return True


async def test_a_page_cannot_download_on_its_own(browser: Any, site: str) -> None:
    session, folder = browser
    started: list[Any] = []
    context = await session._context(False)

    def watch(page: Any) -> None:
        page.on("download", lambda download: started.append(download))  # noqa: PLW0108

    context.on("page", watch)
    view = await session.goto(f"{site}/piege")  # la page part aussitôt vers un fichier
    assert view.title == "Piège"
    for _ in range(50):
        if started and await gone(started[0]):
            break
        await asyncio.sleep(0.1)
    assert started
    assert await gone(started[0])  # annulé, ou effacé s'il avait fini avant
    assert not folder.exists()


async def test_a_file_too_big_is_deleted(
    browser: Any, site: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    session, folder = browser
    monkeypatch.setattr(files, "MAX_DOWNLOAD_BYTES", 100)
    await session.goto(f"{site}/docs")
    with pytest.raises(InvalidInputError) as big:
        await session.download("Rapport annuel", None, None)
    assert big.value.code == "download_too_big"
    assert not folder.exists()


async def test_a_file_is_attached_by_its_field_or_by_the_button_that_picks_it(
    browser: Any, site: str, tmp_path: Path
) -> None:
    session, _ = browser
    cv = tmp_path / "Documents" / "cv.pdf"
    cv.parent.mkdir()
    cv.write_bytes(tiny_pdf("CV"))
    view = await session.goto(f"{site}/envoi")
    assert {"ref": 1, "kind": "fichier", "label": "CV", "detail": "aucun fichier"} in view.elements
    hidden = {"ref": 2, "kind": "fichier", "label": "Ajouter une photo", "detail": "aucun fichier"}
    assert hidden in view.elements  # le champ est caché : son libellé le remplace
    tool = BrowserUpload(session, tmp_path)
    args = tool.parse({"element": "CV", "chemin": "~/Documents/cv.pdf"})
    assert tool.describe(args).startswith("Joindre le fichier ~/Documents/cv.pdf (")
    out = await tool.run(args, ctx(tmp_path))
    assert out.text.startswith("Fichier joint : ~/Documents/cv.pdf. Le formulaire n'est pas")
    assert "CV : cv.pdf" in out.text
    photo = await session.upload("Ajouter une photo", None, cv)
    assert "Photo : cv.pdf" in photo.text
    with pytest.raises(InvalidInputError) as button:
        await session.upload("Valider", None, cv)
    assert button.value.code == "not_a_file_field"


async def test_secrets_and_folders_never_leave(tmp_path: Path) -> None:
    (tmp_path / ".ssh").mkdir()
    (tmp_path / ".ssh" / "id_ed25519").write_text("clé")
    (tmp_path / "projet").mkdir()
    (tmp_path / "projet" / ".env").write_text("SECRET=1")
    tool = BrowserUpload(cast(BrowserSession, None), tmp_path)
    for raw in ("~/.ssh/id_ed25519", "~/projet/.env", "/etc/passwd"):
        args = tool.parse({"element": "CV", "chemin": raw})
        assert f"« {raw} »" in tool.describe(args)  # refusé : montré tel quel
        with pytest.raises(BlockedTargetError):
            await tool.run(args, ctx(tmp_path))
    with pytest.raises(NotFoundError):
        await tool.run(tool.parse({"element": "CV", "chemin": "~/projet"}), ctx(tmp_path))


def test_download_arguments_name_one_source() -> None:
    tool = BrowserDownload(cast(BrowserSession, None), Path("/"))
    for raw in ({}, {"element": "Rapport", "url": "https://exemple.fr/a.pdf"}, {"numero": 2}):
        with pytest.raises(InvalidToolArgumentsError):
            tool.parse(raw)
    assert tool.describe(tool.parse({"element": "Rapport", "numero": 3})) == (
        "Télécharger le fichier de « Rapport » (n° 3) dans Téléchargements/Jarvis"
    )


def test_the_download_folder_follows_the_desktop_language(tmp_path: Path) -> None:
    assert download_dir(tmp_path) == tmp_path / "Downloads" / "Jarvis"
    config = tmp_path / ".config"
    config.mkdir()
    (config / "user-dirs.dirs").write_text('XDG_DOWNLOAD_DIR="$HOME/Téléchargements"\n')
    assert download_dir(tmp_path) == tmp_path / "Téléchargements" / "Jarvis"
    (config / "user-dirs.dirs").write_text('XDG_DOWNLOAD_DIR="/ailleurs/Downloads"\n')
    assert download_dir(tmp_path) == tmp_path / "Downloads" / "Jarvis"


def test_names_sizes_and_kinds(tmp_path: Path) -> None:
    assert safe_name("../../.bashrc") == "bashrc"
    assert safe_name("a\x00b\nc.txt") == "a_b_c.txt"
    assert safe_name("...") == "fichier"
    long = safe_name("x" * 300 + ".pdf")
    assert len(long) == 120
    assert long.endswith(".pdf")
    (tmp_path / "a.txt").write_text("")
    (tmp_path / "a (2).txt").write_text("")
    assert free_path(tmp_path, "a.txt").name == "a (3).txt"
    assert kind_of(Path("x.zip")) == "archive ZIP"
    assert kind_of(Path("x.blend")) == "fichier BLEND"
    assert kind_of(Path("LISEZMOI")) == "fichier"
    assert [size_text(n) for n in (12, 2048, 3 * 1024 * 1024 + 300_000)] == [
        "12 octets",
        "2 Ko",
        "3,3 Mo",
    ]


async def test_a_broken_pdf_is_refused_without_harm(tmp_path: Path) -> None:
    broken = tmp_path / "abime.pdf"
    broken.write_bytes(b"%PDF-1.4\n\x00\x01 rien de lisible")
    with pytest.raises(InvalidInputError, match="illisible"):
        await ReadFile().run(PathArgs.model_validate({"chemin": str(broken)}), ctx(tmp_path))
