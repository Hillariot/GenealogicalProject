"""Conservative document-local equivalence of independently grounded mentions."""

import re
from collections import defaultdict
from dataclasses import dataclass, field

from genealogy_extraction.core import identifier
from genealogy_extraction.evidence_values import name_key
from genealogy_extraction.semantic_grounding import (
    DENIAL,
    NAMESAKE,
    UNCERTAINTY,
    paragraphs,
    place_key,
    sentences,
)

# Scope a distinction to the record it describes. A bare "другой" can
# describe a date, village or occupation, so require a person or identity cue.
DISTINCTION = re.compile(
    r"\b(?:друг(?:ой|ая|ое|ого|ому|ом|им|ую) (?:человек\w*|лиц[оау]|мужчин\w*|женщин\w*)|"
    r"разн\w* (?:люд\w*|лица|лицам)|(?:полн\w* )?т[её]зк[аиу]|однофамил(?:ец|ица)|"
    r"не (?:один и |одна и )?(?:тот|та|то)(?: же)?(?=[,.!]| (?:человек|лицо|что|кто|женщина)|$))\b",
    re.I,
)
NOTE = re.compile(
    r"^(?:(?:уточнение|примечание)\s*[:—-]\s*)?"
    r"(?:это|он[аи]?|речь|здесь|в (?:этой|данной|первой|второй|следующей) записи|"
    r"(?:обе|эти|данные) записи|(?:(?:первая|вторая|следующая|эта) )?запис[ьи]|"
    r"другой человек|другая женщина|полный т[её]зка|не (?:тот|та))\b",
    re.I,
)


def distinctions(text, mentions):
    """Look on either side of the anchor, independently of model window cuts."""
    if not DISTINCTION.search(text):
        return set()
    anchors = iter(sorted((span.start, mid) for mid, (_, span) in mentions.items()))
    current = next(anchors, None)
    distinct = set()
    previous = []
    leading_note = False
    for low, high in paragraphs(text, 0, len(text)):
        records = []
        for a, b in sentences(text, low, high):
            ids = []
            while current and current[0] < b:
                ids.append(current[1])
                current = next(anchors, None)
            records.append((text[a:b].strip(), ids))
        if leading_note and records:
            distinct.update(records[0][1])
        leading_note = False
        for i, (clause, ids) in enumerate(records):
            if not DISTINCTION.search(clause):
                continue
            if not ids and NOTE.search(clause):
                if len(records) == 1:
                    # An editorial note may occupy a paragraph of its own.
                    if previous and "следующ" not in clause.casefold():
                        distinct.update(previous)
                    else:
                        leading_note = True
                    continue
                # Match a leading note forward, a trailing note backward.
                j = i - 1 if i else i + 1
                if j < len(records):
                    clause, ids = records[j]
            distinct.update(ids)
            # Projection keeps a single anchor per person. A later sentence
            # can repeat that full name alongside a new relative.
            for _, local in records:
                for mid in local:
                    if mentions[mid][0].original_text in clause:
                        distinct.add(mid)
        previous = records[-1][1] if records else []
    return distinct


@dataclass
class Profile:
    windows: set = field(default_factory=set)
    born: set = field(default_factory=set)
    places: set = field(default_factory=set)
    parents: set = field(default_factory=set)
    distinct: bool = False
    same: bool = False


