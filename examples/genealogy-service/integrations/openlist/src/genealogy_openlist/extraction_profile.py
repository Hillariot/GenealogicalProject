"""Literal source profile, based on the observed Formular and explicit field aliases."""

from genealogy_search.models import Model
from pydantic import Field

FIELDS = {
    "фамилия": "surname",
    "имя": "given_name",
    "отчество": "patronymic",
    "фио": "full_name",
    "другие имена": "alternative_name",
    "варианты имени": "alternative_name",
    "варианты фио": "alternative_name",
    "варианты написания": "alternative_name",
    "пол": "sex",
    "дата рождения": "birth_date",
    "место рождения": "birth_place",
    "дата смерти": "death_date",
    "место смерти": "death_place",
    "место проживания": "residence",
    "профессия / место работы": "occupation",
    "профессия": "occupation",
    "социальное положение": "social_status",
    "социальное происхождение": "social_origin",
    "национальность": "nationality",
    "образование": "education",
    "партийность": "party_membership",
    "гражданство": "citizenship",
    "источники данных": "source_reference",
    "примечание": "notes",
    "биография": "biography",
    "дополнительные данные": "historical_details",
    "архивное дело": "archive_reference",
    "дата ареста": "arrest_date",
    "осуждение": "conviction_date",
    "приговор": "sentence",
    "обвинение": "charge",
    "статья": "legal_article",
    "осудивший орган": "convicting_authority",
    "дата реабилитации": "rehabilitation_date",
    "реабилитирующий орган": "rehabilitating_authority",
    "дата расстрела": "execution_date",
}
NUMBERED = frozenset(
    {
        "дата ареста",
        "осуждение",
        "приговор",
        "обвинение",
        "статья",
        "осудивший орган",
        "дата реабилитации",
        "реабилитирующий орган",
    }
)


class ExtractionProfile(Model):
    templates: tuple[str, ...] = Field(default=("формуляр",), min_length=1, max_length=16)
    field_aliases: dict[str, str] = Field(default_factory=lambda: dict(FIELDS), max_length=128)


class ExtractionLimits(Model):
    max_input_characters: int = Field(default=200000, ge=1, le=2000000, strict=True)
    max_nodes: int = Field(default=10000, ge=1, le=100000, strict=True)
    max_parameters: int = Field(default=256, ge=1, le=500, strict=True)
    max_sections: int = Field(default=128, ge=1, le=256, strict=True)
    quote_characters: int = Field(default=10000, ge=1, le=10000, strict=True)
