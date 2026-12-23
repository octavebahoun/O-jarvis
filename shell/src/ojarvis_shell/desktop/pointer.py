"""Cliquer à l'écran (#48) par le portail de contrôle à distance de GNOME.

Sous Wayland, une application ne pilote pas la souris : elle passe par le portail
`org.freedesktop.portal.RemoteDesktop` (D-Bus). La première fois, GNOME te demande
l'autorisation ; elle est retenue (jeton de reprise, lisible par toi seul) jusqu'à ce que tu
la retires dans les Paramètres. Sans ton accord, aucun clic n'est possible.

Chaque geste ouvre une session, puis la ferme : l'indicateur de partage de GNOME ne reste pas
allumé. Le pointeur glisse jusqu'à sa cible (on le voit arriver) avant de cliquer ; le clavier
sert à ramener une fenêtre devant (la vue des activités, le nom de l'application, Entrée). Ni
`ydotool`, ni démon lancé en root.
"""

from __future__ import annotations

import asyncio
import contextlib
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from ojarvis.core.errors import UnavailableError
from ojarvis.core.logs import get_logger

log = get_logger(__name__)

PORTAL = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
KEYBOARD = 1  # types de périphérique du portail
POINTER = 2
MONITOR = 1  # type de source du portail
PERSIST_UNTIL_REVOKED = 2
BTN_LEFT = 272  # code evdev du bouton gauche

#: Le pointeur glisse jusqu'à sa cible : assez lent pour qu'on le voie, assez vif pour la démo.
GLIDE_S = 0.5
GLIDE_STEPS = 15

#: Touches (keysyms X11) : la vue des activités, valider, annuler.
SUPER = 0xFFEB
RETURN = 0xFF0D
ESCAPE = 0xFF1B
CONTROL = 0xFFE3
END = 0xFF57
#: Le temps entre deux lettres tapées dans la recherche de GNOME.
TYPE_PAUSE_S = 0.03
#: Le temps laissé pour répondre à la fenêtre d'autorisation de GNOME.
ANSWER_TIMEOUT_S = 90.0
REQUEST_TIMEOUT_S = 15.0


@dataclass(frozen=True, slots=True)
class Stream:
    """L'écran partagé par le portail : son identifiant et sa taille (pixels logiques)."""

    node: int
    width: int
    height: int


class Pointer(Protocol):
    async def click(self, x: int, y: int, image_size: tuple[int, int]) -> None: ...


@dataclass(frozen=True, slots=True)
class Key:
    keysym: int


@dataclass(frozen=True, slots=True)
class Text:
    text: str


@dataclass(frozen=True, slots=True)
class Pause:
    seconds: float


@dataclass(frozen=True, slots=True)
class Check:
    """Une vérification en cours de route (une capture lue par Muse Spark) : fausse, la suite
    n'est pas tapée, la vue est refermée (Échap) et l'erreur dit pourquoi."""

    passed: Callable[[], Awaitable[bool]]
    failure: str


@dataclass(frozen=True, slots=True)
class Chord:
    """Une touche tapée pendant qu'une autre est tenue (Ctrl+A : tout sélectionner)."""

    held: int
    keysym: int


KeyStep = Key | Chord | Text | Pause | Check


class Keyboard(Protocol):
    async def keys(self, steps: Sequence[KeyStep]) -> None: ...


def keysym(char: str) -> int:
    """La touche d'un caractère : son code (ASCII et Latin-1), sinon le keysym Unicode."""
    code = ord(char)
    return code if 0x20 <= code <= 0x7E or 0xA0 <= code <= 0xFF else 0x01000000 + code


def to_stream(x: int, y: int, image_size: tuple[int, int], stream: Stream) -> tuple[float, float]:
    """Un point de la capture → le même point sur l'écran partagé (échelle comprise)."""
    width, height = image_size
    if not (width and height and stream.width and stream.height):
        raise UnavailableError("Taille de l'écran inconnue : clic annulé.")
    if abs(width / height - stream.width / stream.height) > 0.02:
        raise UnavailableError(
            "La capture et l'écran partagé n'ont pas la même forme (plusieurs écrans ?) : "
            "le clic est annulé plutôt que de tomber à côté. Un seul écran pour l'instant."
        )
    return x * stream.width / width, y * stream.height / height


def _variant(results: dict[str, Any], key: str, default: Any = None) -> Any:
    value = results.get(key)
    return value[1] if isinstance(value, tuple) and len(value) == 2 else default