def reconcile(request, bounds, mentions, facts):
    """Use only the affirmed local projections. Never cluster rows by model IDs."""
    if len(bounds) < 2:
        return {}
    distinct = distinctions(request.text, mentions)
    profiles = defaultdict(Profile)
    groups = defaultdict(list)
    for mid, (mention, span) in sorted(mentions.items(), key=lambda item: item[1][1].start):
        key = name_key(mention.name.value)
        if len(key.split()) < 2:
            continue
        p = profiles[mid]
        p.windows = {a for a, b in bounds if a <= span.start < span.end <= b}
        prefix = request.text[max(0, span.start - 90) : span.start]
        p.distinct = bool(mid in distinct or NAMESAKE.search(prefix))
        clause = re.split(r"[.!?\n]", prefix)[-1]
        p.same = bool(
            re.search(r"\b(?:тот же|та же|ранее упомянут(?:ый|ая))\s+$", clause, re.I)
            and not DENIAL.search(clause)
            and not UNCERTAINTY.search(clause)
        )
        groups[key].append(mid)
    for fact, _ in facts.values():
        p = profiles[fact.subject_id]
        if fact.predicate == "birth_date":
            p.born.add(fact.value.value)
        elif fact.predicate == "birth_place":
            p.places.add(place_key(fact.value.value))
        elif fact.predicate == "parent":
            p.parents.add(name_key(fact.value.value))

    aliases = {}
    for group in groups.values():
        if len(group) < 2:
            continue
        # Decide conflicts before the first union. A third, unqualified
        # occurrence cannot disambiguate two people with the same birth key.
        blocked_dates = {
            date for mid in group if profiles[mid].distinct for date in profiles[mid].born
        }
        clusters = []
        for mid in group:
            p = profiles[mid]
            if p.distinct or p.born & blocked_dates or not p.windows:
                continue
            candidates = []
            for root, q in clusters:
                if (
                    p.windows & q.windows
                    or len(p.born | q.born) > 1
                    or len(p.places | q.places) > 1
                ):
                    continue
                if (
                    p.parents
                    and q.parents
                    and (len(p.parents | q.parents) > 2 or not p.parents & q.parents)
                ):
                    continue
                if (
                    (p.born & q.born)
                    or (p.places & q.places and len(p.parents & q.parents) == 2)
                    or (p.same and len(group) == 2)
                ):
                    candidates.append((root, q))
            if len(candidates) != 1:
                clusters.append((mid, p))
                continue
            root, q = candidates[0]
            aliases[mid] = root
            q.windows.update(p.windows)
            q.parents.update(p.parents)
            q.places.update(p.places)
            q.born.update(p.born)
    # Locally acyclic parent links can become cyclic when two windows are joined.
    # Withdraw the identity decisions on such paths rather than invent a pedigree.
    if aliases:
        graph = defaultdict(set)
        for fact, _ in facts.values():
            if fact.predicate == "parent":
                child, parent = fact.depends_on_ids[1:]
                graph[aliases.get(child, child)].add(aliases.get(parent, parent))
        unsafe = set()
        for root in set(aliases.values()):
            queue = list(graph[root])
            visited = set()
            while queue:
                current = queue.pop()
                if current == root:
                    unsafe.add(root)
                    break
                if current not in visited:
                    visited.add(current)
                    queue.extend(graph.get(current, ()))
        aliases = {mid: root for mid, root in aliases.items() if root not in unsafe}
    return aliases


def canonical(request, mentions, facts, aliases):
    """Re-key dependencies and spans together. Preserve repeat evidence in window reviews."""
    if not aliases:
        return mentions, facts
    people = {mid: item for mid, item in mentions.items() if mid not in aliases}
    projected = {}
    seen = set()
    for fact, span in facts.values():
        deps = [aliases.get(mid, mid) for mid in fact.depends_on_ids]
        if fact.predicate in {"birth_date", "birth_place"}:
            key = (deps[1], fact.predicate, fact.value.value)
            if key in seen:
                continue
            seen.add(key)
        if deps != fact.depends_on_ids:
            fid = identifier(request, repr((fact.id, deps)), span.start, span.end)
            fact = fact.model_copy(
                update={"id": fid, "subject_id": deps[1], "depends_on_ids": deps}
            )
            span = span.model_copy(update={"entity_id": fid})
        projected[fact.id] = (fact, span)
    return people, projected


def preserve_repeats(reviews, mentions, facts, aliases):
    result = {}
    evidence = defaultdict(list)
    for fact, proof in facts.values():
        if fact.subject_id in aliases and fact.predicate in {"birth_date", "birth_place"}:
            evidence[fact.subject_id].append((fact, proof))
    for bounds, original in reviews.items():
        review = original.model_copy(deep=True)
        for finding in review.findings:
            finding.entity_ids = [aliases.get(mid, mid) for mid in finding.entity_ids]
        a, b = bounds
        for mid in aliases:
            mention, span = mentions[mid]
            if a <= span.start < span.end <= b:
                review.mentions.append(mention)
                review.spans.append(span)
                review.accepted_ids.append(aliases[mid])
                for fact, proof in evidence[mid]:
                    if a <= proof.start < proof.end <= b:
                        review.facts.append(fact)
                        review.spans.append(proof)
        result[bounds] = review
    return result
