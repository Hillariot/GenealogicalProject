"""Reproducible conservative rules. Original strings are never normalized in outputs."""

import hashlib
import re
from typing import Literal, Protocol

from genealogy_ocr.result import OCRFragment
from pydantic import BaseModel, ConfigDict, Field, model_validator

ID = r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$"


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Uncertain(Model):
    value: str | None
    precision: Literal["exact", "approximate", "range", "unknown"]
    earliest: str | None = None
    latest: str | None = None
    original: str | None = None

    @model_validator(mode="after")
    def precision_value(self):
        if self.precision == "unknown" and self.value is not None:
            raise ValueError("Unknown value must be null")
        if self.precision in {"exact", "approximate"} and not self.value:
            raise ValueError("A value is required")
        if self.precision == "range" and (not self.earliest or not self.latest):
            raise ValueError("Range bounds required")
        return self


class SourceRef(Model):
    source_id: str = Field(pattern=ID)
    document_id: str = Field(pattern=ID)
    page_id: str = Field(pattern=ID)
    quote: str


class PersonMention(Model):
    id: str
    person_id: None = None
    name: Uncertain
    original_text: str
    source_refs: list[SourceRef]
    confidence: float = Field(default=0.5, ge=0, le=1)


class FactAssertion(Model):
    id: str
    subject_id: str
    subject_kind: Literal["mention"] = "mention"
    predicate: str
    value: Uncertain
    source_refs: list[SourceRef]
    confidence: float = Field(default=0.5, ge=0, le=1)
    basis: str
    status: Literal["proposed"] = "proposed"
    contradicts_ids: list[str] = Field(default_factory=list)
    depends_on_ids: list[str]
    revision: int = 1


class Span(Model):
    entity_id: str
    start: int
    end: int


class MentionLocation(Model):
    """OCR fragment geometry in original image pixels; never inferred character boxes."""

    entity_id: str
    fragment: OCRFragment
    text_start: int = Field(ge=0)
    text_end: int = Field(gt=0)


class ExtractionRequest(Model):
    schema_version: Literal["1.0"] = "1.0"
    document_id: str = Field(pattern=ID)
    page_id: str = Field(pattern=ID)
    source_id: str = Field(pattern=ID)
    input_version_id: str = Field(pattern=ID)
    text: str = Field(max_length=2000000)
    fragments: list[OCRFragment] = Field(default_factory=list)


class ExtractionResult(Model):
    schema_version: Literal["1.0"] = "1.0"
    request: ExtractionRequest
    text_sha256: str
    extractor: Literal["explicit-rules-0.1", "natasha-person-1.0", "natasha-facts-1.0"] = (
        "explicit-rules-0.1"
    )
    mentions: list[PersonMention]
    facts: list[FactAssertion]
    spans: list[Span]
    limitations: list[str]
    locations: list[MentionLocation] = Field(default_factory=list)

    @model_validator(mode="after")
    def provenance(self):
        if hashlib.sha256(self.request.text.encode()).hexdigest() != self.text_sha256:
            raise ValueError("Text digest differs")
        entities = {v.id: v for v in [*self.mentions, *self.facts]}
        if len(entities) != len(self.mentions) + len(self.facts):
            raise ValueError("Duplicate entity IDs")
        if len({s.entity_id for s in self.spans}) != len(self.spans) or set(entities) != {
            s.entity_id for s in self.spans
        }:
            raise ValueError("Every entity needs one unique span")
        mentions = {m.id for m in self.mentions}
        entity_spans = {s.entity_id: s for s in self.spans}
        for location in self.locations:
            if (
                location.entity_id not in mentions
                or location.fragment not in self.request.fragments
            ):
                raise ValueError("Location must reference an input fragment and output mention")
            span = entity_spans[location.entity_id]
            if (
                not 0 <= location.text_start < location.text_end <= len(self.request.text)
                or self.request.text[location.text_start : location.text_end]
                != location.fragment.text
                or not (span.start < location.text_end and location.text_start < span.end)
            ):
                raise ValueError("Location text must overlap its mention in the original input")
        for span in self.spans:
            entity = entities[span.entity_id]
            if not (0 <= span.start < span.end <= len(self.request.text)):
                raise ValueError("Span out of range")
            if not entity.source_refs:
                raise ValueError("Source evidence is required")
            for ref in entity.source_refs:
                if (ref.source_id, ref.document_id, ref.page_id) != (
                    self.request.source_id,
                    self.request.document_id,
                    self.request.page_id,
                ) or ref.quote != self.request.text[span.start : span.end]:
                    raise ValueError("Source quote or identity differs")
        for fact in self.facts:
            if (
                fact.subject_id not in mentions
                or fact.subject_id not in fact.depends_on_ids
                or self.request.input_version_id not in fact.depends_on_ids
            ):
                raise ValueError("Fact dependency is not tied to this input and mention")
        return self


