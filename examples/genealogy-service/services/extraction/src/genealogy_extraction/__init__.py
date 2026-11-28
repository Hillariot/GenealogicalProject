"""Rule-based baseline, not entity resolution or genealogy inference."""

from genealogy_extraction.core import BaselineExtractor, ExtractionRequest, ExtractionResult

__all__ = [
    "ExtractionRequest",
    "ExtractionResult",
    "BaselineExtractor",
    "NatashaExtractor",
    "person_extractor",
]


def __getattr__(name):
    if name in {"NatashaExtractor", "person_extractor"}:
        from genealogy_extraction import persons

        return getattr(persons, name)
    raise AttributeError(name)
