"""Un moteur arrêté net pendant un tour : au redémarrage, la réponse restée « en cours »
devient « interrompue », avec ce qui avait été écrit. Sinon l'app afficherait « Jarvis
réfléchit… » pour toujours."""

from __future__ import annotations

from pathlib import Path

from ojarvis.conversations.store import ConversationStore
from ojarvis.db.engine import Database
from ojarvis.db.migrate import upgrade_to_head
from ojarvis.memory.embeddings import HashEmbedder


async def test_a_reply_cut_by_a_hard_stop_is_interrupted_at_the_next_start(
    tmp_path: Path,
) -> None:
    upgrade_to_head(tmp_path / "r.db")
    db = Database(tmp_path / "r.db")
    store = ConversationStore(db, HashEmbedder())
    await store.start()
    conversation = await store.create()
    await store.add_message(conversation.id, "user", "Bonjour")
    done = await store.add_message(conversation.id, "assistant", "Salut !")
    cut = await store.add_message(conversation.id, "assistant", "Je commence à", status="streaming")

    # Le moteur redémarre : un nouveau magasin sur la même base, démarré comme au lancement.
    await ConversationStore(db, HashEmbedder()).start()

    messages = {m.id: m for m in await store.messages(conversation.id, limit=10)}
    assert messages[cut.id].status == "interrupted"
    assert messages[cut.id].content == "Je commence à"
    assert messages[done.id].status == "ok"
    assert await store.settle_unfinished() == 0  # plus rien en cours
