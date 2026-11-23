"""Offline Natasha integration. Preserve source offsets through historical spelling changes."""

import hashlib
import re
from collections import defaultdict
from threading import Lock

from genealogy_ocr.result import OCRDocumentResult
from natasha import PER, Doc, NamesExtractor, NewsEmbedding, NewsNERTagger, Segmenter
from pymorphy3 import MorphAnalyzer

from genealogy_extraction.core import (
    ExtractionRequest,
    ExtractionResult,
    MentionLocation,
    PersonMention,
    SourceRef,
    Span,
    Uncertain,
    identifier,
)
from genealogy_extraction.facts import FactExtractor

WORD = re.compile(r"[А-Яа-яЁёѢѣІіѲѳѴѵ]+")
HISTORICAL = str.maketrans("ѢѣІіѲѳѴѵ", "ЕеИиФфИи")
PERSON_CUE = re.compile(
    r"(?:крестьян\w*|мещан\w*|куп\w*|священник\w*|вдов\w*|"
    r"сын\w*|доч\w*|отец|отца|мат[ьи]|жен[аыеу]|муж\w*|супруг\w*|"
    r"господин\w*|граждан\w*|имя|отчество|фамилия)\s*(?:его\s+|ее\s+|их\s+)?[:—-]?\s*$",
    re.I,
)
PERSON_AFTER = re.compile(
    r"^\s*(?:[,;:]\s*)?(?:\d{1,3}\s+(?:лет|года?)\b|"
    r"родил\w*|умер\w*|скончал\w*|прибыл\w*|сообщил\w*|выступил\w*)\b",
    re.I,
)
AMBIGUOUS = {"вера", "надежда", "любовь", "роман", "лев", "мир"}
ROLES = {"купец", "крестьянин", "мещанин", "священник", "вдова", "сын", "дочь", "жена"}


def historical_shadow(text):
    """A private lookup view with a reversible map to untouched OCR characters."""
    chars, offsets = [], []
    for index, char in enumerate(text):
        if char in "ъЪ" and (index + 1 == len(text) or not text[index + 1].isalpha()):
            if offsets:
                offsets[-1] = (offsets[-1][0], index + 1)
            continue
        chars.append(char.translate(HISTORICAL))
        offsets.append((index, index + 1))
    return "".join(chars), offsets


