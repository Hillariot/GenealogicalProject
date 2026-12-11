"""Experimental extension of the existing QwenExtractor."""

import re
from contextlib import contextmanager
from threading import RLock

from genealogy_extraction.hybrid.hybrid_prompts import DOCUMENT_EXTENSIONS
from genealogy_extraction.hybrid.hybrid_prompts import NEWSPAPER_EXTENSION as NEWSPAPER_EXTENSION
from genealogy_extraction.qwen_extraction import QwenExtractor

# Detection only: never rewrite source names automatically.
INSTITUTION_PREFIX = re.compile(
    r"^(?:райзо|районо|райисполком|сельсовет)"
    r"\s+\S",
    re.IGNORECASE,
)


def suspicious_name(name: str) -> bool:
    return bool(INSTITUTION_PREFIX.match(name.strip()))


class HybridQwenExtractor(QwenExtractor):
    """Reuse the original extraction and evidence contracts."""

    def _record_units(self, request):
        ordinary = super()._record_units(request)
        if (
            request.document_type == "newspaper"
            and request.structure is not None
            and request.text.strip()
        ):
            from genealogy_extraction.hybrid.hybrid_structure import newspaper_structure

            return newspaper_structure(request, ordinary)
        return ordinary

    def _attempt(
        self,
        request,
        unit,
        instruction,
        payload,
        *,
        repair=False,
    ):
        if extension := DOCUMENT_EXTENSIONS.get(request.document_type):
            instruction += "\n" + extension
        if hint := getattr(unit, "structure_hint", None):
            payload = {**payload, "structure": hint}

        grounded = super()._attempt(
            request,
            unit,
            instruction,
            payload,
            repair=repair,
        )
        if self._reuse_session is not None:
            self._reuse_session.accept(not grounded.issues)
        return grounded

    def __init__(
        self,
        client,
        *,
        observe=None,
        max_reviews=4,
        reuse=None,
    ):
        from genealogy_extraction.hybrid.hybrid_reuse import HybridReuseSettings

        super().__init__(client, observe=observe)

        if not isinstance(max_reviews, int) or max_reviews < 0:
            raise ValueError("Invalid max_reviews")

        self.max_reviews = max_reviews
        self.review_calls = 0
        self.review_skipped = 0
        self.review_notes = []
        self.reuse = reuse if reuse is not None else HybridReuseSettings.from_env()
        self._reuse_lock = RLock()
        self._reuse_session = None

    def _extract_unit(self, request, unit):
        result = self._extract_verified_unit(request, unit)
        if self._reuse_session is not None:
            self._reuse_session.remember(result[0])
        return result

    def _extract_verified_unit(self, request, unit):
        from genealogy_extraction.hybrid.hybrid_reviewer import (
            merge_mentions,
            review_reasons,
            review_unit,
        )
        from genealogy_extraction.qwen import (
            QwenContextExceeded,
            QwenInvalidOutput,
            QwenUnavailable,
        )

        primary, repaired, clean = super()._extract_unit(request, unit)

        if request.document_type != "newspaper":
            return primary, repaired, clean

        payload = {"segments": [request.text[a:b] for a, b in unit.ranges]}

        reasons = review_reasons(payload, primary)

        if not reasons:
            return primary, repaired, clean

        if self.review_calls >= self.max_reviews:
            self.review_skipped += 1
            return primary, repaired, clean

        self.review_calls += 1
        position = unit.ranges[0][0]

        try:
            secondary = review_unit(
                self.client,
                request,
                unit,
                payload,
            )

        except (
            QwenUnavailable,
            QwenInvalidOutput,
            QwenContextExceeded,
            ValueError,
        ) as exc:
            self.review_notes.append(f"Reviewer at {position}: failed ({type(exc).__name__})")

            return primary, repaired, clean

        if secondary.issues:
            self.review_notes.append(
                f"Reviewer at {position}: response rejected by evidence validation"
            )

            return primary, repaired, clean

        before = len(primary.issues)

        added = merge_mentions(primary, secondary)

        self.review_notes.append(
            f"Reviewer at {position}: reasons={','.join(reasons)}; added={added}"
        )

        self.review_notes.extend(primary.issues[before:])

        return primary, repaired, clean

    @contextmanager
    def _reuse_context(self, requests, user_id):
        from genealogy_extraction.hybrid.hybrid_reuse import HybridReuseSession

        if self._reuse_session is not None:
            raise RuntimeError("Nested document sessions are not supported")
        if not (self.reuse.cache_enabled or self.reuse.memory_enabled):
            yield
            return
        original = self.client
        session = HybridReuseSession(
            original,
            requests,
            user_id,
            self.reuse,
            {
                "extractor": type(self).__name__,
                "max_reviews": self.max_reviews,
                "min_batch_chars": getattr(self, "min_batch_chars", None),
                "min_batch_units": getattr(self, "min_batch_units", None),
                "observer": self.observe is not None,
            },
        )
        self.client = self._reuse_session = session
        try:
            yield
        finally:
            self.client = original
            self._reuse_session = None
            session.clear()

    def extract_document(self, requests, *, user_id=None):
        """Process a complete document snapshot in page order with one isolated memory."""
        requests = [r.model_copy(deep=True) for r in requests]
        if not requests:
            return []
        if len(requests) > 1 and (
            any(r.page_number is None for r in requests)
            or len({r.page_number for r in requests}) != len(requests)
        ):
            raise ValueError("Document pages require unique page numbers")
        first = requests[0]
        if any(
            (r.document_id, r.source_id) != (first.document_id, first.source_id) for r in requests
        ):
            raise ValueError("A session may contain only one document and source")
        if len({r.page_id for r in requests}) != len(requests):
            raise ValueError("Duplicate document pages")
        requests.sort(key=lambda r: r.page_number or 0)
        with self._reuse_lock, self._reuse_context(requests, user_id):
            return [self.extract(request, user_id=user_id) for request in requests]

    def extract(self, request, *, user_id=None):
        with self._reuse_lock:
            request = request.model_copy(deep=True)
            if self._reuse_session is not None:
                self._reuse_session.begin(request, user_id)
                return self._extract_request(request)
            with self._reuse_context([request], user_id):
                if self._reuse_session is not None:
                    self._reuse_session.begin(request, user_id)
                return self._extract_request(request)

    def _extract_request(self, request):
        self.review_calls = 0
        self.review_skipped = 0
        self.review_notes = []

        result = super().extract(request)

        result.limitations.extend(self.review_notes)
        if self._reuse_session is not None:
            result.limitations.append(
                "Hybrid reuse statistics: "
                + "; ".join(f"{key}={value}" for key, value in self._reuse_session.stats.items())
            )

        if request.document_type == "newspaper":
            result.limitations.append(
                f"Reviewer calls: {self.review_calls}; skipped by budget: {self.review_skipped}"
            )

        if request.document_type != "newspaper":
            return result

        for mention in result.mentions:
            if suspicious_name(mention.original_text):
                result.limitations.append(
                    "Manual name review required: "
                    f"possible institution prefix; "
                    f"mention_id={mention.id}"
                )

        return result