def stale_grant(token_used: bool, started: dict[str, Any]) -> bool:
    """Un accord retenu d'avant le clavier : GNOME le restaure en silence avec le pointeur
    seul, et chaque touche tapée serait perdue. Il faut le redemander (2/11/2026)."""
    granted = int(_variant(started, "devices", KEYBOARD | POINTER))
    return token_used and not granted & KEYBOARD


class PortalPointer:
    """Le pointeur et le clavier par le portail, avec `jeepney` (déjà utilisé pour les
    captures d'écran)."""

    def __init__(self, token_file: Path) -> None:
        self._token_file = token_file
        #: Où le pointeur s'est arrêté (coordonnées du flux) : le geste suivant part de là.
        self._last: tuple[float, float] | None = None

    def _restore_token(self) -> str | None:
        try:
            return self._token_file.read_text(encoding="utf-8").strip() or None
        except OSError:
            return None

    def _save_token(self, token: str) -> None:
        self._token_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._token_file.write_text(token, encoding="utf-8")
        self._token_file.chmod(0o600)

    async def click(self, x: int, y: int, image_size: tuple[int, int]) -> None:
        """Glisse jusqu'au point de la capture, puis clique (bouton gauche)."""
        async with self._remote("Clic") as remote:
            sx, sy = to_stream(x, y, image_size, remote.stream)
            start = self._last or (remote.stream.width / 2, remote.stream.height / 2)
            for step in range(1, GLIDE_STEPS + 1):
                ease = 1 - (1 - step / GLIDE_STEPS) ** 3  # vif au départ, posé à l'arrivée
                await remote.move(
                    start[0] + (sx - start[0]) * ease, start[1] + (sy - start[1]) * ease
                )
                await asyncio.sleep(GLIDE_S / GLIDE_STEPS)
            await remote.button(pressed=True)
            await remote.button(pressed=False)
            self._last = (sx, sy)
            log.info("portal_clicked")

    async def keys(self, steps: Sequence[KeyStep]) -> None:
        """Des touches, du texte, des pauses et des vérifications, dans une seule session."""
        async with self._remote("Saisie") as remote:
            for step in steps:
                if isinstance(step, Key):
                    await remote.tap(step.keysym)
                elif isinstance(step, Chord):
                    await remote.chord(step.held, step.keysym)
                elif isinstance(step, Text):
                    for char in step.text:
                        await remote.tap(keysym(char))
                        await asyncio.sleep(TYPE_PAUSE_S)
                elif isinstance(step, Pause):
                    await asyncio.sleep(step.seconds)
                elif not await step.passed():
                    await remote.tap(ESCAPE)
                    raise UnavailableError(step.failure)
            log.info("portal_typed")

    @contextlib.asynccontextmanager
    async def _remote(self, what: str) -> AsyncIterator[_Remote]:
        from jeepney.io.asyncio import open_dbus_router  # noqa: PLC0415

        try:
            async with open_dbus_router(bus="SESSION") as router, self._session(router) as remote:
                yield remote
        except UnavailableError:
            raise
        except Exception as exc:
            log.warning("portal_input_failed", error=type(exc).__name__)
            raise UnavailableError(
                f"{what} impossible par le portail de GNOME ({type(exc).__name__})."
            ) from exc

    @contextlib.asynccontextmanager
    async def _session(self, router: Any) -> AsyncIterator[_Remote]:
        from jeepney import DBusAddress, new_method_call  # noqa: PLC0415

        remote = DBusAddress(PORTAL_PATH, PORTAL, "org.freedesktop.portal.RemoteDesktop")
        screencast = DBusAddress(PORTAL_PATH, PORTAL, "org.freedesktop.portal.ScreenCast")
        request = _Requests(router)
        created = await request.call(
            lambda token: new_method_call(
                remote,
                "CreateSession",
                "a{sv}",
                ({"handle_token": ("s", token), "session_handle_token": ("s", token)},),
            )
        )
        session = str(_variant(created, "session_handle", ""))
        if not session:
            raise UnavailableError("GNOME n'a pas ouvert de session de contrôle.")
        try:
            devices: dict[str, Any] = {
                "types": ("u", KEYBOARD | POINTER),
                "persist_mode": ("u", PERSIST_UNTIL_REVOKED),
            }
            token = self._restore_token()
            if token:
                devices["restore_token"] = ("s", token)
            await request.call(
                lambda handle: new_method_call(
                    remote,
                    "SelectDevices",
                    "oa{sv}",
                    (session, {**devices, "handle_token": ("s", handle)}),
                )
            )
            # Des coordonnées absolues demandent l'écran partagé (un seul, sans curseur).
            await request.call(
                lambda handle: new_method_call(
                    screencast,
                    "SelectSources",
                    "oa{sv}",
                    (
                        session,
                        {
                            "types": ("u", MONITOR),
                            "multiple": ("b", False),
                            "handle_token": ("s", handle),
                        },
                    ),
                )
            )
            started = await request.call(
                lambda handle: new_method_call(
                    remote,
                    "Start",
                    "osa{sv}",
                    (session, "", {"handle_token": ("s", handle)}),
                ),
                wait_s=ANSWER_TIMEOUT_S,
                refused=(
                    "Refusé : GNOME n'a pas reçu ton autorisation de contrôler le pointeur et "
                    "le clavier. Rien n'a été fait."
                ),
            )
            if stale_grant(bool(token), started):
                log.info("portal_grant_without_keyboard")
                self._token_file.unlink(missing_ok=True)
                async with self._session(router) as fresh:  # GNOME redemande, clavier compris
                    yield fresh
                return
            new_token = _variant(started, "restore_token")
            if new_token:
                self._save_token(str(new_token))
            streams = _variant(started, "streams", []) or []
            if not streams:
                raise UnavailableError("GNOME n'a partagé aucun écran : clic annulé.")
            node, properties = streams[0]
            width, height = _variant(properties, "size", (0, 0))
            stream = Stream(int(node), int(width), int(height))
            yield _Remote(router, remote, session, stream)
        finally:
            closing = DBusAddress(session, PORTAL, "org.freedesktop.portal.Session")
            try:
                await _send(router, new_method_call(closing, "Close"))
            except Exception:
                log.warning("portal_session_not_closed")


