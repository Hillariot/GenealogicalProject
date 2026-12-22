"""Bounded publication groups over globally verified and scored evidence.

The original text, confirmed links and family conflict graph are evaluated together.
Only publication is partitioned. This avoids changing the meaning of a clause or
losing an edge at an arbitrary participant/page boundary.
"""

from collections import defaultdict

from .family import participant_key
from .inference_models import InferenceResult


class RelationshipBatchLimit(ValueError):
    def __init__(self, reason, actual, limit):
        self.reason, self.actual, self.limit = reason, actual, limit
        super().__init__(f"{reason}: {actual} > {limit}")


def publication_batches(
    result: InferenceResult, *, participants=100, hypotheses=500, evidence=1500
):
    """Keep connected families together when possible, retain full pair evidence."""
    if result.truncated:
        raise ValueError("A truncated global analysis cannot be published as complete")
    parents = {}

    def root(key):
        while parents.setdefault(key, key) != key:
            parents[key] = parents[parents[key]]
            key = parents[key]
        return key

    def endpoints(proposal):
        return participant_key(proposal.subject), participant_key(proposal.object)

    for proposal in result.proposals:
        a, b = map(root, endpoints(proposal))
        if a != b:
            parents[max(a, b)] = min(a, b)
    families = defaultdict(list)
    for proposal in result.proposals:
        families[root(endpoints(proposal)[0])].append(proposal)
    items = {e.id: e for e in result.evidence}
    batches = []
    current, covered, mids = [], set(), set()

    def flush():
        nonlocal current, covered, mids
        if current or covered:
            batches.append((tuple(current), set(covered)))
            current, covered, mids = [], set(), set()

    for _, family in sorted(families.items()):
        family_mids = {mid for p in family for mid in endpoints(p)}
        family_evidence = {eid for p in family for eid in p.evidence_ids}
        if (
            len(mids | family_mids) > participants
            or len(current) + len(family) > hypotheses
            or len(covered | family_evidence) > evidence
        ):
            flush()
        for proposal in sorted(family, key=lambda p: p.id):
            refs = set(proposal.evidence_ids)
            pair = set(endpoints(proposal))
            if len(refs) > evidence:
                raise RelationshipBatchLimit("pair_evidence", len(refs), evidence)
            if (
                len(mids | pair) > participants
                or len(current) >= hypotheses
                or len(covered | refs) > evidence
            ):
                flush()
            current.append(proposal)
            covered.update(refs)
            mids.update(pair)
    # Keep unresolved and otherwise unused evidence in bounded audit-only groups.
    assigned = {eid for _, ids in batches for eid in ids} | covered
    for eid in sorted(items.keys() - assigned):
        if len(covered) >= evidence:
            flush()
        covered.add(eid)
    flush()
    if not batches:
        batches.append(((), set()))

    # Each child retains the original context fingerprint and evidence IDs. Conflict
    # factors and citations computed globally are never recalculated on a subset.
    outputs = []
    for proposals, ids in batches:
        proposal_ids = {p.id for p in proposals}
        dependencies = {d for p in proposals for d in p.dependency_ids}
        proofs = tuple(items[eid] for eid in sorted(ids))
        outputs.append(
            result.model_copy(
                update={
                    "proposals": proposals,
                    "evidence": proofs,
                    "unresolved": tuple(e for e in proofs if not e.can_propose),
                    "conflicts": tuple(
                        c
                        for c in result.conflicts
                        if set(c.proposal_ids) & (proposal_ids | dependencies)
                    ),
                }
            )
        )
    return tuple(outputs)