class NatashaExtractor:
    """One proposed PersonMention per occurrence, using existing storage DTOs."""

    def __init__(self):
        self.morph = MorphAnalyzer()
        self.names = NamesExtractor(self.morph)
        self.segmenter = Segmenter()
        self.ner = NewsNERTagger(NewsEmbedding())
        self.facts = FactExtractor(self.morph, self.segmenter, self.ner, historical_shadow)
        # Yargy parser and tagger instances are reused by worker threads.
        self.lock = Lock()

    def _spans(self, text):
        shadow, offsets = historical_shadow(text)
        candidates = set()
        # Prevent grammar matches from joining separate table rows or page lines.
        line_start = 0
        for line in shadow.splitlines(keepends=True):
            doc = Doc(line)
            doc.segment(self.segmenter)
            doc.tag_ner(self.ner)
            persons = [(s.start, s.stop) for s in doc.spans if s.type == PER]
            excluded = [(s.start, s.stop) for s in doc.spans if s.type != PER]
            grammar = [(m.start, m.stop) for m in self.names(line)]
            for start, end in sorted(set(persons + grammar)):
                words = list(WORD.finditer(line, start, end))
                if not words:
                    continue
                # Natasha's permissive MAYBE_LAST can consume a role before a name.
                while len(words) > 1 and self.morph.parse(words[0].group())[0].normal_form in ROLES:
                    words.pop(0)
                    start = words[0].start()
                raw = line[start:end]
                if any(start < b and a < end for a, b in excluded):
                    continue
                ner = (start, end) in persons
                cue = bool(PERSON_CUE.search(line[max(0, start - 60) : start]))
                cue |= bool(PERSON_AFTER.search(line[end : end + 60]))
                if len(words) == 1:
                    parses = self.morph.parse(words[0].group())
                    personal = any(p.tag.grammemes & {"Name", "Patr", "Surn"} for p in parses)
                    ambiguous = any(p.normal_form in AMBIGUOUS for p in parses)
                    if not personal or not (ner or cue) or (ambiguous and not cue):
                        continue
                elif not ner:
                    if not all(w.group()[0].isupper() for w in words):
                        continue
                    tags = [self.morph.parse(w.group()) for w in words]
                    if not all(
                        any(p.tag.grammemes & {"Name", "Patr", "Surn"} for p in ps) for ps in tags
                    ):
                        continue
                if not raw.strip():
                    continue
                candidates.add((offsets[line_start + start][0], offsets[line_start + end - 1][1]))
            # Natasha's name grammar has no standalone patronymic production.
            for word in WORD.finditer(line):
                if (
                    word.group()[0].isupper()
                    and any("Patr" in p.tag for p in self.morph.parse(word.group()))
                    and PERSON_CUE.search(line[max(0, word.start() - 60) : word.start()])
                ):
                    candidates.add(
                        (
                            offsets[line_start + word.start()][0],
                            offsets[line_start + word.end() - 1][1],
                        )
                    )
            line_start += len(line)
        # Collapse overlapping recognizer proposals only, never distinct occurrences.
        selected = []
        for start, end in sorted(candidates, key=lambda s: (-(s[1] - s[0]), s[0])):
            if not any(start < b and a < end for a, b in selected):
                selected.append((start, end))
        return sorted(selected)

    def extract(self, request: ExtractionRequest) -> ExtractionResult:
        request = ExtractionRequest.model_validate(request.model_dump())
        if request.document_type in {"revision_list", "metric_book"}:
            from genealogy_extraction.records import extract_records

            return extract_records(self, request)
        return self._extract_plain(request)

    def _extract_plain(self, request: ExtractionRequest) -> ExtractionResult:
        request = ExtractionRequest.model_validate(request.model_dump())
        with self.lock:
            found = self._spans(request.text)
        mentions, spans = [], []
        for start, end in found:
            raw = request.text[start:end]
            mid = identifier(request, "mention", start, end)
            mentions.append(
                PersonMention(
                    id=mid,
                    name=Uncertain(value=raw, precision="exact", original=raw),
                    original_text=raw,
                    source_refs=[
                        SourceRef(
                            source_id=request.source_id,
                            document_id=request.document_id,
                            page_id=request.page_id,
                            quote=raw,
                        )
                    ],
                    confidence=0.65 if len(WORD.findall(raw)) > 1 else 0.4,
                )
            )
            spans.append(Span(entity_id=mid, start=start, end=end))
        with self.lock:
            facts, fact_spans = self.facts.extract(request, mentions, spans)
        spans.extend(fact_spans)
        return ExtractionResult(
            request=request,
            text_sha256=hashlib.sha256(request.text.encode()).hexdigest(),
            extractor="natasha-facts-1.0",
            mentions=mentions,
            facts=facts,
            spans=spans,
            locations=locate(request, spans[: len(mentions)]),
            limitations=[
                "Natasha news-domain models; historical OCR requires researcher review",
                "Confidence 0.65 (multiple tokens) / 0.4 (single token) is uncalibrated",
                "Unknown name components stay absent; no identity merging or kinship inference",
                "Names split across lines, severe OCR damage and rare names may be missed",
                "Coordinates describe exact aligned OCR fragments, not individual character boxes",
                "Explicit event/label scopes only; ambiguous subjects and unanchored relative dates are not resolved",
                "Fact confidence 0.55 is uncalibrated; partial dates and source calendars are not completed or converted",
            ],
        )

    def extract_document(
        self, document: OCRDocumentResult, *, source_id: str, input_version_ids: dict[str, str]
    ) -> list[ExtractionResult]:
        document = OCRDocumentResult.model_validate(document.model_dump())
        return self.extract_pages(
            [
                ExtractionRequest(
                    document_id=document.document_id,
                    page_id=page.page_id,
                    source_id=source_id,
                    input_version_id=input_version_ids[page.page_id],
                    text=page.recognized_text,
                    fragments=page.fragments,
                    document_type=page.document_type,
                    page_number=page.page_number,
                )
                for page in document.pages
                if page.status != "failed"
            ]
        )

    def extract_pages(self, requests: list[ExtractionRequest]) -> list[ExtractionResult]:
        from genealogy_extraction.records import link_continuations

        results = [self.extract(request) for request in requests]
        return link_continuations(results)


def aligned_fragments(request):
    """Align each fragment kind independently, abstaining on ambiguous text occurrences."""
    groups = defaultdict(list)
    for fragment in request.fragments:
        groups[fragment.kind].append(fragment)
    aligned = []
    for fragments in groups.values():
        fragments = sorted((f for f in fragments if f.text), key=lambda f: f.order)
        earliest, latest = {}, {}
        cursor = 0
        for index, fragment in enumerate(fragments):
            start = request.text.find(fragment.text, cursor)
            if start >= 0:
                earliest[index] = start
                cursor = start + len(fragment.text)
        cursor = len(request.text)
        for index in range(len(fragments) - 1, -1, -1):
            fragment = fragments[index]
            start = request.text.rfind(fragment.text, 0, cursor)
            if start >= 0:
                latest[index] = start
                cursor = start
        for index, fragment in enumerate(fragments):
            start = earliest.get(index)
            if start is None or start != latest.get(index):
                continue
            end = start + len(fragment.text)
            aligned.append((fragment, start, end))
    return aligned


def locate(request, spans):
    locations = []
    for fragment, start, end in aligned_fragments(request):
        if fragment.bbox is None:
            continue
        for span in spans:
            if span.start < end and start < span.end:
                locations.append(
                    MentionLocation(
                        entity_id=span.entity_id, fragment=fragment, text_start=start, text_end=end
                    )
                )
    return locations


_extractor = None
_load_lock = Lock()


def person_extractor():
    """Load package-bundled models once, without downloads or remote inference."""
    global _extractor
    with _load_lock:
        if _extractor is None:
            _extractor = NatashaExtractor()
        return _extractor
