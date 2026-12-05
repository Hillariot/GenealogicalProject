"""Experimental extension of the existing QwenExtractor."""

import re

from genealogy_extraction.qwen_extraction import QwenExtractor


NEWSPAPER_EXTENSION = """

Особенности исторических газет:

- Извлекайте подписи авторов публикаций.
- Отдельная фамилия может быть упоминанием человека.
- Инициалы с фамилией являются упоминанием человека.
- Учитывайте фамилии, написанные прописными буквами.
- Не включайте должности и названия учреждений в имя.
- Не восстанавливайте отсутствующие части ФИО.
- Для id используйте короткие идентификаторы m1, m2, m3.
- Для quote используйте точную цитату из segments.
- Не придумывайте факты и людей.
"""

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

    def _attempt(
        self,
        request,
        unit,
        instruction,
        payload,
        *,
        repair=False,
    ):
        if request.document_type == "newspaper":
            instruction += NEWSPAPER_EXTENSION

        return super()._attempt(
            request,
            unit,
            instruction,
            payload,
            repair=repair,
        )


    def __init__(
        self,
        client,
        *,
        observe=None,
        max_reviews=4,
    ):
        super().__init__(client, observe=observe)

        if not isinstance(max_reviews, int) or max_reviews < 0:
            raise ValueError("Invalid max_reviews")

        self.max_reviews = max_reviews
        self.review_calls = 0
        self.review_skipped = 0
        self.review_notes = []

    def _extract_unit(self, request, unit):
        from genealogy_extraction.qwen import (
            QwenUnavailable,
            QwenInvalidOutput,
            QwenContextExceeded,
        )
        from hybrid_reviewer import (
            review_reasons,
            review_unit,
            merge_mentions,
        )

        primary, repaired, clean = super()._extract_unit(
            request, unit
        )

        if request.document_type != "newspaper":
            return primary, repaired, clean

        payload = {
            "segments": [
                request.text[a:b]
                for a, b in unit.ranges
            ]
        }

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
            self.review_notes.append(
                f"Reviewer at {position}: "
                f"failed ({type(exc).__name__})"
            )

            return primary, repaired, clean

        if secondary.issues:
            self.review_notes.append(
                f"Reviewer at {position}: "
                "response rejected by evidence validation"
            )

            return primary, repaired, clean

        before = len(primary.issues)

        added = merge_mentions(primary, secondary)

        self.review_notes.append(
            f"Reviewer at {position}: "
            f"reasons={','.join(reasons)}; "
            f"added={added}"
        )

        self.review_notes.extend(
            primary.issues[before:]
        )

        return primary, repaired, clean

    def extract(self, request):
        self.review_calls = 0
        self.review_skipped = 0
        self.review_notes = []

        result = super().extract(request)

        result.limitations.extend(self.review_notes)

        if request.document_type == "newspaper":
            result.limitations.append(
                f"Reviewer calls: {self.review_calls}; "
                f"skipped by budget: {self.review_skipped}"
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
