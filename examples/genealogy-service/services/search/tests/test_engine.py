import subprocess
import sys
from pathlib import Path

import pytest
from genealogy_search import (
    Analysis,
    AuthorizedSource,
    CandidateBatch,
    EvidenceAssembler,
    PipelineSearchEngine,
    SearchCandidate,
    SearchCapabilities,
    SearchPage,
    SearchQuery,
    SnapshotSource,
)


class FixtureCandidates:
    capabilities = SearchCapabilities(
        modes=("normal",), fields=("text", "document_id", "source_id", "document_type")
    )

    def __init__(self, candidates, *, truncated=False):
        self.batch = CandidateBatch(candidates=tuple(candidates), truncated=truncated)
        self.reads = 0

    def candidates(self, query, sources):
        self.reads += 1
        return self.batch


class FixtureAnalyzer:
    def __init__(self, exclude=()):
        self.exclude = exclude
        self.reads = 0

    def analyze(self, query, candidate, page):
        self.reads += 1
        if candidate.quote in self.exclude:
            return None
        return Analysis(score=50, explanations=("Explicit fixture rank",))


def candidate(page, quote=None):
    return SearchCandidate(
        input_version_id=page.text_version.id, quote=quote or page.text_version.text
    )


def test_pipeline_is_read_only_deduplicates_and_pages_stably(page):
    before = page.model_dump_json()
    one = candidate(page, page.text_version.text[:7])
    two = candidate(page, page.text_version.text[-4:])
    provider = FixtureCandidates([one, two, one], truncated=True)
    analyzer = FixtureAnalyzer()
    source = SnapshotSource([page])
    engine = PipelineSearchEngine(source, provider, analyzer)
    result = engine.search(SearchQuery(text="fixture", offset=1, limit=1))
    assert result.truncated and result.matched_in_pool == 2 and len(result.items) == 1
    assert analyzer.reads == 2 and page.model_dump_json() == before
    again = engine.search(SearchQuery(text="fixture", offset=1, limit=1))
    assert again == result
    assert not hasattr(source, "upsert") and not hasattr(engine, "index")
    assert engine.search(SearchQuery(text="fixture", offset=100)).items == ()


@pytest.mark.parametrize(
    "query",
    [
        SearchQuery(text="fixture", mode="exact"),
        SearchQuery(place="Казань"),
        SearchQuery(relatives=({"relationship": "parent", "mention_id": "m"},)),
    ],
)
def test_unsupported_features_fail_before_retrieval(page, query):
    provider = FixtureCandidates([candidate(page)])
    engine = PipelineSearchEngine(SnapshotSource([page]), provider, FixtureAnalyzer())
    with pytest.raises(NotImplementedError):
        engine.search(query)
    assert provider.reads == 0


def test_analyzer_exclusion_and_document_filters_are_applied(page):
    provider = FixtureCandidates([candidate(page)])
    source = SnapshotSource([page])
    engine = PipelineSearchEngine(
        source, provider, FixtureAnalyzer(exclude=(page.text_version.text,))
    )
    assert engine.search(SearchQuery(text="fixture")).matched_in_pool == 0
    engine = PipelineSearchEngine(source, provider, FixtureAnalyzer())
    for criterion in (
        {"document_id": "other"},
        {"source_id": "other"},
        {"document_type": "newspaper"},
    ):
        assert engine.search(SearchQuery(**criterion)).items == ()


def test_stale_evidence_is_opt_in_and_retains_original_version(page):
    old = SearchPage.model_validate(page.model_dump() | {"current": False})
    provider = FixtureCandidates([candidate(old)])
    engine = PipelineSearchEngine(SnapshotSource([old]), provider, FixtureAnalyzer())
    assert engine.search(SearchQuery(text="fixture")).items == ()
    result = engine.search(SearchQuery(text="fixture", include_stale=True))
    assert result.items[0].input_version_id == page.text_version.id
    assert not result.items[0].current and result.items[0].analysis.ambiguities


def test_revoked_source_access_returns_no_result_or_counts(page):
    engine = PipelineSearchEngine(
        AuthorizedSource(SnapshotSource([page]), lambda d, s: False),
        FixtureCandidates([candidate(page)]),
        FixtureAnalyzer(),
    )
    with pytest.raises(PermissionError):
        engine.search(SearchQuery(text="fixture"))


def test_custom_assembler_cannot_repoint_source_evidence(page):
    class WrongAssembler(EvidenceAssembler):
        def assemble(self, candidate, page, analysis):
            hit = super().assemble(candidate, page, analysis)
            return hit.model_copy(update={"source_id": "invented"})

    engine = PipelineSearchEngine(
        SnapshotSource([page]),
        FixtureCandidates([candidate(page)]),
        FixtureAnalyzer(),
        WrongAssembler(),
    )
    with pytest.raises(ValueError, match="evidence"):
        engine.search(SearchQuery(text="fixture"))


def test_score_and_source_sort_orders_are_deterministic(page):
    quotes = [page.text_version.text[:7], page.text_version.text[-4:]]

    class Ranking(FixtureAnalyzer):
        def analyze(self, query, candidate, page):
            return Analysis(
                score=90 if candidate.quote == quotes[1] else 10, explanations=("Fixture",)
            )

    provider = FixtureCandidates([candidate(page, q) for q in quotes])
    engine = PipelineSearchEngine(SnapshotSource([page]), provider, Ranking())
    assert engine.search(SearchQuery(text="fixture")).items[0].quote == quotes[1]
    result = engine.search(SearchQuery(text="fixture", sort="source_asc"))
    assert [h.quote for h in result.items] == sorted(quotes)


def test_installed_public_models_import_without_database_api_or_optional_sources():
    # Isolated Python ignores PYTHONPATH and the checkout. Exercise the installed wheel.
    code = """
import builtins, json, sys
original = builtins.__import__
def guarded(name, *args, **kwargs):
    if name.split('.')[0] in {'sqlalchemy','psycopg','asyncpg','fastapi','genealogy_api','genealogy_ocr','genealogy_extraction'}:
        raise AssertionError('Unexpected dependency: ' + name)
    return original(name, *args, **kwargs)
builtins.__import__ = guarded
import genealogy_search
from genealogy_search import SearchQuery, SearchHit
assert SearchQuery(text='archive').surname is None
json.dumps(SearchHit.model_json_schema())
assert 'sqlalchemy' not in sys.modules
print(genealogy_search.__file__)
"""
    completed = subprocess.run(
        [sys.executable, "-I", "-c", code],
        cwd=Path(sys.executable).parent,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    assert "site-packages" in completed.stdout
