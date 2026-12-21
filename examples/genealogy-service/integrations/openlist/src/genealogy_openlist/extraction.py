"""Deterministic Formular extraction; no template expansion, OCR, NER or persistence."""

import re
import unicodedata

from genealogy_matching.models import HistoricalDate, NameParts, UncertainValue
from genealogy_matching.names import normalize_text
from genealogy_search.combined import date_interval

from .contracts import OpenListAdapterError
from .extraction_models import OpenListExtraction, WikiField, WikiSection
from .extraction_profile import NUMBERED, ExtractionLimits, ExtractionProfile
from .field_dates import UNKNOWN_VALUES, historical_date
from .models import ExternalAssertion, OpenListError, OpenListRecord


def _key(value):
    return " ".join(unicodedata.normalize("NFKC", str(value)).replace("_", " ").casefold().split())


def _template_key(value):
    name = _key(value)
    if ":" in name and name.split(":", 1)[0] in {"шаблон", "template"}:
        name = name.split(":", 1)[1].strip()
    return name


def _plain(raw):
    import mwparserfromhell

    wiki = mwparserfromhell.parse(raw)
    for tag in list(wiki.filter_tags()):
        if _key(tag.tag) in {"ref", "references", "gallery", "script", "style"}:
            try:
                wiki.remove(tag)
            except ValueError:
                return None
    if wiki.filter_templates() or wiki.filter_arguments():
        return None
    visible = wiki.strip_code(normalize=True, collapse=True).strip()
    if any(mark in visible for mark in ("{{", "}}", "[[", "]]")):
        return None
    return visible


def _value(predicate, raw):
    text = _plain(raw)
    if predicate.endswith("_date"):
        return historical_date(text, raw)
    if text is None or _key(text) in UNKNOWN_VALUES:
        return UncertainValue(original=raw)
    if predicate in {"surname", "given_name", "patronymic", "full_name"} and len(text) > 512:
        return UncertainValue(original=raw)
    if predicate == "sex":
        value = {
            "мужчина": "male",
            "мужской": "male",
            "муж": "male",
            "м": "male",
            "женщина": "female",
            "женский": "female",
            "жен": "female",
            "ж": "female",
        }.get(_key(text))
        return UncertainValue(value=value, precision="exact" if value else "unknown", original=raw)
    return UncertainValue(value=text, precision="exact", original=raw)


