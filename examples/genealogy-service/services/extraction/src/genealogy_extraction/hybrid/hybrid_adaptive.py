"""Adaptive selection of single-record and batch extraction."""

from pydantic import Field

from genealogy_extraction.core import Model
from genealogy_extraction.hybrid.hybrid_v3 import HybridV3Extractor
from genealogy_extraction.qwen import QwenContextExceeded, QwenInvalidOutput
from genealogy_extraction.qwen_extraction import (
    ENTITY_PROMPT,
    Entities,
    ExtractedRecord,
    ModelMention,
    project,
    prose_scope,
)


class ParagraphEntities(Entities):
    record_id: str = Field(max_length=16)


class EntityBatch(Model):
    records: list[ParagraphEntities] = Field(min_length=2, max_length=4)


class AdaptiveHybridExtractor(HybridV3Extractor):
    def __init__(
        self,
        client,
        *,
        observe=None,
        max_reviews=4,
        min_batch_chars=1000,
        min_batch_units=8,
        reuse=None,
    ):
        super().__init__(
            client,
            observe=observe,
            max_reviews=max_reviews,
            reuse=reuse,
        )

        if min_batch_chars < 1:
            raise ValueError("Invalid min_batch_chars")

        if min_batch_units < 2:
            raise ValueError("Invalid min_batch_units")

        self.min_batch_chars = min_batch_chars
        self.min_batch_units = min_batch_units
        self.selected_mode = None

    def _prepare_batches(self, request):

        super()._prepare_batches(request)

        eligible_units = len(self._batch_plan)

        narrative = []
        if (
            getattr(self.client.settings, "staged_prose", False)
            and request.document_type != "newspaper"
        ):
            narrative = [u for u in self._record_units(request) if prose_scope(request, u)]
        if narrative:
            self.selected_mode = "narrative"
            reason = "source-local-occurrences"
        elif request.document_type != "newspaper":
            self.selected_mode = "original"
            reason = "non-newspaper"

        elif len(request.text) < self.min_batch_chars:
            self.selected_mode = "hybrid-v2"
            reason = "short-document"

        elif eligible_units < self.min_batch_units:
            self.selected_mode = "hybrid-v2"
            reason = "insufficient-eligible-units"

        else:
            self.selected_mode = "hybrid-v3"
            reason = "batch-eligible"

        if self.selected_mode != "hybrid-v3":
            self._batch_plan.clear()
            self._batch_ready.clear()
            self.batch_stats["planned_batches"] = 0

        if narrative and self.resume_from is None and self.observe is None:
            self._plan_paragraphs(narrative)
            eligible_units = len(self._batch_plan)

        self.batch_notes.append(
            f"Adaptive mode: {self.selected_mode}; "
            f"reason={reason}; "
            f"chars={len(request.text)}; "
            f"eligible_units={eligible_units}"
        )

    def _plan_paragraphs(self, units):
        # Only entity extraction can share a request. Each paragraph keeps its
        # own namespace and independently verified fact pass.
        limit = min(
            3200, (self.client.settings.context_tokens - self.client.settings.max_tokens) // 2
        )
        batch = []
        size = 0

        def schedule():
            if len(batch) > 1:
                self.batch_stats["planned_batches"] += 1
                for item in batch:
                    self._batch_plan[tuple(item.ranges)] = tuple(batch)

        for unit in units:
            low, high = unit.ranges[0]
            if len(batch) == 4 or size + high - low > limit:
                schedule()
                batch, size = [], 0
            batch.append(unit)
            size += high - low
        schedule()

    def _entities(self, request, unit, payload):
        key = tuple(unit.ranges)
        batch = self._batch_plan.get(key)
        if batch:
            units = {f"r{i}": item for i, item in enumerate(batch)}
            records = []
            for rid, item in units.items():
                self._batch_plan.pop(tuple(item.ranges), None)
                records.append(
                    {"record_id": rid, "segments": [request.text[a:b] for a, b in item.ranges]}
                )
            self.batch_stats["batch_attempts"] += 1
            try:
                response = self.client.complete(
                    ENTITY_PROMPT
                    + "\nДля каждого независимого абзаца верните record_id и mentions "
                    "в массиве records. Не переносите имена между абзацами.",
                    {"records": records},
                    EntityBatch,
                )
                if (
                    len(response.records) != len(units)
                    or {r.record_id for r in response.records} != units.keys()
                ):
                    raise QwenInvalidOutput("Batch IDs differ from source paragraphs")
            except (QwenInvalidOutput, QwenContextExceeded):
                self.batch_stats["batch_failures"] += 1
                self.batch_stats["batch_rejected_units"] += len(batch)
            else:
                for record in response.records:
                    item = units[record.record_id]
                    proposals = ExtractedRecord(
                        mentions=[
                            ModelMention(id=str(i), **m.model_dump())
                            for i, m in enumerate(record.mentions)
                        ],
                        facts=[],
                    )
                    checked = project(request, item, proposals)
                    if checked.issues or not checked.mentions:
                        self.batch_stats["batch_rejected_units"] += 1
                        continue
                    self._batch_ready[tuple(item.ranges)] = Entities(mentions=record.mentions)
                if self._reuse_session is not None:
                    self._reuse_session.accept(
                        all(tuple(item.ranges) in self._batch_ready for item in batch)
                    )
        if key in self._batch_ready:
            self.batch_stats["batch_hits"] += 1
            return self._batch_ready.pop(key)
        return super()._entities(request, unit, payload)
