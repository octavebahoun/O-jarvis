"""Jarvis agit : plans à valider, journal des actions (lecture seule), outils, navigateur."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from ojarvis.agent.executor import DoubleConfirmationRequiredError
from ojarvis.agent.plans import PlanRecord
from ojarvis.api.deps import ServicesDep
from ojarvis.audit.journal import AuditRecord
from ojarvis.core.errors import NotFoundError

router = APIRouter(prefix="/v1")


# ---------------------------------------------------------------------- plans


class StepOut(BaseModel):
    position: int
    tool: str
    arguments: dict[str, Any]
    why: str
    level: int
    description: str
    status: str
    result: str | None
    error: str | None


class PlanOut(BaseModel):
    id: str
    conversation_id: str | None
    title: str
    request: str
    status: str
    max_level: int
    tainted: bool
    created_at: datetime
    updated_at: datetime
    decided_at: datetime | None
    result: str | None
    steps: list[StepOut]


def _plan(record: PlanRecord) -> PlanOut:
    return PlanOut(
        id=record.id,
        conversation_id=record.conversation_id,
        title=record.title,
        request=record.request,
        status=record.status,
        max_level=record.max_level,
        tainted=record.tainted,
        created_at=record.created_at,
        updated_at=record.updated_at,
        decided_at=record.decided_at,
        result=record.result,
        steps=[
            StepOut(
                position=s.position,
                tool=s.tool,
                arguments=s.arguments,
                why=s.why,
                level=s.level,
                description=s.description,
                status=s.status,
                # Le résultat brut d'une étape reste dans le moteur ; l'interface en voit un aperçu.
                result=s.result[:1500] if s.result else None,
                error=s.error,
            )
            for s in record.steps
        ],
    )


PlanFilter = Literal["pending", "active", "all"]
_FILTERS: dict[str, tuple[str, ...]] = {
    "pending": ("proposed",),
    "active": ("proposed", "approved", "running"),
    "all": (),
}


@router.get("/plans")
async def list_plans(
    services: ServicesDep,
    status: PlanFilter = "all",
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[PlanOut]:
    return [_plan(p) for p in await services.plans.list(_FILTERS[status], limit=limit)]


@router.get("/plans/{plan_id}")
async def get_plan(plan_id: str, services: ServicesDep) -> PlanOut:
    return _plan(await services.plans.get(plan_id))


class ApproveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: Obligatoire pour un plan de niveau 3 (supprimer, installer, changer une permission).
    double_confirm: bool = False


@router.post("/plans/{plan_id}/approve")
async def approve_plan(plan_id: str, body: ApproveIn, services: ServicesDep) -> PlanOut:
    return _plan(await services.executor.approve(plan_id, double_confirm=body.double_confirm))


@router.post("/plans/{plan_id}/refuse")
async def refuse_plan(plan_id: str, services: ServicesDep) -> PlanOut:
    return _plan(await services.executor.refuse(plan_id))


@router.post("/plans/{plan_id}/stop")
async def stop_plan(plan_id: str, services: ServicesDep) -> PlanOut:
    """« Arrêter » : l'étape en cours se termine, les suivantes ne partent pas."""
    return _plan(await services.executor.stop(plan_id))


# ---------------------------------------------------------------------- journal des actions


class AuditOut(BaseModel):
    id: int
    ts: datetime
    actor: str
    action: str
    level: int
    summary: str
    details: dict[str, Any]
    hash: str


class AuditPageOut(BaseModel):
    items: list[AuditOut]
    total: int
    integrity_ok: bool | None
    broken_at: int | None


def _audit(record: AuditRecord) -> AuditOut:
    return AuditOut(
        id=record.id,
        ts=record.ts,
        actor=record.actor,
        action=record.action,
        level=record.level,
        summary=record.summary,
        details=record.details,
        hash=record.hash,
    )


