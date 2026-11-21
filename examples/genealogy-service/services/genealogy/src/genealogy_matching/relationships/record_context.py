"""Consume existing source-record assertions, never infer a table or merge people."""

import re
from collections import defaultdict


def memberships(dataset, version):
    result = defaultdict(set)
    for fact in dataset.facts:
        if (
            fact.predicate in {"record_member", "household_member"}
            and fact.value.precision == "exact"
            and fact.value.value
            and not fact.contradicts_ids
            and version.id in fact.depends_on_ids
            and any(
                (ref.source_id, ref.document_id, ref.page_id)
                == (version.source_id, version.document_id, version.page_id)
                for ref in fact.source_refs
            )
        ):
            result[fact.subject_id].add(fact.value.value)
    return dict(result)


def same_record(scopes, mids):
    groups = [scopes.get(mid, set()) for mid in mids]
    return bool(groups) and all(len(group) == 1 and group == groups[0] for group in groups)


def text_units(dataset, version, locations):
    """Existing clause units plus at most three continued lines in an explicit record."""
    spans = {unit.span() for unit in re.finditer(r"[^.;!?\n]+(?:[.;!?]|$)", version.text)}
    scopes = memberships(dataset, version)
    if scopes:
        for section in re.finditer(r"[^.;!?]+", version.text):
            lines = list(re.finditer(r"[^\r\n]+", section.group()))
            for i in range(len(lines)):
                for count in (2, 3):
                    window = lines[i : i + count]
                    if len(window) != count:
                        continue
                    start, end = (
                        section.start() + window[0].start(),
                        section.start() + window[-1].end(),
                    )
                    quote = version.text[start:end]
                    if len(quote) > 800 or re.search(r"\n\s*\n", quote):
                        continue
                    mids = [mid for a, b, mid in locations if start <= a and b <= end]
                    if len(mids) >= 2 and same_record(scopes, mids):
                        spans.add((start, end))
    return sorted(spans)
