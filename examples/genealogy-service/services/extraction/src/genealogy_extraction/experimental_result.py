"""Response types for the isolated NLP experiment."""

from typing import Literal

from pydantic import Field, model_validator

from genealogy_extraction.core import ExtractionResult, Model, SourceRef, Uncertain

EXTRACTOR = "gliner2.5-multi-v1-experimental"


class TextEvidence(Model):
    id: str
    kind: Literal["place", "archive_reference"]
    value: Uncertain
    start: int
    end: int
    source_refs: list[SourceRef]
    confidence: float = Field(ge=0, le=1)
    status: Literal["proposed"] = "proposed"


class GLiNERExtractionResult(ExtractionResult):
    extractor: Literal["gliner2.5-multi-v1-experimental"] = EXTRACTOR
    evidence: list[TextEvidence] = Field(default_factory=list)

    @model_validator(mode="after")
    def evidence_provenance(self):
        request = self.request
        ids = {span.entity_id for span in self.spans}
        for item in self.evidence:
            if item.id in ids:
                raise ValueError("Duplicate evidence ID")
            ids.add(item.id)
            if not (0 <= item.start < item.end <= len(request.text)):
                raise ValueError("Evidence span out of range")
            expected = SourceRef(
                source_id=request.source_id,
                document_id=request.document_id,
                page_id=request.page_id,
                quote=request.text[item.start : item.end],
            )
            if not item.source_refs or any(ref != expected for ref in item.source_refs):
                raise ValueError("Evidence source quote or identity differs")
        return self
