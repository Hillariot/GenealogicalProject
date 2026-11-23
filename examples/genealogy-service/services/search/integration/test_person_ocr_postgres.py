"""Channel B uses OCR publication without any extraction or PersonMention."""

import pytest
from genealogy_search import SearchQuery, backend_person_search
from test_database import empty_store as empty_store
from test_database import store as store
from test_fulltext_postgres import publish
from test_queue import q as q
from test_queue import redis_endpoint as redis_endpoint
from test_queue import run
from test_results import r as r
from test_results import start
from test_uploads import api as api


def test_historical_person_name_on_ocr_without_extraction(r):
    if r.engine.dialect.name != "postgresql":
        pytest.skip("Real PostgreSQL only")
    _, ctx = start(r)
    original = "😀 Пѣтровъ Іоаннъ Ѳедоровичъ проживалъ въ селѣ."
    version = publish(r, ctx, ctx.page_ids[0], original)
    query = SearchQuery(surname="Петров", given_name="Иван", patronymic="Федорович")
    result = run(backend_person_search(r.results).search(query))
    assert len(result.items) == 1
    hit = result.items[0]
    assert (
        hit.mention_id is None and hit.extraction_version_id is None and hit.original_name is None
    )
    assert hit.kind == "ocr_text" and hit.input_version_id == version
    assert hit.quote == original[hit.start : hit.end]
    assert (
        "historical_normalization" in hit.analysis.explanations
        and "name_variant" in hit.analysis.explanations
    )
    assert "ocr_only_match" in hit.analysis.explanations
