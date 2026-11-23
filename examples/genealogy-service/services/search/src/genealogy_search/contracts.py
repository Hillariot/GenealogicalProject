"""Read contracts are intentionally separate from index maintenance and review writes."""

from typing import Protocol

from genealogy_matching.models import Model
from pydantic import model_validator

from .models import (
    Analysis,
    CandidateBatch,
    SearchCandidate,
    SearchField,
    SearchHit,
    SearchMode,
    SearchPage,
    SearchQuery,
    SearchResult,
)


class SearchCapabilities(Model):
    modes: tuple[SearchMode, ...]
    fields: tuple[SearchField, ...]

    @model_validator(mode="after")
    def unique(self):
        if len(set(self.modes)) != len(self.modes) or len(set(self.fields)) != len(self.fields):
            raise ValueError("Duplicate capability")
        return self

    def require(self, query: SearchQuery) -> None:
        if query.mode not in self.modes:
            raise NotImplementedError(f"Unsupported search mode: {query.mode}")
        unsupported = set(query.requested_fields()) - set(self.fields)
        if unsupported:
            raise NotImplementedError(f"Unsupported search criteria: {sorted(unsupported)}")


class SourceReader(Protocol):
    """Return an exact authorized snapshot, never the latest version implicitly."""

    def get(self, input_version_id: str) -> SearchPage: ...


class CandidateProvider(Protocol):
    """The provider/analyzer pair must honor every advertised query criterion."""

    capabilities: SearchCapabilities

    def candidates(self, query: SearchQuery, sources: SourceReader) -> CandidateBatch: ...


class CandidateAnalyzer(Protocol):
    """Filter and explain candidates; None means excluded, not a zero-score hit."""

    def analyze(
        self, query: SearchQuery, candidate: SearchCandidate, page: SearchPage
    ) -> Analysis | None: ...


class HitAssembler(Protocol):
    def assemble(
        self, candidate: SearchCandidate, page: SearchPage, analysis: Analysis
    ) -> SearchHit: ...


class SearchEngine(Protocol):
    def search(self, query: SearchQuery) -> SearchResult: ...


class SearchIndexer(Protocol):
    """Explicit future operations, never called by SearchEngine.search."""

    def upsert(self, pages: tuple[SearchPage, ...]) -> None: ...

    def remove(self, input_version_ids: tuple[str, ...]) -> None: ...
