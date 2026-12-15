"""Tous les outils de Jarvis, dans un seul registre (lu par la porte des permissions)."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ojarvis.browser.session import BrowserSession
from ojarvis.tools.base import Tool, ToolRegistry
from ojarvis.tools.browser import (
    BrowserClick,
    BrowserFill,
    BrowserKey,
    BrowserOpen,
    BrowserRead,
)
from ojarvis.tools.browser_fields import BrowserCheck, BrowserChoose, BrowserScroll
from ojarvis.tools.browser_files import BrowserDownload, BrowserUpload
from ojarvis.tools.code import ListCapabilities, RunCode
from ojarvis.tools.files import DeleteFile, ListDirectory, ReadFile, WriteFile
from ojarvis.tools.web import ReadPage, WebSearch


def build_registry(
    browser: BrowserSession, extra: Sequence[Tool[Any]] = (), *, home: Path | None = None
) -> ToolRegistry:
    home = home or Path.home()
    registry = ToolRegistry(
        [
            WebSearch(),
            ReadPage(),
            BrowserOpen(browser),
            BrowserRead(browser),
            BrowserClick(browser),
            BrowserFill(browser),
            BrowserKey(browser),
            BrowserChoose(browser),
            BrowserCheck(browser),
            BrowserScroll(browser),
            BrowserDownload(browser, home),
            BrowserUpload(browser, home),
            ReadFile(),
            ListDirectory(),
            WriteFile(),
            DeleteFile(),
            RunCode(),
            *extra,
        ]
    )
    registry.register(ListCapabilities(registry))
    return registry
