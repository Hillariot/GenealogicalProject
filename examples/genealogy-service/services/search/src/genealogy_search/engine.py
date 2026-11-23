"""Search orchestration and evidence assembly, without a retrieval algorithm."""

from genealogy_matching.models import Mention, Model
from genealogy_matching.names import NormalizedName, RussianNameNormalizer
from pydantic import Field

from .contracts import CandidateAnalyzer, CandidateProvider, HitAssembler, SourceReader
from .models import Analysis, SearchCandidate, SearchHit, SearchPage, SearchQuery, SearchResult


class NormalizedQuery(Model):
    query: SearchQuery
    names: dict[str, NormalizedName] = Field(default_factory=dict)
    alternatives: tuple[NormalizedName, ...] = ()
    place: NormalizedName | None = None


def normalize_query(query: SearchQuery) -> NormalizedQuery:
    """Reuse C-01 on bounded names/place, never truncate or normalize the OCR quote.

    Exact mode retains literal keys. Free text has its own future tokenizer; the
    C-01 name normalizer is bounded to 512 characters and is not a full-text engine.
    """
    query = SearchQuery.model_validate(query.model_dump())
    normalizer = RussianNameNormalizer()

    def key(value):
        return (
            NormalizedName(original=value, key=value)
            if query.mode == "exact"
            else normalizer.normalize(value)
        )

    return NormalizedQuery(
        query=query,
        names={
            k: key(getattr(query, k))
            for k in ("surname", "given_name", "patronymic")
            if getattr(query, k)
        },
        alternatives=tuple(key(v) for v in query.alternative_spellings),
        place=key(query.place) if query.place else None,
    )


def validate_candidate(
    candidate: SearchCandidate, page: SearchPage
) -> tuple[SearchCandidate, Mention | None]:
    """Resolve only evidence-backed spans, including candidates from third-party engines."""
    candidate = SearchCandidate.model_validate(candidate.model_dump())
    page = SearchPage.model_validate(page.model_dump())
    version = page.text_version
    if candidate.input_version_id != version.id:
        raise ValueError("Candidate belongs to another text version")
    mention = None
    if candidate.mention_id:
        if page.dataset is None:
            raise ValueError("Mention requires an extraction dataset")
        mention = next((m for m in page.dataset.mentions if m.id == candidate.mention_id), None)
        if mention is None:
            raise ValueError("Unknown mention ID")
        if not any(
            r.quote == candidate.quote
            and (r.source_id, r.document_id) == (version.source_id, version.document_id)
            and r.page_id in {None, version.page_id}
            for r in mention.source_refs
        ):
            raise ValueError("Candidate quote is not evidence for this mention")
        span = next(
            (
                s
                for s in page.dataset.spans
                if s.entity_id == mention.id and s.input_version_id == version.id
            ),
            None,
        )
        if span:
            if candidate.start is not None and (candidate.start, candidate.end) != (
                span.start,
                span.end,
            ):
                raise ValueError("Candidate differs from extraction span")
            candidate = SearchCandidate.model_validate(
                {**candidate.model_dump(), "start": span.start, "end": span.end}
            )
    if candidate.fragment_id:
        region = next((r for r in page.regions if r.fragment_id == candidate.fragment_id), None)
        if region is None or region.quote != candidate.quote:
            raise ValueError("Unknown or unrelated OCR fragment")
        if candidate.start is not None and (candidate.start, candidate.end) != (
            region.start,
            region.end,
        ):
            raise ValueError("Candidate differs from OCR fragment")
        candidate = SearchCandidate.model_validate(
            {**candidate.model_dump(), "start": region.start, "end": region.end}
        )
    if candidate.start is not None:
        if (
            candidate.end > len(version.text)
            or version.text[candidate.start : candidate.end] != candidate.quote
        ):
            raise ValueError("Candidate quote differs from cited text interval")
    elif candidate.quote not in version.text:
        raise ValueError("Candidate quote is absent from text")
    return candidate, mention


