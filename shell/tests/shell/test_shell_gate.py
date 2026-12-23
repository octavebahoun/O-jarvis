"""Les mêmes outils partout : une commande se lance aussi depuis l'app, avec les mêmes
garde-fous (une lecture part seule, une action attend la validation)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from ojarvis.agent.plans import PLAN_TOOL
from ojarvis.llm.providers.fake import FakeProvider
from ojarvis.llm.types import ToolCall
from ojarvis.testing.chat import read_sse, scripted


def test_outside_shell_mode_a_command_is_offered_and_run_like_in_the_terminal(
    client: TestClient, llm: dict[str, FakeProvider], project: Path
) -> None:
    command = {"commande": "ls", "dossier": str(project)}
    touch = {"commande": "touch essai-outils.txt", "dossier": str(project)}
    step = {"outil": "executer_commande", "arguments": touch, "pourquoi": "x"}
    llm["deepseek"]._script = scripted(
        [
            [ToolCall("c", "executer_commande", command)],
            [ToolCall("p", PLAN_TOOL, {"titre": "Créer", "etapes": [step]})],
        ]
    )
    response = client.post("/v1/chat", json={"text": "Liste mes fichiers avec ls."})
    events = read_sse(response.text)
    offered = {t.name for request, _ in llm["deepseek"].requests for t in request.tools or []}
    assert "executer_commande" in offered
    done = [d for e, d in events if e == "tool" and d["status"] == "done"]
    assert done[0]["name"] == "executer_commande"  # une lecture : lancée tout de suite
    plans = [d for e, d in events if e == "plan"]
    assert plans  # une action : proposée, elle attend ta validation
    assert not (project / "essai-outils.txt").exists()
