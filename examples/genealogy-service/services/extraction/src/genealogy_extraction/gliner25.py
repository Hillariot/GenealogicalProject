"""Source-grounded proposals from the experimental GLiNER2.5 boundary model."""

import hashlib
import logging
import math
import re
from bisect import bisect_right
from dataclasses import dataclass
from threading import Lock

from pydantic import Field, model_validator

from genealogy_extraction.core import (
    ExtractionRequest,
    FactAssertion,
    Model,
    PersonMention,
    SourceRef,
    Span,
    Uncertain,
    identifier,
)
from genealogy_extraction.experimental_result import EXTRACTOR, GLiNERExtractionResult, TextEvidence
from genealogy_extraction.facts import DATE, UNKNOWN, FactExtractor, uncertain
from genealogy_extraction.source_text import historical_shadow, locate

CHECKPOINT = "fastino/gliner2.5-multi-v1"
REVISION = "7b005274e82da37dcf1f5fd9d6a2ef413c6a004c"
logger = logging.getLogger(__name__)

NAME_FIELDS = {
    "given_name": "личное имя человека внутри названного имени",
    "patronymic": "отчество, в том числе историческая форма на -ов или -ев",
    "surname": "фамилия человека, включая составную фамилию",
}
ROLE_CUES = {
    "child": r"родилс[яѧ]|родилась|младен\w*|реб[её]нок",
    "groom": r"жених\w*",
    "bride": r"нев[еѣ]ст\w*",
    "father": r"родител\w*|отец|отца",
    "mother": r"родител\w*|мать|матери",
    "godparent": r"кр[еёѣ]стн\w*|воспр[иеіѣ]+м\w*",
    "witness": r"свид[еѣ]тел\w*",
    "guarantor": r"поручител\w*",
}
ROLE_DESCRIPTIONS = {
    "child": "имя ребёнка, чьё рождение явно записано",
    "groom": "имя жениха в записи о браке",
    "bride": "имя невесты в записи о браке",
    "father": "имя отца в записи о рождении ребёнка",
    "mother": "имя матери в записи о рождении ребёнка",
    "godparent": "имя крёстного или восприемника при крещении",
    "witness": "имя явно указанного свидетеля события",
    "guarantor": "имя явно указанного поручителя в записи о браке",
}
RELATIONS = {
    "birth_date": (
        "человек → явно указанная дата его рождения",
        r"родил\w*|рожд\w*|г\s*\.\s*р\.",
    ),
    "marriage_date": (
        "человек → дата его венчания или брака",
        r"брак\w*|в[еѣ]нча\w*|женил\w*|замуж",
    ),
    "death_date": ("человек → явно указанная дата его смерти", r"умер\w*|скончал\w*|смерт\w*"),
    "birth_place": ("человек → явно указанное место его рождения", r"родил\w*|рожд\w*|урожен\w*"),
    "marriage_place": (
        "человек → явно указанное место его брака",
        r"брак\w*|в[еѣ]нча\w*|женил\w*|замуж",
    ),
    "death_place": ("человек → явно указанное место его смерти", r"умер\w*|скончал\w*|смерт\w*"),
    "residence": (
        "житель → явно указанное место проживания",
        r"жил[аи]?|прожива\w*|жител\w*|жительства",
    ),
    "father": (
        "ребёнок → его явно названный отец",
        r"отец|отца|сын[ъау]?|дочь|дочер\w*|родител\w*",
    ),
    "mother": (
        "ребёнок → его явно названная мать",
        r"мать|матери|сын[ъау]?|дочь|дочер\w*|родител\w*",
    ),
    "parent": ("ребёнок → его родитель без уточнения пола", r"родител\w*|сын[ъау]?|дочь|дочер\w*"),
    "child": (
        "родитель → его явно указанный сын или дочь",
        r"сын[ъау]?|дочь|дочер\w*|д[еѣ]ти|реб[её]нок",
    ),
    "spouse": (
        "супруг → его муж, жена или супруг в записи о браке",
        r"муж\w*|жен[аыу]\w*|супруг\w*|брак\w*",
    ),
    "sibling": ("человек → его явно указанные брат или сестра", r"брат\w*|сестр\w*"),
    "godparent": ("крещёный ребёнок → его крёстный или восприемник", ROLE_CUES["godparent"]),
    "witness": ("участник события → названный свидетель этого события", ROLE_CUES["witness"]),
    "guarantor": (
        "жених или невеста → поручитель с соответствующей стороны",
        ROLE_CUES["guarantor"],
    ),
}
PERSON_RELATIONS = frozenset(
    {
        "father",
        "mother",
        "parent",
        "child",
        "spouse",
        "sibling",
        "godparent",
        "witness",
        "guarantor",
    }
)
SOURCE_FIELDS = {
    "place": "явно названный населённый пункт, приход, волость или уезд",
    "archive_reference": "явный архивный шифр: архив, фонд, опись, дело или лист",
}
ARCHIVE = re.compile(r"\b(?:фонд|опись|д[еѣ]ло|лист|[фолд]\.)\s*\d|\b(?:ГАРФ|РГИА|РГАДА)\b", re.I)
NEGATION = re.compile(r"\bне\s+(?:(?:был[аи]?|явля\w*)\s+)?$", re.I)
HEDGE = re.compile(r"\?|\b(?:возможно|вероятно|предположительно|предположит\.)", re.I)
DATE_PREFIX = re.compile(r"\b(?:около|ок\.|приблизительно|не ранее|не позднее)\s+$", re.I)
SPACE = re.compile(r"\s+")

