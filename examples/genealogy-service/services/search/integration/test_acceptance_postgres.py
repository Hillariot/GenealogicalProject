"""C-03.8 synthetic concurrency checks against real PostgreSQL and immutable artifacts."""

import asyncio

import pytest
from genealogy_search import CombinedQuery, NameCriterion, TextCriterion, backend_combined_search
from test_database import empty_store as empty_store
from test_database import store as store
from test_matches import matching as matching
from test_matches import seed_page
from test_queue import run
from test_uploads import api as api


def test_parallel_readers_have_identical_complete_ranking(matching):
    m = matching
    if m.engine.dialect.name != "postgresql":
        pytest.skip("Real disposable PostgreSQL required")
    seeds = [seed_page(m, "Петров Иван Петрович") for _ in range(3)]
    query = CombinedQuery(name=NameCriterion(surname="Петров"))

    async def scenario():
        search = backend_combined_search(m.results)
        results = await asyncio.gather(*(search.search(query) for _ in range(4)))
        assert all(not result.truncated for result in results)
        rankings = [[hit.evidence.mention_id for hit in result.items] for result in results]
        assert all(ranking == rankings[0] for ranking in rankings)
        assert len(rankings[0]) == len(set(rankings[0])) == 3
        assert {h.evidence.document_id for h in results[0].items} == {
            s["document_id"] for s in seeds
        }

    run(scenario())


def test_correction_committed_during_search_keeps_coherent_snapshot(matching):
    m = matching
    if m.engine.dialect.name != "postgresql":
        pytest.skip("Real disposable PostgreSQL required")
    seeded = seed_page(m, "Петров Иван Петрович")
    url = f"/api/v1/documents/{seeded['document_id']}/results/{seeded['text_id']}"
    saved = m.client.get(url).json()

    async def scenario():
        search = backend_combined_search(m.results)
        original_loader = search.load_page
        entered, released = asyncio.Event(), asyncio.Event()

        async def paused_loader(session, row):
            entered.set()
            await released.wait()
            return await original_loader(session, row)

        search.load_page = paused_loader
        task = asyncio.create_task(
            search.search(CombinedQuery(name=NameCriterion(surname="Петров")))
        )
        try:
            await asyncio.wait_for(entered.wait(), timeout=5)
            response = await asyncio.to_thread(
                m.client.post,
                url + "/corrections",
                json={
                    "correction_id": "c038-concurrent-correction",
                    "based_on_sha256": saved["sha256"],
                    "text": "Исправленная опись без выделенного упоминания.",
                },
            )
            assert response.status_code == 201, response.text
        finally:
            released.set()
            if not entered.is_set():
                task.cancel()
        previous = await task
        assert len(previous.items) == 1
        evidence = previous.items[0].evidence
        assert evidence.input_version_id == seeded["text_id"]
        assert evidence.quote == seeded["text"][evidence.start : evidence.end]
        latest = backend_combined_search(m.results)
        assert not (await latest.search(CombinedQuery(name=NameCriterion(surname="Петров")))).items
        corrected = await latest.search(CombinedQuery(text=TextCriterion(text="Исправленная")))
        assert len(corrected.items) == 1
        assert corrected.items[0].evidence.input_version_id == response.json()["id"]
        assert corrected.items[0].evidence.kind == "ocr_text"

    run(scenario())