class Extractor(Protocol):
    def extract(self, request: ExtractionRequest) -> ExtractionResult: ...


# A patronymic is required; generic capitalized phrases are not treated as full names.
CAP = r"[А-ЯЁѢІѲѴ][а-яёѣіѳѵ]+(?:[-‐][А-ЯЁѢІѲѴ][а-яёѣіѳѵ]+)?"
PAT = r"[А-ЯЁѢІѲѴ][а-яёѣіѳѵ]*(?:ович|евич|ич|овна|евна|ична|инична|овичъ|евичъ|ичъ)"
NAME = re.compile(
    rf"(?<![А-Яа-яЁёѢѣІіѲѳѴѵ])(?:{CAP}[ \t]+{CAP}[ \t]+{PAT}|{CAP}[ \t]+{PAT}[ \t]+{CAP})(?![а-яёѣіѳѵ])"
)
DATE = r"(?:около\s+|ок\.\s+|приблизительно\s+)?(?:\d{4}\s*[–—-]\s*\d{4}|\d{1,2}[./]\d{1,2}[./]\d{4}|\d{1,2}\s+[А-Яа-яЁёѢѣІі]+\s+\d{4}|\d{4})(?:\s*г(?:ода|оду|\.)?)?"
RULES = [
    (
        "birth_date",
        rf"(?:родился|родилась|родилсѧ|рожд[её]н[а]?|дата рождения)\s*[:—-]?\s*({DATE})",
        "date",
    ),
    (
        "death_date",
        rf"(?:умер[ъ]?|умерла|скончался|скончалась|дата смерти)\s*[:—-]?\s*({DATE})",
        "date",
    ),
    (
        "birth_place",
        r"(?:место рожден[иі]я|уроженец[ъ]?|уроженка)\s*[:—-]?\s*([^;\n.]{1,120})",
        "text",
    ),
    ("death_place", r"место смерти\s*[:—-]?\s*([^;\n.]{1,120})", "text"),
    (
        "residence",
        r"(?:проживал[аъ]?|место жительства)\s*[:—-]?\s*([^;\n.]{1,120})",
        "text",
    ),
    ("sex", r"пол[ъ]?\s*:\s*(мужской|женский|муж[.]|жен[.])", "text"),
    (
        "age",
        r"\b(?:возраст[ъ]?\s*:\s*)?(\d{1,3}\s+(?:л[еѣ]т[ъ]?|год[аъ]?|года))\b",
        "text",
    ),
    (
        "occupation",
        r"(?:занятие|сословие|профессия)\s*:\s*([^;\n.]{1,120})",
        "text",
    ),
]
MONTHS = {
    "января": "01",
    "февраля": "02",
    "марта": "03",
    "апреля": "04",
    "мая": "05",
    "июня": "06",
    "июля": "07",
    "августа": "08",
    "сентября": "09",
    "октября": "10",
    "ноября": "11",
    "декабря": "12",
}


