"""Provider selection for isolated NLP runs."""

import os

from genealogy_extraction.core import Extractor
from genealogy_extraction.persons import person_extractor

PROVIDER_ENV = "ISTOKI_NLP_PROVIDER"


def create_extractor(provider: str | None = None) -> Extractor:
    selected = provider if provider is not None else os.getenv(PROVIDER_ENV, "natasha")
    if selected == "natasha":
        return person_extractor()
    if selected == "gliner25":
        from genealogy_extraction.gliner25 import GLiNERExtractor, GLiNERSettings

        settings = GLiNERSettings.model_validate(
            {
                name: os.environ[key]
                for name in GLiNERSettings.model_fields
                if (key := f"ISTOKI_GLINER_{name.upper()}") in os.environ
            }
        )
        return GLiNERExtractor(settings)
    raise ValueError(f"{PROVIDER_ENV} must be natasha or gliner25")