@router.get("/audit")
async def audit_log(
    services: ServicesDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AuditPageOut:
    """Lecture seule : aucune route ne modifie ni n'efface le journal."""
    items, total = await services.journal.recent(limit=limit, offset=offset)
    report = services.journal.integrity
    return AuditPageOut(
        items=[_audit(r) for r in items],
        total=total,
        integrity_ok=report.ok if report else None,
        broken_at=report.broken_at if report else None,
    )


@router.post("/audit/verify")
async def verify_audit(services: ServicesDep) -> dict[str, Any]:
    report = await services.journal.verify()
    return {"ok": report.ok, "count": report.count, "broken_at": report.broken_at}


# ---------------------------------------------------------------------- outils


@router.get("/tools")
async def list_tools(services: ServicesDep) -> list[dict[str, Any]]:
    return services.tools.catalog()


# ---------------------------------------------------------------------- navigateur


class GrantOut(BaseModel):
    domain: str
    source: str
    imported_at: datetime
    count: int


class BrowserOut(BaseModel):
    sources: list[dict[str, str]]
    grants: list[GrantOut]
    login_domain: str | None


@router.get("/browser")
async def browser_state(services: ServicesDep) -> BrowserOut:
    access = services.browser
    return BrowserOut(
        sources=[{"id": s.id, "label": s.label} for s in await access.sources()],
        grants=[
            GrantOut(domain=g.domain, source=g.source, imported_at=g.imported_at, count=g.count)
            for g in await access.grants()
        ],
        login_domain=access.login_domain,
    )


_IMAGE_ID = re.compile(r"^[0-9a-f]{32}$")


@router.get("/images/{image_id}")
async def shown_image(image_id: str, services: ServicesDep) -> Response:
    """Une image jointe à une réponse, le temps de l'affichage. Pas de cache : elle part."""
    if _IMAGE_ID.fullmatch(image_id) is None:
        raise NotFoundError("Image introuvable.")
    held = services.images.get(image_id)
    if held is None:
        raise NotFoundError(
            "Cette image n'est plus là : elle n'est gardée que le temps de l'envoi."
        )
    return Response(
        content=held.data,
        media_type=held.mime,
        headers={"Cache-Control": "no-store"},
    )


@router.delete("/images/{image_id}", status_code=204)
async def forget_image(image_id: str, services: ServicesDep) -> Response:
    """L'app a la copie affichée : la copie du moteur s'efface."""
    if _IMAGE_ID.fullmatch(image_id) is not None:
        services.images.release(image_id)
    return Response(status_code=204)


@router.get("/browser/live")
async def browser_live(services: ServicesDep) -> Response:
    """La dernière image de la page de Jarvis (#34), lue par l'app sur cette machine."""
    live = services.browser.session.live
    frame = live.frame if live is not None else None
    if frame is None:
        raise NotFoundError("Le navigateur de Jarvis n'a encore rien affiché.")
    return Response(
        content=frame.jpeg,
        media_type="image/jpeg",
        headers={"Cache-Control": "no-store", "X-Frame-Seq": str(frame.seq)},
    )


class ImportIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str = Field(min_length=3, max_length=80)
    domain: str = Field(min_length=3, max_length=253)


@router.post("/browser/cookies")
async def import_cookies(body: ImportIn, services: ServicesDep) -> GrantOut:
    """Ton autorisation explicite pour un domaine : ses cookies rejoignent le coffre."""
    grant = await services.browser.import_cookies(body.source, body.domain)
    return GrantOut(
        domain=grant.domain, source=grant.source, imported_at=grant.imported_at, count=grant.count
    )


class SiteOut(BaseModel):
    domain: str
    count: int
    sensitive: bool


@router.get("/browser/domains")
async def browser_domains(
    services: ServicesDep, source: Annotated[str, Query(min_length=3, max_length=80)]
) -> list[SiteOut]:
    """Les domaines d'un profil, pour en choisir plusieurs : noms et nombres, aucune valeur."""
    return [
        SiteOut(domain=d.domain, count=d.count, sensitive=d.sensitive)
        for d in await services.browser.domains(source)
    ]


class ImportManyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str = Field(min_length=3, max_length=80)
    domains: list[Annotated[str, Field(min_length=3, max_length=253)]] = Field(
        min_length=1, max_length=500
    )
    double_confirm: bool = False


class ImportManyOut(BaseModel):
    imported: list[GrantOut]
    failed: dict[str, str]
    level: int


@router.post("/browser/cookies/batch")
async def import_many_cookies(body: ImportManyIn, services: ServicesDep) -> ImportManyOut:
    """Plusieurs domaines en une validation : chacun est nommé dans ta confirmation.

    Un domaine sensible, beaucoup de domaines ou tous ceux du profil : niveau 3, double
    confirmation (vérifiée ici, pas seulement dans l'interface).
    """
    level = await services.browser.import_level(body.source, body.domains)
    if level == 3 and not body.double_confirm:
        raise DoubleConfirmationRequiredError(
            "Domaines sensibles ou import en masse : confirme une seconde fois."
        )
    batch = await services.browser.import_many(body.source, body.domains, level=level)
    return ImportManyOut(
        imported=[
            GrantOut(domain=g.domain, source=g.source, imported_at=g.imported_at, count=g.count)
            for g in batch.imported
        ],
        failed=batch.failed,
        level=batch.level,
    )


@router.delete("/browser/cookies")
async def revoke_all_cookies(services: ServicesDep) -> dict[str, list[str]]:
    """Révoque toutes tes sessions d'un coup (chaque domaine est noté au journal)."""
    return {"revoked": await services.browser.revoke_all()}


@router.delete("/browser/cookies/{domain}", status_code=204)
async def revoke_cookies(domain: str, services: ServicesDep) -> Response:
    await services.browser.revoke(domain)
    return Response(status_code=204)


class LoginIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(min_length=3, max_length=2000)


@router.post("/browser/login")
async def start_login(body: LoginIn, services: ServicesDep) -> dict[str, str]:
    """Ouvre une fenêtre visible du navigateur de Jarvis : tu t'y connectes toi-même."""
    return {"domain": await services.browser.login_start(body.url)}


@router.post("/browser/login/finish")
async def finish_login(services: ServicesDep) -> GrantOut | None:
    grant = await services.browser.login_finish()
    if grant is None:
        return None
    return GrantOut(
        domain=grant.domain, source=grant.source, imported_at=grant.imported_at, count=grant.count
    )
