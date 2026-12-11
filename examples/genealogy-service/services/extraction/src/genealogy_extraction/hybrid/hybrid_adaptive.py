"""Adaptive selection of single-record and batch extraction."""

from genealogy_extraction.hybrid.hybrid_v3 import HybridV3Extractor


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

        if request.document_type != "newspaper":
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

        self.batch_notes.append(
            f"Adaptive mode: {self.selected_mode}; "
            f"reason={reason}; "
            f"chars={len(request.text)}; "
            f"eligible_units={eligible_units}"
        )
