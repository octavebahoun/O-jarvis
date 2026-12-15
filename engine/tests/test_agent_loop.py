"""L'agent face aux ratés : plan mal formé, outil qui plante, compte rendu d'un plan pas abouti."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from sqlalchemy.orm import Session

from ojarvis.agent.loop import Agent
from ojarvis.agent.plans import PlanIn, PlanStore, StepIn
from ojarvis.agent.turn import AgentTurn
from ojarvis.audit.journal import AuditJournal
from ojarvis.core.clock import utc_now
from ojarvis.core.errors import ConflictError, NotFoundError
from ojarvis.db.engine import Database
from ojarvis.db.migrate import upgrade_to_head
from ojarvis.db.models import Conversation
from ojarvis.events.bus import EventBus
from ojarvis.llm.types import ToolCall
from ojarvis.permissions.gate import PermissionGate
from ojarvis.tools.base import ToolContext, ToolRegistry
from tests.fake_tools import Echo, install


@pytest.fixture
def parts(tmp_path: Path) -> tuple[Agent, PlanStore, Echo]:
    path = tmp_path / "agent.db"
    upgrade_to_head(path)
    db = Database(path)
    registry = ToolRegistry()
    echo, _act, _destroy = install(registry)

    def context() -> ToolContext:
        return ToolContext(http=cast(httpx.AsyncClient, None), secret=lambda _: None, home=tmp_path)

    gate = PermissionGate(registry, AuditJournal(db), context)
    plans = PlanStore(db, gate)
    now = utc_now()

    def conversations(session: Session) -> None:
        for conversation_id in ("conv", "autre"):
            session.add(
                Conversation(
                    id=conversation_id, title="t", channel="app", created_at=now, updated_at=now
                )
            )

    db.call(conversations)
    return Agent(gate=gate, plans=plans, bus=EventBus()), plans, echo


async def handle(agent: Agent, name: str, arguments: dict[str, Any]) -> Any:
    return await agent.handle(
        ToolCall("c1", name, arguments), AgentTurn(), conversation_id="conv", request="r"
    )


async def test_a_malformed_plan_goes_back_to_the_model(parts: Any) -> None:
    agent, plans, _ = parts
    outcome = await handle(agent, "proposer_un_plan", {"titre": "Ranger", "etapes": [{}]})
    assert outcome.is_error
    assert outcome.content.startswith("Échec : Plan invalide (etapes.0.outil")
    assert outcome.event["status"] == "failed"
    assert await plans.list() == []  # rien n'attend ta décision


async def test_a_failing_read_says_why_and_a_crash_stays_vague(
    parts: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent, _, echo = parts
    known = await handle(agent, "echo", {"texte": "panne"})
    assert known.is_error
    assert known.content == "Échec : Service de test en panne."

    async def crash(_args: Any, _ctx: Any) -> Any:
        raise RuntimeError("détail interne à ne pas montrer")

    monkeypatch.setattr(echo, "run", crash)
    crashed = await handle(agent, "echo", {"texte": "salut"})
    assert crashed.is_error
    assert crashed.content == "Échec : Erreur inattendue (RuntimeError)."
    assert crashed.event["description"] == "Répéter « salut »"


async def _plan(plans: PlanStore, conversation_id: str = "conv") -> str:
    record = await plans.create(
        PlanIn(
            titre="Deux actions",
            etapes=[
                StepIn(outil="agir", arguments={"cible": "a"}, pourquoi="x"),
                StepIn(outil="agir", arguments={"cible": "b"}, pourquoi="y"),
            ],
        ),
        conversation_id=conversation_id,
        request="r",
        tainted=False,
    )
    return record.id


async def test_the_report_of_a_plan_refused_unfinished_or_failed(parts: Any) -> None:
    agent, plans, _ = parts
    plan_id = await _plan(plans)
    with pytest.raises(ConflictError):
        await agent.plan_report(plan_id, "conv")  # il attend encore ta décision
    with pytest.raises(NotFoundError):
        await agent.plan_report(plan_id, "autre")

    await plans.decide(plan_id, "refused")
    refused = await agent.plan_report(plan_id, "conv")
    assert "a refusé le plan « Deux actions » : rien n'a été lancé" in refused.text

    failed_id = await _plan(plans)
    await plans.set_step(failed_id, 1, status="failed", error="cible absente")
    await plans.set_step(failed_id, 2, status="skipped")
    await plans.set_result(failed_id, "failed", "échec")
    report = await agent.plan_report(failed_id, "conv")
    assert "Étape 1, échec (" in report.text
    assert "cible absente" in report.text
    assert "Étape 2, non lancée (" in report.text
    assert not report.tainted  # aucune sortie lue : rien à marquer comme donnée
