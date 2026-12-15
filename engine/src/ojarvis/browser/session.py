"""Le navigateur de Jarvis : Chromium piloté par Playwright, jamais ton propre navigateur.

- Deux contextes isolés : un anonyme (aucun cookie, lecture libre) et un « identité »,
  chargé depuis le coffre avec les seuls domaines que tu as autorisés. Y naviguer, c'est
  utiliser un cookie : niveau 2. Une page anonyme piégée n'a donc jamais tes sessions.
- Tout le trafic passe par un proxy de garde (`proxy.py`) : seules les adresses publiques
  sont joignables, redirections comprises (pas le moteur, la box ni le réseau local).
- On lit le texte visible et la liste numérotée des boutons, liens et champs ; on agit en
  les désignant par leur nom, comme on le dirait à quelqu'un, ou par leur numéro quand deux
  portent le même nom (le nom est alors revérifié : `refs.py`).
- Connexion : une fenêtre visible où tu te connectes toi-même ; Jarvis ne tape jamais
  un mot de passe ni un numéro de carte.
- Voir Jarvis agir (#34) : la page est filmée pour l'app (`live.py`), et l'option
  « Montrer le navigateur » ouvre Chromium en fenêtre plutôt qu'en arrière-plan.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import anyio.to_thread

from ojarvis.browser.files import Saved, attach, fetch, file_target, go_to_file
from ojarvis.browser.gestures import check, choose
from ojarvis.browser.live import LiveView
from ojarvis.browser.login import _LoginWindow, install_chromium
from ojarvis.browser.page import (
    _LINKS_SCRIPT,
    _PROTECTED_FIELD_JS,
    _SCREEN_TEXT_JS,
    _TABLES_SCRIPT,
    _TEXT_FIELD_JS,
    MAX_LINKS,
    MAX_TEXT,
    PageView,
    _by_name,
    _field_by_name,
    _settle,
    _signature,
)
from ojarvis.browser.proxy import GuardProxy
from ojarvis.browser.refs import ElementRefs
from ojarvis.browser.vault import CookieVault, State, in_domain
from ojarvis.core.errors import ConflictError, InvalidInputError, NotFoundError, UnavailableError
from ojarvis.core.logs import get_logger
from ojarvis.tools.guards import check_public_url

log = get_logger(__name__)

NAVIGATION_TIMEOUT_MS = 20_000
ACTION_TIMEOUT_MS = 6_000


class BrowserSession:
    def __init__(
        self,
        vault: CookieVault,
        *,
        allowed_hosts: tuple[str, ...] = (),
        granted: Callable[[], set[str]] = set,
        proxy: GuardProxy | None = None,
        visible: Callable[[], bool] = lambda: False,
        live: LiveView | None = None,
        downloads: Path | None = None,
    ) -> None:
        self._vault = vault
        #: `Téléchargements/Jarvis` ; sans lui, rien n'est téléchargé.
        self._downloads = downloads
        #: Vrai le temps de `navigateur_telecharger` : tout autre téléchargement est annulé.
        self._expecting = False
        #: Chromium en fenêtre (option « Montrer le navigateur »), relu à chaque lancement.
        self._visible = visible
        self._headless: bool | None = None
        self.live = live
        self._allowed_hosts = allowed_hosts
        #: Domaines autorisés (non révoqués), relus à chaque décision.
        self._granted = granted
        self._playwright: Any = None
        self._browser: Any = None
        self._contexts: dict[bool, Any] = {}
        self._page: Any = None
        self._page_identity = False
        #: Les éléments numérotés de la dernière lecture de la page.
        self._refs = ElementRefs()
        self._lock = asyncio.Lock()
        # Proxy de garde partagé avec les autres outils web (sinon, le sien).
        self._proxy = proxy or GuardProxy(allowed_hosts=allowed_hosts)
        self._owns_proxy = proxy is None
        self._login: _LoginWindow | None = None

    # ------------------------------------------------------------------ décisions

    def uses_identity(self, url: str) -> bool:
        """L'adresse appartient à un domaine autorisé : y aller utilise tes cookies."""
        host = (urlsplit(url.strip()).hostname or "").lower()
        return bool(host) and any(in_domain(host, d) for d in self._granted())

    @property
    def on_identity_page(self) -> bool:
        return self._page is not None and self._page_identity

    # ------------------------------------------------------------------ cycle de vie

    async def _start(self) -> Any:
        if self._playwright is None:
            try:
                from playwright.async_api import async_playwright  # noqa: PLC0415
            except ImportError as exc:  # pragma: no cover - dépendance du moteur
                raise UnavailableError("Navigateur indisponible (Playwright absent).") from exc
            self._playwright = await async_playwright().start()
        return self._playwright

    async def _launch(self, *, headless: bool) -> Any:
        """Chromium dont tout le trafic passe par le proxy de garde (adresses publiques)."""
        playwright = await self._start()
        port = await self._proxy.start()
        return await playwright.chromium.launch(
            headless=headless,
            # Playwright fait aussi passer les adresses locales par le proxy (« <-loopback> »).
            proxy={"server": f"http://127.0.0.1:{port}"},
            args=["--force-webrtc-ip-handling-policy=disable_non_proxied_udp"],
        )

    async def _context(self, identity: bool) -> Any:
        headless = not self._visible()
        browser = self._browser
        if browser is not None and (not browser.is_connected() or self._headless != headless):
            # Fenêtre fermée à la main, ou l'option « Montrer le navigateur » a changé.
            await self._drop_browser()
        context = self._contexts.get(identity)
        if context is not None:
            return context
        if self._browser is None:
            try:
                self._browser = await self._launch(headless=headless)
            except Exception as exc:
                # App installée : Chromium se télécharge au premier usage (~170 Mo), une fois.
                if "Executable doesn't exist" not in str(exc) or not await install_chromium():
                    raise UnavailableError(
                        "Navigateur indisponible (Chromium de Playwright absent ou "
                        "impossible à télécharger)."
                    ) from exc
                self._browser = await self._launch(headless=headless)
            self._headless = headless
        state: State | None = None
        if identity:
            state = await anyio.to_thread.run_sync(self._vault.load)
        context = await self._new_context(self._browser, state)
        self._contexts[identity] = context
        return context

    async def _new_context(self, browser: Any, state: State | None) -> Any:
        context = await browser.new_context(
            storage_state=state,
            locale="fr-FR",
            timezone_id="Europe/Paris",
            viewport={"width": 1280, "height": 900},
            accept_downloads=True,  # puis annulés, sauf par navigateur_telecharger
            service_workers="block",
        )
        context.set_default_timeout(ACTION_TIMEOUT_MS)
        context.on("page", self._adopt)
        return context

    def _adopt(self, page: Any) -> None:
        """Une page ouverte par un clic (nouvel onglet) devient la page courante."""
        page.on("download", self._stray)
        if self._page is not None and page.context == self._page.context:
            self._page = page

    async def _stray(self, download: Any) -> None:
        """Un téléchargement que tu n'as pas validé (une page qui en lance un seule) : annulé."""
        if not self._expecting:
            with contextlib.suppress(Exception):
                await download.cancel()
            with contextlib.suppress(Exception):  # un petit fichier a pu finir : on l'efface
                await download.delete()

    async def change_vault[T](self, change: Callable[[], T]) -> T:
        """Modifie le coffre (import, révocation, connexion) sans course avec une page en
        cours ; le contexte « identité » sera rechargé avec les nouvelles autorisations."""
        async with self._lock:
            result = await anyio.to_thread.run_sync(change)
            context = self._contexts.pop(True, None)
            if self._page_identity:
                self._page = None
                self._page_identity = False
            if context is not None:
                with contextlib.suppress(Exception):
                    await context.close()
            return result

    async def _drop_browser(self) -> None:
        if self.live is not None:
            await self.live.stop()
        for context in list(self._contexts.values()):
            with contextlib.suppress(Exception):
                await context.close()
        self._contexts.clear()
        self._page = None
        self._page_identity = False
        browser, self._browser = self._browser, None
        if browser is not None:
            with contextlib.suppress(Exception):
                await browser.close()

    async def _watch(self) -> None:
        """La page courante est filmée pour l'app (et le reste un moment après l'action)."""
        if self.live is not None and self._page is not None and not self._page.is_closed():
            await self.live.follow(self._page)

    async def close(self) -> None:
        async with self._lock:
            await self._close_login()
            if self.live is not None:
                await self.live.close()
            await self._drop_browser()
            playwright, self._playwright = self._playwright, None
            if playwright is not None:
                with contextlib.suppress(Exception):
                    await playwright.stop()
            if self._owns_proxy:
                await self._proxy.close()

    async def _persist(self) -> None:
        """Après un passage sur un domaine autorisé : sessions remises au coffre (filtrées)."""
        if not self._page_identity:
            return
        context = self._contexts.get(True)
        if context is None:
            return
        state = await context.storage_state()
        domains = self._granted()
        await anyio.to_thread.run_sync(self._vault.replace_domains, state, domains)

    # ------------------------------------------------------------------ lecture

    async def _view(self, page: Any, *, screen: bool = False) -> PageView:
        """La page lue : son texte depuis le haut, ou (`screen`, après un défilement) celui de
        l'écran et des deux suivants, avec la position dans la page."""
        with contextlib.suppress(Exception):
            await page.wait_for_load_state("domcontentloaded", timeout=ACTION_TIMEOUT_MS)
        title = await page.title()
        position = ""
        if screen:
            seen = await page.evaluate(_SCREEN_TEXT_JS, MAX_TEXT)
            text = seen["text"]
            position = (
                "bas de la page atteint" if seen["end"] else f"{seen['percent']} % de la page"
            )
        else:
            # innerText : le texte affiché seulement (un texte masqué en CSS n'y entre pas).
            text = await page.locator("body").inner_text(timeout=ACTION_TIMEOUT_MS)
            text = "\n".join(line.strip() for line in text.splitlines() if line.strip())
            if len(text) > MAX_TEXT:
                text = text[:MAX_TEXT] + "\n[…page tronquée : fais-la défiler pour la suite]"
        elements = await self._refs.capture(page)
        return PageView(title, page.url, text, list(elements), self._page_identity, position)

    async def _page_for(self, url: str) -> tuple[str, Any]:
        """L'adresse vérifiée et la page du bon contexte (anonyme, ou avec tes cookies)."""
        target = await check_public_url(url, allowed_hosts=self._allowed_hosts)
        identity = self.uses_identity(target)
        context = await self._context(identity)
        if self._page is None or self._page.is_closed() or self._page_identity != identity:
            if self._page is not None and not self._page.is_closed():
                with contextlib.suppress(Exception):
                    await self._page.close()
            self._page = await context.new_page()
            self._page_identity = identity
        return target, self._page

    async def goto(self, url: str) -> PageView:
        async with self._lock:
            target, page = await self._page_for(url)
            await self._watch()  # on voit la page se charger
            try:
                await page.goto(
                    target, wait_until="domcontentloaded", timeout=NAVIGATION_TIMEOUT_MS
                )
            except Exception as exc:
                if "Download is starting" not in str(exc):
                    raise
                raise InvalidInputError(
                    "Cette adresse est un fichier, pas une page : télécharge-le avec "
                    "navigateur_telecharger.",
                    code="is_a_download",
                ) from None
            await _settle(self._page)
            view = await self._view(self._page)
            await self._persist()
            await self._watch()
            return view

    def _require_page(self) -> Any:
        if self._page is None or self._page.is_closed():
            raise NotFoundError("Aucune page ouverte dans le navigateur de Jarvis.")
        return self._page

    async def current(self) -> PageView:
        async with self._lock:
            return await self._view(self._require_page())

    async def links(self) -> tuple[PageView, list[dict[str, str]]]:
        async with self._lock:
            page = self._require_page()
            return await self._view(page), list(await page.evaluate(_LINKS_SCRIPT, MAX_LINKS))

    async def tables(self) -> tuple[PageView, list[list[list[str]]]]:
        async with self._lock:
            page = self._require_page()
            return await self._view(page), list(await page.evaluate(_TABLES_SCRIPT))

    # ------------------------------------------------------------------ actions

    async def click(self, target: str, ref: int | None = None) -> PageView:
        """Clique sur un bouton ou un lien : par son numéro (`ref`, son nom revérifié) ou,
        sans numéro, par son nom seul s'il n'y a pas de doute."""
        async with self._lock:
            page = self._require_page()
            await self._watch()
            if ref is not None:
                element = await self._refs.find(page, ref, target)
            else:
                element = await _by_name(page, target)
            before = await _signature(page)
            await element.click()
            return await self._after_action(before)

    async def press(self, key: str, target: str | None = None, ref: int | None = None) -> PageView:
        """Appuie sur une touche : sur l'élément n° `ref` (son nom `target` revérifié), ou là
        où se trouve le curseur de la page. Entrée peut envoyer un formulaire : on attend la
        page suivante comme après un clic."""
        async with self._lock:
            page = self._require_page()
            await self._watch()
            before = await _signature(page)
            if ref is not None:
                element = await self._refs.find(page, ref, target or "")
                await element.press(key)
            else:
                await page.keyboard.press(key)
            return await self._after_action(before)

    async def choose(self, target: str, value: str, ref: int | None = None) -> PageView:
        """Choisit une option d'une liste déroulante (désignée par son nom, ou son numéro)."""
        async with self._lock:
            page = self._require_page()
            element = await self._element(page, target, ref)
            await self._watch()
            before = await _signature(page)
            await choose(element, value)
            return await self._after_action(before)

    async def check(self, target: str, checked: bool, ref: int | None = None) -> PageView:
        """Coche ou décoche une case, ou choisit un bouton radio."""
        async with self._lock:
            page = self._require_page()
            element = await self._element(page, target, ref)
            await self._watch()
            before = await _signature(page)
            await check(element, checked)
            return await self._after_action(before)

    async def scroll(self, down: bool) -> PageView:
        """Fait défiler d'un écran ; une page qui charge la suite au défilement a le temps de
        l'ajouter. Le texte rendu est celui de l'écran où l'on arrive."""
        async with self._lock:
            page = self._require_page()
            await self._watch()
            before = await _signature(page)
            await page.evaluate(
                "(d) => window.scrollBy({top: d * window.innerHeight * 0.9})", 1 if down else -1
            )
            await _settle(page, before=before)
            return await self._view(page, screen=True)

    # ------------------------------------------------------------------ fichiers

    async def download(self, target: str | None, ref: int | None, url: str | None) -> Saved:
        """Télécharge par un clic sur un lien ou un bouton de la page (son nom, ou son
        numéro), ou en allant à l'adresse d'un fichier ; le range dans Téléchargements/Jarvis."""
        if self._downloads is None:
            raise InvalidInputError("Les téléchargements sont coupés.", code="downloads_off")
        async with self._lock:
            if url is not None:
                address, page = await self._page_for(url)
            else:
                page = self._require_page()
                element = await self._element(page, target or "", ref, field=False)
            await self._watch()
            self._expecting = True
            try:
                if url is not None:
                    return await fetch(page, lambda: go_to_file(page, address), self._downloads)
                return await fetch(page, element.click, self._downloads)
            finally:
                self._expecting = False

    async def upload(self, target: str, ref: int | None, path: Path) -> PageView:
        """Joint un fichier de ton PC par un champ de fichier ou le bouton qui le choisit."""
        async with self._lock:
            page = self._require_page()
            finding = (
                file_target(page, target) if ref is None else self._refs.find(page, ref, target)
            )
            element = await finding
            await self._watch()
            before = await _signature(page)
            await attach(page, element, path)
            return await self._after_action(before)

    async def _element(self, page: Any, target: str, ref: int | None, *, field: bool = True) -> Any:
        if ref is not None:
            return await self._refs.find(page, ref, target)
        return await (_field_by_name if field else _by_name)(page, target)

    async def _after_action(self, before: str | None) -> PageView:
        """Après un geste : la page qui se charge, puis celle qui se dessine, puis sa lecture."""
        with contextlib.suppress(Exception):
            await self._page.wait_for_load_state("domcontentloaded", timeout=NAVIGATION_TIMEOUT_MS)
        await _settle(self._page, before=before)
        view = await self._view(self._page)
        await self._persist()
        await self._watch()  # un geste a pu ouvrir un nouvel onglet
        return view

    async def fill(self, field_name: str, value: str, ref: int | None = None) -> PageView:
        async with self._lock:
            page = self._require_page()
            if ref is not None:
                field = await self._refs.find(page, ref, field_name)
                if not await field.evaluate(_TEXT_FIELD_JS):
                    raise InvalidInputError(
                        f"L'élément n° {ref} n'est pas un champ où écrire.", code="not_a_field"
                    )
            else:
                field = await _field_by_name(page, field_name)
            if await field.evaluate(_PROTECTED_FIELD_JS):
                raise InvalidInputError(
                    "Jarvis ne saisit ni mot de passe ni carte bancaire : connecte-toi "
                    "toi-même (Réglages > Navigateur).",
                    code="secret_field",
                )
            await self._watch()
            await field.fill(value)
            return await self._view(page)

    # ------------------------------------------------------------------ connexion

    @property
    def login_active(self) -> bool:
        return self._login is not None and not self._login.done.is_set()

    async def login_start(
        self, url: str, on_closed: Callable[[], Awaitable[Any]] | None = None
    ) -> None:
        """Fenêtre visible : tu te connectes toi-même. Ferme-la (ou « Terminer ») à la fin."""
        target = await check_public_url(url, allowed_hosts=self._allowed_hosts)
        if self.login_active:
            raise ConflictError("Une fenêtre de connexion est déjà ouverte.", code="login_active")
        await self._close_login()
        try:
            browser = await self._launch(headless=False)
        except Exception as exc:
            raise UnavailableError("Impossible d'ouvrir la fenêtre du navigateur.") from exc
        state = await anyio.to_thread.run_sync(self._vault.load)
        context = await self._new_context(browser, state)
        page = await context.new_page()
        window = _LoginWindow(browser, context, on_closed)
        self._login = window
        page.on("close", lambda *_: window.closed())
        browser.on("disconnected", lambda *_: window.closed())
        try:
            await page.goto(target, wait_until="domcontentloaded", timeout=NAVIGATION_TIMEOUT_MS)
        except Exception as exc:
            await self._close_login()
            raise UnavailableError("La page de connexion ne s'ouvre pas.") from exc
        window.start()

    async def login_finish(self) -> State:
        """Dernier état de la fenêtre de connexion (cookies compris), puis fermeture."""
        window = self._login
        if window is None:
            raise NotFoundError("Aucune fenêtre de connexion ouverte.")
        await window.snapshot()
        await self._close_login()
        return window.state

    async def _close_login(self) -> None:
        window, self._login = self._login, None
        if window is not None:
            await window.close()