class OpenListRecordExtractor:
    def __init__(self, profile=None, limits=None):
        self.profile = ExtractionProfile.model_validate(
            (profile or ExtractionProfile()).model_dump()
        )
        self.limits = ExtractionLimits.model_validate((limits or ExtractionLimits()).model_dump())

    def extract(self, record: OpenListRecord) -> OpenListExtraction:
        record = OpenListRecord.model_validate(record.model_dump())
        if len(record.content) > self.limits.max_input_characters:
            raise OpenListAdapterError(
                OpenListError(
                    code="invalid_response", message="Wiki content exceeds the extraction budget"
                )
            )
        try:
            return self._extract(record)
        except RecursionError:
            raise OpenListAdapterError(
                OpenListError(
                    code="invalid_response",
                    message="Wiki markup exceeds the parser recursion budget",
                )
            ) from None

    def _extract(self, record):
        import mwparserfromhell
        from mwparserfromhell.nodes import Heading, Template, Text

        text = record.content
        clean = record.model_dump() | {"assertions": ()}
        if record.provenance_details:
            clean["provenance_details"]["transformations"] = (
                "Deterministic Formular field extraction and normalization; templates are not expanded.",
            )
        issues = []
        code = mwparserfromhell.parse(text)
        if sum(1 for _ in code.ifilter(recursive=True)) > self.limits.max_nodes:
            raise OpenListAdapterError(
                OpenListError(code="invalid_response", message="Wiki AST exceeds the node budget")
            )
        templates, headings, offset = [], [], 0
        supported = {_template_key(t) for t in self.profile.templates}
        for node in code.nodes:
            raw = str(node)
            if isinstance(node, Template) and _template_key(node.name) in supported:
                templates.append((node, offset, offset + len(raw)))
            if isinstance(node, Heading):
                headings.append((node, offset, offset + len(raw)))
            offset += len(raw)
        namespace = record.namespace
        titled_namespace = record.source.title.split(":", 1)[0].casefold()
        if (
            namespace not in (None, 0)
            or titled_namespace
            in {
                "шаблон",
                "template",
                "категория",
                "category",
                "файл",
                "file",
                "служебная",
                "special",
            }
            or re.match(r"^\s*#(?:redirect|перенаправление)\b", text, re.I)
        ):
            classification = "not_person"
        elif len(templates) > 1:
            classification = "ambiguous"
            issues.append("Multiple subject templates; their fields were not combined")
        elif not templates:
            broken = any(
                isinstance(node, Text)
                and "{{" in str(node)
                and any(name in _key(node) for name in supported)
                for node in code.nodes
            )
            classification = (
                "malformed"
                if broken
                else "unsupported"
                if code.filter_templates()
                else "not_person"
            )
            issues.append("No single supported top-level person template")
        else:
            classification = "person"
        fields, assertions = [], []
        evidence_keys = set()
        aliases = {_key(k): v for k, v in self.profile.field_aliases.items()}
        prefix = f"{record.source.source_id}:r{record.revision_id}:{record.content_sha256}"
        for template, start, _end in templates:
            cursor = start + 2 + len(str(template.name))
            if len(fields) + len(template.params) > self.limits.max_parameters:
                raise OpenListAdapterError(
                    OpenListError(
                        code="invalid_response",
                        message="Wiki template exceeds the parameter budget",
                    )
                )
            for param in template.params:
                quote = str(param)
                at = cursor + 1
                cursor += 1 + len(quote)
                if text[at : at + len(quote)] != quote:
                    raise OpenListAdapterError(
                        OpenListError(
                            code="invalid_response",
                            message="Wiki parser changed a source parameter",
                        )
                    )
                key = _key(param.name)
                numbered = re.fullmatch(r"(.+)\s+(\d+)", key)
                if numbered and numbered[1] in NUMBERED:
                    key = numbered[1]
                predicate = aliases.get(key)
                assertion_id = None
                issue = None
                if classification != "person":
                    issue = "unassigned_subject"
                elif predicate is None:
                    issue = "unknown_field"
                elif len(quote) > self.limits.quote_characters:
                    issue = "quote_budget_exceeded"
                else:
                    value = _value(predicate, str(param.value))
                    evidence_key = (predicate, value.model_dump_json(), quote)
                    if evidence_key in evidence_keys:
                        issue = "duplicate_evidence"
                    else:
                        evidence_keys.add(evidence_key)
                        assertion_id = f"{prefix}:field:{len(fields)}"
                        assertions.append(
                            ExternalAssertion(
                                id=assertion_id, predicate=predicate, value=value, quote=quote
                            )
                        )
                        if value.precision == "unknown":
                            issue = "unknown_or_unresolved_value"
                fields.append(
                    WikiField(
                        name=str(param.name),
                        raw_value=str(param.value),
                        quote=quote,
                        start=at,
                        end=at + len(quote),
                        predicate=predicate,
                        assertion_id=assertion_id,
                        issue=issue,
                    )
                )
        sections = []
        section_predicates = {
            "биография": "biography",
            "дополнительные данные": "historical_details",
            "примечания": "notes",
            "примечание": "notes",
            "источники": "source_reference",
        }
        for i, (heading, _start, body_start) in enumerate(headings):
            if len(sections) >= self.limits.max_sections:
                raise OpenListAdapterError(
                    OpenListError(
                        code="invalid_response",
                        message="Wiki sections exceed the extraction budget",
                    )
                )
            body_end = next(
                (at for later, at, _ in headings[i + 1 :] if later.level <= heading.level),
                len(text),
            )
            body = text[body_start:body_end]
            label = str(heading.title).strip()
            sections.append(
                WikiSection(
                    heading=label,
                    raw_content=body,
                    text=_plain(body),
                    start=body_start,
                    end=body_end,
                )
            )
            predicate = section_predicates.get(_key(label))
            if classification == "person" and predicate and body.strip():
                if len(body) <= self.limits.quote_characters:
                    value = _value(predicate, body)
                    evidence_key = (predicate, value.model_dump_json(), body)
                    if evidence_key not in evidence_keys:
                        evidence_keys.add(evidence_key)
                        assertions.append(
                            ExternalAssertion(
                                id=f"{prefix}:section:{i}",
                                predicate=predicate,
                                value=value,
                                quote=body,
                            )
                        )
                else:
                    issues.append(
                        f"Section {i} preserved outside assertions: quote budget exceeded"
                    )
        assertions = self._alternatives(assertions, issues)
        parts = {}
        for role in ("surname", "given_name", "patronymic"):
            values = {
                a.value.value
                for a in assertions
                if a.predicate == role and a.value.precision == "exact" and a.value.value
            }
            if len(values) == 1:
                parts[role] = next(iter(values))
        if not parts and classification == "person":
            issues.append("Name components absent; page title retained without guessing name order")
        if any(f.issue for f in fields):
            issues.append("Raw unknown, duplicate, empty or unresolved parameters were retained")
        enriched = OpenListRecord.model_validate(clean | {"assertions": tuple(assertions)})
        single = templates[0] if len(templates) == 1 and classification == "person" else None
        return OpenListExtraction(
            record=enriched,
            classification=classification,
            fields=tuple(fields),
            sections=tuple(sections),
            name_parts=NameParts(**parts),
            template_start=single[1] if single else None,
            template_end=single[2] if single else None,
            issues=tuple(dict.fromkeys(issues)),
        )

    @staticmethod
    def _alternatives(assertions, issues):
        unique = {
            "surname",
            "given_name",
            "patronymic",
            "full_name",
            "sex",
            "birth_date",
            "death_date",
        }
        edges = {a.id: [] for a in assertions}
        for i, left in enumerate(assertions):
            for right in assertions[i + 1 :]:
                if left.predicate != right.predicate or left.predicate not in unique:
                    continue
                if left.value.precision == "unknown" or right.value.precision == "unknown":
                    continue
                conflict = False
                if isinstance(left.value, HistoricalDate) and isinstance(
                    right.value, HistoricalDate
                ):
                    if "approximate" in {left.value.precision, right.value.precision}:
                        issues.append(
                            "Approximate date alternatives require review; no exact conflict inferred"
                        )
                        continue
                    a, b = date_interval(left.value, 0), date_interval(right.value, 0)
                    if a and b and left.value.calendar == right.value.calendar:
                        conflict = a[1] < b[0] or b[1] < a[0]
                elif left.value.value and right.value.value:
                    a, b = left.value.value, right.value.value
                    left_key = normalize_text(a).key if len(a) <= 512 else a.casefold()
                    right_key = normalize_text(b).key if len(b) <= 512 else b.casefold()
                    conflict = left_key != right_key
                if conflict:
                    edges[left.id].append(right.id)
                    edges[right.id].append(left.id)
                    issues.append(
                        f"Potential conflicting alternatives: {left.predicate}; review required"
                    )
        return [a.model_copy(update={"contradicts_ids": tuple(edges[a.id])}) for a in assertions]
