"""La vue des activités de GNOME est-elle ouverte ? GNOME Shell le dit sur D-Bus
(`org.gnome.Shell.OverviewActive`) : pas besoin d'une capture lue par un modèle."""

from __future__ import annotations

from ojarvis.core.logs import get_logger

log = get_logger(__name__)

SHELL = "org.gnome.Shell"
SHELL_PATH = "/org/gnome/Shell"


async def overview_active() -> bool:
    from jeepney import DBusAddress  # noqa: PLC0415
    from jeepney.io.asyncio import open_dbus_router  # noqa: PLC0415
    from jeepney.wrappers import Properties  # noqa: PLC0415

    try:
        async with open_dbus_router(bus="SESSION") as router:
            reply = await router.send_and_get_reply(
                Properties(DBusAddress(SHELL_PATH, SHELL, SHELL)).get("OverviewActive")
            )
    except Exception as exc:  # GNOME Shell absent : la vue n'est pas là
        log.warning("overview_unknown", error=type(exc).__name__)
        return False
    _signature, value = reply.body[0]
    return bool(value)