@dataclass(frozen=True, slots=True)
class _Remote:
    """Une session ouverte du portail : le pointeur et le clavier."""

    router: Any
    remote: Any
    session: str
    stream: Stream

    async def _notify(self, member: str, signature: str, *args: Any) -> None:
        from jeepney import new_method_call  # noqa: PLC0415

        message = new_method_call(self.remote, member, signature, (self.session, {}, *args))
        await _send(self.router, message)

    async def move(self, sx: float, sy: float) -> None:
        await self._notify("NotifyPointerMotionAbsolute", "oa{sv}udd", self.stream.node, sx, sy)

    async def button(self, *, pressed: bool) -> None:
        await self._notify("NotifyPointerButton", "oa{sv}iu", BTN_LEFT, 1 if pressed else 0)

    async def tap(self, key: int) -> None:
        await self._notify("NotifyKeyboardKeysym", "oa{sv}iu", key, 1)
        await self._notify("NotifyKeyboardKeysym", "oa{sv}iu", key, 0)

    async def chord(self, held: int, key: int) -> None:
        await self._notify("NotifyKeyboardKeysym", "oa{sv}iu", held, 1)
        try:
            await self.tap(key)
        finally:
            await self._notify("NotifyKeyboardKeysym", "oa{sv}iu", held, 0)


async def _send(router: Any, message: Any) -> Any:
    """Un appel D-Bus, borné dans le temps (le routeur de jeepney n'a pas de délai)."""
    import asyncio  # noqa: PLC0415

    return await asyncio.wait_for(router.send_and_get_reply(message), REQUEST_TIMEOUT_S)


class _Requests:
    """Une méthode du portail rend un objet « Request » ; sa réponse arrive par un signal,
    auquel on s'abonne avant de poser la question."""

    def __init__(self, router: Any) -> None:
        self._router = router
        sender = (router.unique_name or "").lstrip(":").replace(".", "_")
        self._prefix = f"{PORTAL_PATH}/request/{sender}/"

    async def call(
        self,
        build: Callable[[str], Any],
        *,
        wait_s: float = REQUEST_TIMEOUT_S,
        refused: str = "GNOME a refusé la demande : clic annulé.",
    ) -> dict[str, Any]:
        import asyncio  # noqa: PLC0415

        from jeepney import MatchRule  # noqa: PLC0415
        from jeepney.bus_messages import message_bus  # noqa: PLC0415

        handle = "ojarvis" + secrets.token_hex(6)
        rule = MatchRule(
            type="signal",
            interface="org.freedesktop.portal.Request",
            member="Response",
            path=self._prefix + handle,
        )
        await _send(self._router, message_bus.AddMatch(rule))
        with self._router.filter(rule) as responses:
            await _send(self._router, build(handle))
            try:
                signal = await asyncio.wait_for(responses.get(), wait_s)
            except TimeoutError as exc:
                raise UnavailableError(
                    "GNOME n'a pas répondu à temps (fenêtre d'autorisation restée ouverte ?) : "
                    "rien n'a été cliqué."
                ) from exc
        code, results = signal.body
        if code != 0:
            raise UnavailableError(refused)
        return dict(results)
