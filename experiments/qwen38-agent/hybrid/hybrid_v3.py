"""Hybrid extraction with lazy batching and single-record fallback."""

from collections import Counter

from genealogy_extraction.qwen import (
    QwenUnavailable,
    QwenInvalidOutput,
    QwenContextExceeded,
)
from genealogy_extraction.segmentation import record_units

from hybrid_extractor import HybridQwenExtractor
from hybrid_batch import (
    plan_batches,
    extract_batch,
    header_key,
    eligible,
)


def unit_key(unit):
    return (
        tuple(unit.ranges),
        header_key(unit),
        unit.part.kind if unit.part else None,
    )


class HybridV3Extractor(HybridQwenExtractor):

    def _prepare_batches(self, request):

        self._batch_plan = {}
        self._batch_ready = {}
        self.batch_notes = []

        self.batch_stats = {
            "planned_batches": 0,
            "batch_attempts": 0,
            "batch_hits": 0,
            "batch_rejected_units": 0,
            "batch_failures": 0,
        }

        # Do not change historical-table processing
        # or bypass the original observer.
        if (
            request.document_type != "newspaper"
            or request.structure is not None
            or request.fragments
            or self.observe is not None
        ):
            return

        settings = self.client.settings

        units = record_units(
            request,
            newspaper_chars=min(
                650,
                settings.context_tokens
                - settings.max_tokens,
            ),
            newspaper_people=min(
                5,
                max(1, settings.max_tokens // 380),
            ),
        )

        keys = Counter(unit_key(unit) for unit in units)

        if any(count != 1 for count in keys.values()):
            self.batch_notes.append(
                "Batching disabled: ambiguous unit keys"
            )
            return

        batches = plan_batches(
            request,
            units,
            max_records=4,
            max_chars=1000,
        )

        for batch in batches:

            if len(batch) < 2:
                continue

            if not all(
                eligible(request, unit)
                for _, unit in batch
            ):
                continue

            for _, unit in batch:
                self._batch_plan[unit_key(unit)] = batch

            self.batch_stats["planned_batches"] += 1

    def _attempt(
        self,
        request,
        unit,
        instruction,
        payload,
        *,
        repair=False,
    ):

        if not repair:

            key = unit_key(unit)

            batch = self._batch_plan.get(key)

            if batch is not None:

                # Each batch is attempted only once.
                for _, item in batch:
                    self._batch_plan.pop(
                        unit_key(item), None
                    )

                self.batch_stats["batch_attempts"] += 1

                try:
                    results = extract_batch(
                        self.client,
                        request,
                        batch,
                    )

                except QwenUnavailable:
                    self.batch_stats["batch_failures"] += 1

                    self.batch_stats[
                        "batch_rejected_units"
                    ] += len(batch)

                    self.batch_notes.append(
                        "Batch unavailable; "
                        "original error handling retained"
                    )

                    # Do not immediately repeat a request
                    # against an unavailable model.
                    raise

                except (
                    QwenInvalidOutput,
                    QwenContextExceeded,
                    ValueError,
                ) as exc:

                    self.batch_stats["batch_failures"] += 1

                    self.batch_stats[
                        "batch_rejected_units"
                    ] += len(batch)

                    self.batch_notes.append(
                        "Batch fallback: "
                        f"{type(exc).__name__}"
                    )

                else:
                    for index, item in batch:

                        projection = results[f"r{index}"]

                        if projection.issues:

                            self.batch_stats[
                                "batch_rejected_units"
                            ] += 1

                            self.batch_notes.append(
                                f"Record r{index}: "
                                "single-record fallback"
                            )

                            continue

                        self._batch_ready[
                            unit_key(item)
                        ] = projection

            projection = self._batch_ready.pop(
                key, None
            )

            if projection is not None:

                self.batch_stats["batch_hits"] += 1

                return projection

        # Keep the original extraction, repair and
        # reviewer logic for all fallback records.
        return super()._attempt(
            request,
            unit,
            instruction,
            payload,
            repair=repair,
        )

    def extract(self, request):

        self._prepare_batches(request)

        try:
            result = super().extract(request)

            result.limitations.extend(
                self.batch_notes
            )

            result.limitations.append(
                "Batch statistics: "
                + "; ".join(
                    f"{key}={value}"
                    for key, value
                    in self.batch_stats.items()
                )
            )

            return result

        finally:
            # Never retain document data between requests.
            self._batch_plan.clear()
            self._batch_ready.clear()
