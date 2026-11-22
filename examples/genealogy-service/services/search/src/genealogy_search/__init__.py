"""Public C-03.1 API. Optional OCR/extraction dependencies are imported on demand."""

from .adapters import (
    AuthorizedSource,
    SnapshotSource,
    from_dataset,
    from_extraction_artifact,
    from_structured_result,
    from_text_artifact,
    with_confirmed_links,
)
from .combined import (
    CombinedConfig,
    CombinedHit,
    CombinedQuery,
    CombinedResult,
    DateCriterion,
    KinshipCriterion,
    NameCriterion,
    PlaceAlias,
    PlaceCriterion,
    ReadRelationship,
    Relevance,
    RelevanceFactor,
    SearchBudgetExceeded,
    SourceCriterion,
    TextCriterion,
    combined_search,
)
from .combined_postgres import PostgresCombinedSearch, backend_combined_search
from .contracts import (
    CandidateAnalyzer,
    CandidateProvider,
    HitAssembler,
    SearchCapabilities,
    SearchEngine,
    SearchIndexer,
    SourceReader,
)
from .engine import EvidenceAssembler, NormalizedQuery, PipelineSearchEngine, normalize_query
from .fulltext import (
    FullTextHit,
    FullTextResult,
    Highlight,
    IndexEvidenceError,
    StaleSearchCursor,
    StoredText,
)
from .models import (
    Analysis,
    CandidateBatch,
    DateFilter,
    RelativeFilter,
    ReviewSnapshot,
    SearchCandidate,
    SearchHit,
    SearchPage,
    SearchQuery,
    SearchResult,
    VerifiedRegion,
)
from .postgres import PostgresFullTextSearch, backend_fulltext_search

__all__ = [
    "FullTextHit",
    "FullTextResult",
    "Highlight",
    "IndexEvidenceError",
    "StaleSearchCursor",
    "StoredText",
    "PostgresFullTextSearch",
    "backend_fulltext_search",
    "Analysis",
    "AuthorizedSource",
    "CandidateAnalyzer",
    "CandidateBatch",
    "CandidateProvider",
    "DateFilter",
    "EvidenceAssembler",
    "HitAssembler",
    "NormalizedQuery",
    "PipelineSearchEngine",
    "RelativeFilter",
    "ReviewSnapshot",
    "SearchCandidate",
    "SearchCapabilities",
    "SearchEngine",
    "SearchHit",
    "SearchIndexer",
    "SearchPage",
    "SearchQuery",
    "SearchResult",
    "SnapshotSource",
    "SourceReader",
    "VerifiedRegion",
    "from_dataset",
    "from_extraction_artifact",
    "from_structured_result",
    "from_text_artifact",
    "normalize_query",
    "with_confirmed_links",
]

from .person_names import (
    NameAlias,
    NameSearchConfig,
    NameSearchResult,
    page_name_hits,
    prepare_names,
)
from .person_postgres import PostgresPersonSearch, backend_person_search

__all__ += [
    "NameAlias",
    "NameSearchConfig",
    "NameSearchResult",
    "page_name_hits",
    "prepare_names",
    "PostgresPersonSearch",
    "backend_person_search",
]


__all__ += [
    "CombinedConfig",
    "CombinedHit",
    "CombinedQuery",
    "CombinedResult",
    "DateCriterion",
    "KinshipCriterion",
    "NameCriterion",
    "PlaceAlias",
    "PlaceCriterion",
    "ReadRelationship",
    "Relevance",
    "RelevanceFactor",
    "SearchBudgetExceeded",
    "SourceCriterion",
    "TextCriterion",
    "combined_search",
    "PostgresCombinedSearch",
    "backend_combined_search",
]
