"""Rule-based baseline, not entity resolution or genealogy inference."""

from genealogy_extraction.core import BaselineExtractor, ExtractionRequest, ExtractionResult
from genealogy_extraction.persons import NatashaExtractor, person_extractor

__all__ = [
    "ExtractionRequest",
    "ExtractionResult",
    "BaselineExtractor",
    "NatashaExtractor",
    "person_extractor",
]