class EvidenceAssembler:
    def assemble(
        self, candidate: SearchCandidate, page: SearchPage, analysis: Analysis
    ) -> SearchHit:
        page = SearchPage.model_validate(page.model_dump())
        candidate, mention = validate_candidate(candidate, page)
        analysis = Analysis.model_validate(analysis.model_dump())
        version = page.text_version
        data = page.dataset
        region = next((r for r in page.regions if r.fragment_id == candidate.fragment_id), None)
        ambiguities = list(analysis.ambiguities)
        if mention is None:
            ambiguities.append("Text occurrence does not establish a person identity")
        if candidate.start is None:
            ambiguities.append("Exact character coordinates are unavailable")
        if not page.current:
            ambiguities.append("Source snapshot is noncurrent; recheck the current version")
        if page.review and (page.review.correction_ids or page.review.needs_recalculation):
            ambiguities.append("Structured corrections have not been consumed by this extraction")
        contradictions = list(analysis.contradictions)
        if data and mention:
            for fact in data.record(mention.id).facts:
                if fact.contradicts_ids:
                    contradictions.append(
                        f"Fact {fact.id} contradicts {', '.join(fact.contradicts_ids)}"
                    )
        return SearchHit(
            kind="extracted_mention" if mention else "ocr_text",
            mention_id=mention.id if mention else None,
            document_id=version.document_id,
            page_id=version.page_id,
            source_id=version.source_id,
            input_version_id=version.id,
            text_sha256=version.sha256,
            text_artifact_sha256=page.text_artifact_sha256,
            extraction_version_id=data.extraction_version_id if data else None,
            extraction_artifact_sha256=data.artifact_sha256 if data else None,
            original_name=(mention.name.original or mention.original_text) if mention else None,
            quote=candidate.quote,
            start=candidate.start,
            end=candidate.end,
            region=region,
            image_url=f"/api/v1/documents/{version.document_id}/pages/{version.page_id}/image",
            text_url=f"/api/v1/documents/{version.document_id}/results/{version.id}",
            source_url=page.source_url,
            archive_description=page.archive_description,
            analysis=Analysis(
                score=analysis.score,
                explanations=analysis.explanations,
                ambiguities=tuple(dict.fromkeys(ambiguities)),
                contradictions=tuple(dict.fromkeys(contradictions)),
            ),
            current=page.current,
            review=page.review,
            review_matches_url=f"/api/v1/mentions/{mention.id}/matches" if mention else None,
        )


class PipelineSearchEngine:
    """Read-only pipeline. Retrieval and scoring are explicit replaceable dependencies.

    CandidateProvider advertises the capabilities of the configured provider/analyzer
    pair. Unsupported criteria raise instead of silently weakening a query. Counts
    describe the analyzed candidate pool; truncated=True never promises a corpus total.
    """

    def __init__(
        self,
        sources: SourceReader,
        candidates: CandidateProvider,
        analyzer: CandidateAnalyzer,
        assembler: HitAssembler | None = None,
    ):
        self.sources, self.candidate_provider, self.analyzer = sources, candidates, analyzer
        self.assembler = assembler or EvidenceAssembler()

    def search(self, query: SearchQuery) -> SearchResult:
        query = SearchQuery.model_validate(query.model_dump())
        self.candidate_provider.capabilities.require(query)
        batch = self.candidate_provider.candidates(query, self.sources)
        from .models import CandidateBatch

        batch = CandidateBatch.model_validate(batch.model_dump())
        hits = []
        seen = set()
        for raw in batch.candidates:
            page = SearchPage.model_validate(self.sources.get(raw.input_version_id).model_dump())
            candidate, _ = validate_candidate(raw, page)
            version = page.text_version
            if (not query.include_stale and not page.current) or any(
                (
                    query.document_id is not None and query.document_id != version.document_id,
                    query.source_id is not None and query.source_id != version.source_id,
                    query.document_type is not None and query.document_type != page.document_type,
                )
            ):
                continue
            key = (
                candidate.input_version_id,
                candidate.mention_id,
                candidate.quote,
                candidate.start,
                candidate.end,
                candidate.fragment_id,
            )
            if key in seen:
                continue
            seen.add(key)
            analysis = self.analyzer.analyze(query, candidate, page)
            if analysis is not None:
                hit = self.assembler.assemble(candidate, page, analysis)
                # A custom assembler must preserve the same verified evidence.
                canonical = EvidenceAssembler().assemble(candidate, page, analysis)
                if hit.model_dump(exclude={"analysis"}) != canonical.model_dump(
                    exclude={"analysis"}
                ):
                    raise ValueError("Assembler changed verified source evidence")
                hits.append(SearchHit.model_validate(hit.model_dump()))

        def source_key(hit):
            return (
                hit.document_id,
                hit.page_id,
                hit.input_version_id,
                hit.start if hit.start is not None else -1,
                hit.mention_id or "",
                hit.quote,
                hit.region.fragment_id if hit.region else "",
            )

        hits.sort(
            key=(lambda h: (-h.analysis.score, *source_key(h)))
            if query.sort == "score_desc"
            else source_key
        )
        return SearchResult(
            items=tuple(hits[query.offset : query.offset + query.limit]),
            matched_in_pool=len(hits),
            truncated=batch.truncated,
            limit=query.limit,
            offset=query.offset,
        )