type Position = tuple[int, int]


class GLiNERSettings(Model):
    device: str = Field(default="cpu", pattern=r"^(?:cpu|auto|cuda(?::[0-9]+)?)$")
    checkpoint_dir: str | None = None
    cpu_fallback: bool = True
    chunk_chars: int = Field(default=800, ge=128, le=1600)
    overlap_chars: int = Field(default=160, ge=0, le=800)
    threshold: float = Field(default=0.5, gt=0, le=1)

    @model_validator(mode="after")
    def bounded_overlap(self):
        if self.overlap_chars > self.chunk_chars // 2:
            raise ValueError("overlap_chars must be at most half of chunk_chars")
        return self


def windows(text: str, size: int, overlap: int):
    """Yield one bounded window at a time with up to overlap original characters."""
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            boundary = list(SPACE.finditer(text, end - size // 4, end))
            if boundary:
                end = boundary[-1].end()
        yield start, text[start:end]
        if end == len(text):
            return
        next_start = end - overlap
        # If the overlap starts midword, keep a suffix starting at the next boundary.
        if next_start < end and not (text[next_start - 1].isspace() or text[next_start].isspace()):
            boundary = SPACE.search(text, next_start, end)
            next_start = boundary.start() if boundary else end
        start = next_start


def cuda_device(torch, requested):
    device = "cuda:0" if requested in {"auto", "cuda"} else requested
    if not torch.cuda.is_available() or int(device.split(":")[1]) >= torch.cuda.device_count():
        raise RuntimeError("CUDA is unavailable")
    capability = torch.cuda.get_device_capability(device)
    arches = torch.cuda.get_arch_list()
    compatible = any(f"sm_{capability[0]}{minor}" in arches for minor in range(capability[1] + 1))
    if not compatible:
        raise RuntimeError(
            f"PyTorch CUDA kernels {arches} do not cover device capability {capability}"
        )
    probe = torch.ones((16, 16), device=device, dtype=torch.float32)
    (probe @ probe).sum().item()
    return device


class LocalBoundaryModel:
    def __init__(self, settings):
        import torch
        from gliner2 import AutoExtractor

        self.torch = torch
        self.device = "cpu"
        self.fallback_reason = None
        source = settings.checkpoint_dir or CHECKPOINT
        revision = {} if settings.checkpoint_dir else {"revision": REVISION}
        self.model = (
            AutoExtractor.from_pretrained(
                source,
                architecture="boundary",
                local_files_only=True,
                map_location="cpu",
                compile=False,
                quantize=False,
                **revision,
            )
            .float()
            .eval()
        )
        if settings.device != "cpu":
            try:
                target = cuda_device(torch, settings.device)
                self.model.to(target)
                self.device = target
            except (RuntimeError, ValueError) as exc:
                if not settings.cpu_fallback:
                    raise
                self.to_cpu(type(exc).__name__)
        self.schema = (
            self.model.create_schema()
            .entities(
                {
                    "person": "полное имя или явно названная часть имени исторического лица",
                    **NAME_FIELDS,
                    **ROLE_DESCRIPTIONS,
                    **SOURCE_FIELDS,
                }
            )
            .relations({label: desc for label, (desc, _) in RELATIONS.items()})
        )

    def to_cpu(self, reason):
        self.model.to("cpu")
        self.device = "cpu"
        self.fallback_reason = reason
        if self.torch.cuda.is_initialized():
            self.torch.cuda.empty_cache()
        logger.warning("GLiNER2.5 switched to CPU (%s)", reason)

    def predict(self, text, threshold):
        # Official single-input method uses batch_size=1 and num_workers=0.
        return self.model.extract(
            text,
            self.schema,
            threshold=threshold,
            include_spans=True,
            include_confidence=True,
            overlap_policy="nested",
            max_len=1600,
        )

    def can_retry_on_cpu(self, exc):
        return self.device.startswith("cuda:") and (
            isinstance(exc, self.torch.cuda.OutOfMemoryError)
            or "no kernel image" in str(exc).lower()
            or "invalid device function" in str(exc).lower()
        )


@dataclass(frozen=True)
class Detection:
    position: Position
    score: float


def read_span(raw, chunk, offset, text, threshold):
    if not isinstance(raw, dict):
        return None
    start, end, score = raw.get("start"), raw.get("end"), raw.get("confidence")
    if (
        type(start) is not int
        or type(end) is not int
        or not 0 <= start < end <= len(chunk)
        or type(score) not in {float, int}
        or not math.isfinite(score)
        or not threshold <= score <= 1
        or chunk[start:end] != raw.get("text")
        or not chunk[start:end].strip()
    ):
        return None
    a, b = offset + start, offset + end
    # Boundary cuts inside an unusually long token cannot create new evidence.
    if (start == 0 and a and text[a - 1].isalnum() and text[a].isalnum()) or (
        end == len(chunk) and b < len(text) and text[b - 1].isalnum() and text[b].isalnum()
    ):
        return None
    return Detection((a, b), score)


def word_cue(pattern):
    return re.compile(rf"(?<!\w)(?:{pattern})ъ?(?!\w)", re.I)


CUES = {name: word_cue(pattern) for name, (_, pattern) in RELATIONS.items()}
ROLES = {name: word_cue(pattern) for name, pattern in ROLE_CUES.items()}


def support(text, start, end, cue, *, lookback=120):
    # Search immediately around the proposed endpoints and preserve the literal cue.
    lower = max(0, start - lookback, text.rfind("\n", 0, start) + 1)
    upper = min(len(text), end + 45)
    newline = text.find("\n", end, upper)
    if newline >= 0:
        upper = newline
    match = min(
        cue.finditer(text, lower, upper),
        key=lambda m: max(start - m.end(), m.start() - end, 0),
        default=None,
    )
    if match is None or NEGATION.search(text[max(lower, match.start() - 32) : match.start()]):
        return None
    return min(start, match.start()), max(end, match.end())


def name_positions(entities, text):
    candidates = {}
    for (label, a, b), score in entities.items():
        if label == "person" or label in NAME_FIELDS or label in ROLES:
            raw = text[a:b]
            if "\n" not in raw and any(c.isalpha() for c in raw):
                candidates[a, b] = max(score, candidates.get((a, b), 0))
    selected = []
    for candidate in sorted(candidates, key=lambda p: (p[0], -p[1])):
        if not selected or selected[-1][1] <= candidate[0]:
            selected.append(candidate)
        elif candidate[1] - candidate[0] > selected[-1][1] - selected[-1][0]:
            selected[-1] = candidate
    return {position: candidates[position] for position in selected}


class GLiNERExtractor:
    def __init__(self, settings=None, *, model=None):
        self.settings = settings or GLiNERSettings()
        self.model = model if model is not None else LocalBoundaryModel(self.settings)
        # Reuse the date parser without loading the Natasha NER weights.
        from pymorphy3 import MorphAnalyzer

        self.dates = FactExtractor(MorphAnalyzer(), None, None, historical_shadow)
        self.lock = Lock()

    def extract(self, request: ExtractionRequest) -> GLiNERExtractionResult:
        with self.lock:
            try:
                return self._extract(request)
            except RuntimeError as exc:
                if not self.settings.cpu_fallback or not self.model.can_retry_on_cpu(exc):
                    raise
                reason = type(exc).__name__
            # Retry the entire request, after releasing the failed traceback and its tensors.
            self.model.to_cpu(reason)
            return self._extract(request)

    def _predict(self, text):
        entities, edges = {}, {}
        for offset, chunk in windows(text, self.settings.chunk_chars, self.settings.overlap_chars):
            if not chunk.strip():
                continue
            payload = self.model.predict(chunk, self.settings.threshold)
            for label, values in payload.get("entities", {}).items():
                for raw in values:
                    span = read_span(raw, chunk, offset, text, self.settings.threshold)
                    if span:
                        key = (label, *span.position)
                        entities[key] = max(span.score, entities.get(key, 0))
            for label, values in payload.get("relation_extraction", {}).items():
                if label not in CUES:
                    continue
                for raw in values:
                    head, tail = (
                        read_span(raw.get(key), chunk, offset, text, self.settings.threshold)
                        for key in ("head", "tail")
                    )
                    if head and tail and head.position != tail.position:
                        key = (label, head.position, tail.position)
                        edges[key] = max(min(head.score, tail.score), edges.get(key, 0))
        return entities, edges

    def _extract(self, request):
        request = ExtractionRequest.model_validate(request.model_dump())
        text = request.text
        entities, edges = self._predict(text)
        people = name_positions(entities, text)
        starts = [position[0] for position in people]
        positions = list(people)
        mentions, mention_ids, spans = [], {}, []
        facts, evidence = {}, []

        def person(position):
            a, b = position
            index = bisect_right(starts, a) - 1
            if index >= 0 and b <= positions[index][1]:
                return positions[index]

        def original(position):
            return text[position[0] : position[1]]

        def ref(position):
            return SourceRef(
                source_id=request.source_id,
                document_id=request.document_id,
                page_id=request.page_id,
                quote=original(position),
            )

        def span(entity_id, position):
            return Span(entity_id=entity_id, start=position[0], end=position[1])

        def emit(label, subject, target, quote, value, score, dependency=None):
            mid = mention_ids[subject]
            dependencies = [mid, request.input_version_id]
            if dependency is not None:
                dependencies.append(mention_ids[dependency])
            key = value.value if label == "record_role" else target
            fid = identifier(request, f"{EXTRACTOR}:{label}:{mid}:{key}", *quote)
            if fid in facts and facts[fid][0].confidence >= score:
                return
            facts[fid] = (
                FactAssertion(
                    id=fid,
                    subject_id=mid,
                    predicate=label,
                    value=value,
                    source_refs=[ref(quote)],
                    confidence=score,
                    basis=f"GLiNER2.5 experimental proposal on {self.model.device}; uncalibrated",
                    depends_on_ids=dependencies,
                ),
                span(fid, quote),
            )

        for position, score in people.items():
            mid = identifier(request, "mention", *position)
            mention_ids[position] = mid
            raw = original(position)
            after_name = text[position[1] : position[1] + 1]
            mentions.append(
                PersonMention(
                    id=mid,
                    name=uncertain(
                        raw,
                        approximate=bool(HEDGE.search(raw) or after_name == "?"),
                    ),
                    original_text=raw,
                    source_refs=[ref(position)],
                    confidence=score,
                )
            )
            spans.append(span(mid, position))

        for (label, a, b), score in sorted(entities.items()):
            position = (a, b)
            subject = person(position)
            if label in NAME_FIELDS and subject:
                emit(label, subject, position, position, uncertain(original(position)), score)
            if label in ROLES and subject:
                quote = support(text, *subject, ROLES[label], lookback=self.settings.chunk_chars)
                if quote:
                    value = Uncertain(
                        value=label,
                        precision="approximate" if HEDGE.search(original(quote)) else "exact",
                        original=original(quote),
                    )
                    emit("record_role", subject, subject, quote, value, score)
            if label in SOURCE_FIELDS and (
                label != "archive_reference" or ARCHIVE.search(original(position))
            ):
                eid = identifier(request, f"{EXTRACTOR}:{label}", *position)
                evidence.append(
                    TextEvidence(
                        id=eid,
                        kind=label,
                        value=uncertain(original(position)),
                        start=a,
                        end=b,
                        source_refs=[ref(position)],
                        confidence=score,
                    )
                )

        for (label, head, tail), score in sorted(edges.items()):
            subject = person(head)
            target = person(tail) if label in PERSON_RELATIONS else None
            if (
                subject is None
                or subject == target
                or (label in PERSON_RELATIONS and target is None)
            ):
                continue
            tail = target or tail
            if label.endswith("_date"):
                a, b = tail
                prefix = DATE_PREFIX.search(text[max(0, a - 24) : a])
                if prefix:
                    tail = (a - len(prefix[0]), b)
                # A model span inside a longer date must not become a precise date.
                date = next(
                    (
                        m
                        for m in DATE.finditer(text, max(0, tail[0] - 36), min(len(text), b + 36))
                        if m.start() <= tail[0] and m.end() >= b
                    ),
                    None,
                )
                if date:
                    tail = date.span()
                elif not UNKNOWN.fullmatch(original(tail)):
                    continue
            a, b = min(subject[0], tail[0]), max(subject[1], tail[1])
            if b - a > self.settings.chunk_chars:
                continue
            quote = support(text, a, b, CUES[label])
            if quote is None:
                continue
            raw = original(tail)
            approximate = bool(HEDGE.search(original(quote)))
            value = (
                self.dates.date_value(raw, original(quote))
                if label.endswith("_date")
                else uncertain(raw, approximate=approximate)
            )
            if approximate and value.precision == "exact":
                value.precision = "approximate"
            emit(label, subject, tail, quote, value, score, target)

        locations = locate(request, spans[: len(mentions)])
        spans.extend(item[1] for item in facts.values())
        limitations = [
            "Experimental GLiNER2.5 scores are uncalibrated. All assertions require review.",
            "Relation endpoints must co-occur in one window and align with source text and explicit cues.",
            "No cross-window coreference, calendar conversion or identity resolution.",
            f"Inference device: {self.model.device}; batch size: 1.",
        ]
        if self.model.fallback_reason:
            limitations.append(f"CPU fallback: {self.model.fallback_reason}.")
        return GLiNERExtractionResult(
            request=request,
            text_sha256=hashlib.sha256(text.encode()).hexdigest(),
            extractor=EXTRACTOR,
            mentions=mentions,
            facts=[item[0] for item in facts.values()],
            spans=spans,
            evidence=evidence,
            locations=locations,
            limitations=limitations,
        )
