"""Conservative document-local equivalence of independently grounded mentions."""

import re
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass, field

from genealogy_extraction.core import identifier
from genealogy_extraction.evidence_values import name_key
from genealogy_extraction.semantic_contract import SemanticResponse
from genealogy_extraction.semantic_grounding import (
    DENIAL,
    NAMESAKE,
    PARAGRAPHS,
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

SAME = re.compile(r"\b(?:тот же|та же|ранее упомянут(?:ый|ая))\s+$", re.I)


def family_continuation(ground, spans, born):
    """A dated child followed by an explicitly linked family record.

    Check the ordinal among children of the stated sex, or an explicit
    cross-reference and a second dated occurrence. Require a later named
    pair to recur in a parental declaration in the same record.
    """
    if len(spans) < 3 or not born:
        return False
    text = ground.text
    first, second, last = spans[0][0], spans[1][0], spans[-1][0]
    records = list(paragraphs(text, first, last))
    if len(records) < 2:
        return False
    lo, _ = records[-1]
    if not lo <= second < last or DISTINCTION.search(text, first, last):
        return False
    intro = text[lo:second].casefold()
    ordinal = re.search(
        r"\bсемь[яиею]\s+(старшего|первого|второго|третьего|старшей|первой|второй|третьей) (сына|дочери)\b",
        intro,
    )
    if ordinal:
        if DENIAL.search(intro) or UNCERTAINTY.search(intro):
            return False
        gender = "родившийся" if ordinal[2] == "сына" else "родившаяся"
        start = text.rfind("\n", 0, first) + 1
        prefix = text[start:first].casefold()
        lists = list(re.finditer(r"\b(?:дети|детей|ребенка|сыновья|дочери)\s*[:—–-]", prefix))
        order = 2 if ordinal[1].startswith("втор") else 3 if ordinal[1].startswith("трет") else 1
        if (
            bool(lists)
            and prefix[lists[-1].end() :].count(gender) == order - 1
            and text[spans[0][1] :].lstrip(", ").casefold().startswith(gender)
        ):
            return "ordered_child_record"
        return False
    between = text[records[0][1] : lo]
    for paragraph in PARAGRAPHS.split(between):
        affirmed = " ".join(
            paragraph[a:b]
            for a, b in sentences(paragraph, 0, len(paragraph))
            if not DENIAL.search(paragraph, a, b) and not UNCERTAINTY.search(paragraph, a, b)
        )
        if re.search(
            r"\b(?:детям|дети|лицам|людям|участникам|лица|люди)\b[^.]*\b(?:предыдущ\w+|ранее|выше)\b",
            affirmed,
            re.I,
        ) and re.search(
            r"\b(?:повтор\w+|приведен\w+|указан\w+)\b[^.]*\bдат\w* рождения\b", affirmed, re.I
        ):
            return "dated_cross_reference"
    return False


def local_identity(response, ground):
    """Propose disjoint unions from one source anchor or an explicit source alias.

    Dates/places can veto a union, never authorize one. Keep the original wire
    data in the checkpoint so replay must derive the same mappings from scratch.
    """
    groups = defaultdict(list)
    for code, name, *_ in response.people:
        groups[name_key(name)].append(code)
    proposals = []
    for name, ids in groups.items():
        if len(name.split()) < 2 or "." in name:
            continue
        if len(ids) > 1:
            proposals.append((min(ids), ids, "shared_source_anchor"))
        elif len(ground.explicit_aliases[ids[0]]) == 1:
            alias = " ".join(next(iter(ground.explicit_aliases[ids[0]])))
            if alias != name and len(groups.get(alias, ())) == 1:
                proposals.append((ids[0], ids + groups[alias], "explicit_surname_alias"))

    owners = defaultdict(int)
    for _, ids, _ in proposals:
        for code in ids:
            owners[code] += 1
    mapping = {}
    for root, ids, reason in proposals:
        people = [ground.people[i] for i in ids]
        parents = [{parent for child, parent in response.parents if child == i} for i in ids]
        if (
            any(owners[i] != 1 for i in ids)
            or len(set().union(*parents)) > 2
            or len({p.born for p in people if p.born}) > 1
            or len({place_key(p.place) for p in people if p.place}) > 1
            or any(a in ids and b in ids for a, b, *_ in response.parents + response.marriages)
        ):
            continue
        spans = sorted(ground.complete_spans[root])
        if len(ids) > 1 and any(str(code) in response.anchors for code in ids):
            if not all(str(code) in response.anchors for code in ids):
                continue
            spans = sorted(set().union(*(ground.complete_spans[code] for code in ids)))
            if len(spans) < len(ids):
                continue
        if not spans:
            continue
        if reason == "explicit_surname_alias":
            other = ground.complete_spans[ids[1]]
            if len(spans) != 1 or len(other) > 1 or any(start <= spans[0][0] for start, _ in other):
                continue
            spans.extend(sorted(other))
        elif len(spans) > 1:
            if all(SAME.search(ground.text[max(0, a - 90) : a]) for a, _ in spans[1:]):
                reason = "explicit_same_person"
            else:
                reason = family_continuation(
                    ground, spans, next((p.born for p in people if p.born), None)
                )
                if not reason:
                    continue
        # Do not treat a second record, an editorial distinction, a denial
        # or a hypothetical mention as evidence of equivalence.
        a, b = spans[0][0], spans[-1][1]
        left = ground.text.rfind("\n", 0, a) + 1
        right = ground.text.find("\n", b)
        right = right if right >= 0 else len(ground.text)
        context = ground.text[left:right]
        if (
            (
                reason not in {"ordered_child_record", "dated_cross_reference"}
                and PARAGRAPHS.search(ground.text, a, b)
            )
            or DISTINCTION.search(context)
            or any(NAMESAKE.search(ground.text[max(0, x - 90) : x]) for x, _ in spans)
            or any(
                (DENIAL.search(ground.text, lo, hi) or UNCERTAINTY.search(ground.text, lo, hi))
                and any(lo <= x < hi for x, _ in spans)
                for lo, hi in sentences(ground.text, left, right)
            )
        ):
            continue
        for code in sorted(ids):
            if code != root:
                mapping[code] = root
                ground.merges.append(
                    dict(
                        subject=code, canonical=root, reason=reason, spans=[list(s) for s in spans]
                    )
                )
    if not mapping:
        return response

    rows = {r[0]: r.copy() for r in response.people if r[0] not in mapping}
    for code, _, born, place in response.people:
        if code in mapping:
            row = rows[mapping[code]]
            row[2] = row[2] or born
            row[3] = row[3] or place

    def remap(code):
        return mapping.get(code, code)

    return SemanticResponse(
        anchors={
            k: v
            for k, v in response.anchors.items()
            if int(k) in rows and int(k) not in mapping.values()
        },
        people=list(rows.values()),
        parents=[[remap(a), remap(b)] for a, b in response.parents],
        marriages=[[remap(a), remap(b), date] for a, b, date in response.marriages],
        surname_changes=[[remap(a), value] for a, value in response.surname_changes],
    )


def supported_unions(ground, merges):
    for merge in merges:
        root = merge["canonical"]
        if root not in ground.anchors:
            return False
        if (
            len(ground.cores[root]) > 2
            or len(ground.birth_occurrences[root]) > 1
            or len(
                {place_key(v) for i, k, _, v in ground.proofs if i == root and k == "birth_place"}
            )
            > 1
        ):
            return False
        if merge["reason"] not in {"ordered_child_record", "dated_cross_reference"}:
            continue
        first, second, *rest = (s[0] for s in merge["spans"])
        last = rest[-1]
        dates = ground.proofs.get((root, "birth_date", None, ground.people[root].born), ())
        if not any(p.start <= first < p.end for p in dates) or not ground.cores[root]:
            return False
        if len(ground.birth_occurrences[root]) != 1 or len(ground.cores[root]) > 2:
            return False
        if merge["reason"] == "dated_cross_reference" and not any(
            p.start <= second < p.end for p in dates
        ):
            return False
        spouses = {
            b if a == root else a
            for (a, kind, b, _), proofs in ground.proofs.items()
            if kind == "spouse"
            and root in (a, b)
            and any(p.start <= second < p.end for p in proofs)
        }
        if len(spouses) != 1 or not any(
            {root, *spouses} == parents
            and any(p.start <= last < p.end for p in ground.proofs[child, "parent", root, None])
            for child, parents in ground.cores.items()
        ):
            return False
    return True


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
    contextual: bool = False
    distinct: bool = False
    same: bool = False


def reconcile(request, bounds, mentions, facts, states=()):
    """Use only the affirmed local projections. Never cluster rows by model IDs."""
    if len(bounds) < 2:
        return {}
    distinct = distinctions(request.text, mentions)
    intervals = sorted(bounds)
    starts = [a for a, _ in intervals]
    contextual = {
        state.source_start + a
        for state in states
        if state
        for a, _ in state.candidates.get("anchors", {}).values()
    }
    profiles = defaultdict(Profile)
    groups = defaultdict(list)
    for mid, (mention, span) in sorted(mentions.items(), key=lambda item: item[1][1].start):
        key = name_key(mention.name.value)
        if len(key.split()) < 2:
            continue
        p = profiles[mid]
        p.contextual = span.start in contextual
        index = bisect_right(starts, span.start) - 1
        if index >= 0 and span.end <= intervals[index][1]:
            p.windows.add(starts[index])
        prefix = request.text[max(0, span.start - 90) : span.start]
        p.distinct = bool(mid in distinct or NAMESAKE.search(prefix))
        clause = re.split(r"[.!?\n]", prefix)[-1]
        p.same = bool(
            SAME.search(clause) and not DENIAL.search(clause) and not UNCERTAINTY.search(clause)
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
        clusters = {}
        by_date = defaultdict(set)
        by_place = defaultdict(set)
        for mid in group:
            p = profiles[mid]
            if p.distinct or p.born & blocked_dates or not p.windows:
                continue
            candidates = []
            # Each positive rule needs a shared date, shared place, or an
            # explicit two-mention cross-reference. Never infer identity from
            # the blocking key. The conflict tests below remain authoritative.
            possible = set(clusters) if p.same and len(group) == 2 else set()
            for date in p.born:
                possible.update(by_date[date])
            if len(p.parents) >= 2:
                for place in p.places:
                    possible.update(by_place[place])
            for root in possible:
                q = clusters[root]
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
                    (
                        p.born & q.born
                        and (
                            not (p.contextual or q.contextual)
                            or p.parents & q.parents
                            or p.places & q.places
                        )
                    )
                    or (p.places & q.places and len(p.parents & q.parents) == 2)
                    or (p.same and len(group) == 2)
                ):
                    candidates.append((root, q))
                    if len(candidates) > 1:
                        break
            if len(candidates) != 1:
                root = mid
                clusters[root] = p
            else:
                root, q = candidates[0]
                aliases[mid] = root
                q.contextual |= p.contextual
                q.windows.update(p.windows)
                q.parents.update(p.parents)
                q.places.update(p.places)
                q.born.update(p.born)
            for date in p.born:
                by_date[date].add(root)
            for place in p.places:
                by_place[place].add(root)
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
