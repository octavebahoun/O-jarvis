"""Révoquer un domaine du navigateur de Jarvis ne touche pas les autres (#35)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from ojarvis.browser.vault import CookieVault
from ojarvis.services import Services
from tests.test_browser import PASSWORD, add_plain, make_profile


def test_a_cookie_another_grant_needs_stays(tmp_path: Path) -> None:
    vault = CookieVault(tmp_path / "coffre.bin", lambda: "cle-locale")
    vault.merge(
        [
            {"name": "sso", "value": "1", "domain": ".exemple.fr", "path": "/"},
            {"name": "app", "value": "2", "domain": "app.exemple.fr", "path": "/"},
            {"name": "www", "value": "3", "domain": "www.exemple.fr", "path": "/"},
        ]
    )
    # Deux sites voisins partagent « .exemple.fr » : révoquer l'un le laisse à l'autre.
    assert vault.remove_domain("app.exemple.fr", keep={"www.exemple.fr"}) == 1
    assert {c["name"] for c in vault.load()["cookies"]} == {"sso", "www"}
    # Plus aucun autre domaine autorisé : tout ce qui lui servait part.
    assert vault.remove_domain("www.exemple.fr") == 2
    assert vault.load()["cookies"] == []


def revoked(client: TestClient, domain: str) -> dict[str, Any]:
    """La dernière révocation de ce domaine au journal."""
    items = client.get("/v1/audit").json()["items"]
    return next(
        i
        for i in items
        if i["action"] == "navigateur.cookies_revoques" and i["details"]["domaine"] == domain
    )


def test_nested_domains_are_revoked_without_breaking_each_other(
    client: TestClient, services: Services, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = services.config.user_home
    assert home is not None
    # Sans cookie de domaine, exemple.fr et app.exemple.fr sont deux sites de la liste.
    add_plain(make_profile(home), "www.exemple.fr", "app.exemple.fr")
    monkeypatch.setattr("ojarvis.browser.service.safe_storage_password", lambda app: PASSWORD)
    batch = "/v1/browser/cookies/batch"
    both = {"source": "chrome:Default", "domains": ["exemple.fr", "app.exemple.fr"]}
    assert client.post(batch, json=both).status_code == 200
    session = services.browser.session

    # Révoquer le parent : app.exemple.fr garde son cookie et sa session.
    assert client.delete("/v1/browser/cookies/exemple.fr").status_code == 204
    assert revoked(client, "exemple.fr")["details"]["cookies_effaces"] == 1
    assert session.uses_identity("https://app.exemple.fr/")
    assert not session.uses_identity("https://www.exemple.fr/")

    # Le parent de nouveau autorisé couvre app.exemple.fr : la révocation le dit, sans
    # rien effacer ni prétendre couper l'accès.
    parent = {"source": "chrome:Default", "domains": ["exemple.fr"]}
    assert client.post(batch, json=parent).status_code == 200
    assert client.delete("/v1/browser/cookies/app.exemple.fr").status_code == 204
    child = revoked(client, "app.exemple.fr")
    assert child["details"]["reste_couvert_par"] == ["exemple.fr"]
    assert child["details"]["cookies_effaces"] == 0
    assert "reste couvert par exemple.fr" in child["summary"]
    assert session.uses_identity("https://app.exemple.fr/")


def test_revoking_everything_goes_from_parents_to_children(
    client: TestClient, services: Services, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = services.config.user_home
    assert home is not None
    add_plain(make_profile(home), "www.exemple.fr", "app.exemple.fr")
    monkeypatch.setattr("ojarvis.browser.service.safe_storage_password", lambda app: PASSWORD)
    both = {"source": "chrome:Default", "domains": ["app.exemple.fr", "exemple.fr"]}
    assert client.post("/v1/browser/cookies/batch", json=both).status_code == 200
    # Le parent d'abord : aucun domaine n'est dit « encore couvert » par un domaine
    # qui disparaît juste après.
    assert client.delete("/v1/browser/cookies").json() == {
        "revoked": ["exemple.fr", "app.exemple.fr"]
    }
    assert revoked(client, "app.exemple.fr")["details"]["reste_couvert_par"] == []
    assert not services.browser.session.uses_identity("https://app.exemple.fr/")
