"""Conservative document-local equivalence of independently grounded mentions."""

import re
from collections import defaultdict
from dataclasses import dataclass, field

from genealogy_extraction.core import identifier
from genealogy_extraction.evidence_values import name_key
from genealogy_extraction.semantic_grounding import DENIAL, NAMESAKE, UNCERTAINTY, place_key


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
    profiles = defaultdict(Profile)
    groups = defaultdict(list)
    for mid, (mention, span) in sorted(mentions.items(), key=lambda item: item[1][1].start):
        key = name_key(mention.name.value)
        if len(key.split()) < 2:
            continue
        p = profiles[mid]
        p.windows = {a for a, b in bounds if a <= span.start < span.end <= b}
        prefix = request.text[max(0, span.start - 90) : span.start]
        p.distinct = bool(
            NAMESAKE.search(prefix)
            or re.search(r"\b(?:другой человек|полный т[её]зка)[^.!?]*$", prefix, re.I)
        )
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
        clusters = []
        for mid in group:
            p = profiles[mid]
            if p.distinct or not p.windows:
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