def historical_value(raw: str, kind: str) -> Uncertain:
    if kind != "date":
        return Uncertain(value=raw, precision="exact", original=raw)
    approx = bool(re.match(r"(?:около|ок\.|приблизительно)", raw, re.I))
    years = re.fullmatch(r"(\d{4})\s*[–—-]\s*(\d{4})(?:\s*г(?:ода|оду|\.)?)?", raw)
    if years and years[1] <= years[2]:
        return Uncertain(
            value=None, precision="range", earliest=years[1], latest=years[2], original=raw
        )
    value = re.sub(r"^(?:около\s+|ок\.\s+|приблизительно\s+)", "", raw, flags=re.I)
    value = re.sub(r"\s*г(?:ода|оду|\.)?$", "", value).strip()
    # Keep calendar and historical spelling unconverted; no inferred year from age.
    return Uncertain(value=value, precision="approximate" if approx else "exact", original=raw)


def identifier(request, label, start, end):
    value = (
        f"{request.input_version_id}:{request.document_id}:{request.page_id}:{label}:{start}:{end}"
    )
    return "id_" + hashlib.sha256(value.encode()).hexdigest()[:32]


class BaselineExtractor:
    def extract(self, request: ExtractionRequest) -> ExtractionResult:
        request = ExtractionRequest.model_validate(request.model_dump())
        mentions = []
        facts = []
        spans = []
        matches = list(NAME.finditer(request.text))
        for index, match in enumerate(matches):
            start, end = match.span()
            mid = identifier(request, "mention", start, end)
            name = match.group()

            def ref(quote):
                return SourceRef(
                    source_id=request.source_id,
                    document_id=request.document_id,
                    page_id=request.page_id,
                    quote=quote,
                )

            mentions.append(
                PersonMention(
                    id=mid,
                    name=Uncertain(value=name, precision="exact", original=name),
                    original_text=name,
                    source_refs=[ref(name)],
                )
            )
            spans.append(Span(entity_id=mid, start=start, end=end))
            # Stop at the next full name or newline; ambiguous third-party context is skipped.
            stop = min(
                matches[index + 1].start() if index + 1 < len(matches) else len(request.text),
                end + 600,
            )
            newline = request.text.find("\n", end, stop)
            if newline >= 0:
                stop = newline
            segment = request.text[end:stop]
            for predicate, pattern, kind in RULES:
                for found in re.finditer(pattern, segment, re.I):
                    prefix = segment[: found.start()]
                    if re.search(r"\bне\s*$", prefix, re.I):
                        continue
                    if re.search(r"\b(?:отец|мать|сын|дочь|жена|муж|супруг)\b", prefix, re.I):
                        continue  # another subject may have been introduced; do not infer ownership
                    raw_value = found[1].strip()
                    if raw_value.lower().rstrip("ъ") in {
                        "неизвестно",
                        "неизвестен",
                        "неизвестна",
                        "не указано",
                        "не установлено",
                        "неразборчиво",
                        "?",
                        "-",
                        "—",
                    }:
                        continue
                    fs, fe = end + found.start(), end + found.end()
                    fid = identifier(request, predicate, fs, fe)
                    facts.append(
                        FactAssertion(
                            id=fid,
                            subject_id=mid,
                            predicate=predicate,
                            value=historical_value(found[1].strip(), kind),
                            source_refs=[ref(request.text[fs:fe])],
                            basis="Explicit text span; uncalibrated baseline rule " + predicate,
                            depends_on_ids=[mid, request.input_version_id],
                        )
                    )
                    spans.append(Span(entity_id=fid, start=fs, end=fe))
        for fact in facts:
            fact.contradicts_ids = [
                f.id
                for f in facts
                if f.subject_id == fact.subject_id
                and f.predicate == fact.predicate
                and f.value.precision == fact.value.precision == "exact"
                and f.value.value != fact.value.value
            ]
        return ExtractionResult(
            request=request,
            text_sha256=hashlib.sha256(request.text.encode()).hexdigest(),
            mentions=mentions,
            facts=facts,
            spans=spans,
            limitations=[
                "Heuristic rules, confidence 0.5 is not calibrated accuracy",
                "Only explicit full names with patronymics and same-line labeled facts",
                "No identity merging, inferred sex, reconstructed dates or kinship",
                "Recall/75 percent threshold not measured on an agreed real control set",
            ],
        )
