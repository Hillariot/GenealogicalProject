"""Deterministic non-destructive identity and relationship projection."""

from collections import defaultdict

from ..models import MatchingDataset, MentionFacts
from ..relationships.family import validate_family
from ..relationships.models import digest
from .models import VERSION, GraphConfig, GraphEdge, GraphInput, GraphNode, GraphSnapshot


def dataset_fingerprint(dataset: MatchingDataset) -> str:
    data = dataset.model_dump(mode="json")
    for key in ("inputs", "mentions", "facts", "hypotheses", "identities"):
        data[key].sort(key=lambda v: v["id"])
    data["spans"].sort(key=lambda v: (v["entity_id"], v["input_version_id"]))
    return digest(data)


def build_graph(snapshot: GraphInput, config: GraphConfig | None = None) -> GraphSnapshot:
    snapshot = GraphInput.model_validate(snapshot.model_dump(mode="json"))
    config = GraphConfig.model_validate((config or GraphConfig()).model_dump())
    datasets = tuple(
        sorted(
            (MatchingDataset.model_validate(d.model_dump()) for d in snapshot.datasets),
            key=dataset_fingerprint,
        )
    )
    canonical = []
    for dataset in datasets:
        raw = dataset.model_dump(mode="json")
        for key in ("inputs", "mentions", "facts", "hypotheses", "identities"):
            raw[key].sort(key=lambda item: item["id"])
        raw["spans"].sort(key=lambda item: (item["entity_id"], item["input_version_id"]))
        canonical.append(MatchingDataset.model_validate(raw))
    datasets = tuple(canonical)
    records, owners, versions = {}, {}, {}
    source_datasets = defaultdict(list)
    fingerprints = {dataset_fingerprint(d) for d in datasets}
    for data in datasets:
        for v in data.inputs:
            if v.id in versions and versions[v.id] != v:
                raise ValueError("Conflicting source version")
            versions[v.id] = v
            source_datasets[v.id].append(data)
        by_subject = defaultdict(list)
        for fact in data.facts:
            by_subject[fact.subject_id].append(fact)
        for mention in data.mentions:
            if mention.id in records:
                raise ValueError("Duplicate mention across source datasets")
            records[mention.id] = MentionFacts(mention=mention, facts=tuple(by_subject[mention.id]))
            owners[mention.id] = data
    decisions = sorted(snapshot.identities, key=lambda d: (d.proposal_id, d.decision_id))
    if len({d.proposal_id for d in decisions}) != len(decisions):
        raise ValueError("Provide one effective identity decision per proposal")
    relations = sorted(snapshot.relations, key=lambda r: (r.relation_id, r.revision_id))
    if len({r.relation_id for r in relations}) != len(relations):
        raise ValueError("Provide one effective relation revision per relation")
    warnings = set(snapshot.diagnostics)
    parent = {mid: mid for mid in records}

    def find(mid):
        while parent[mid] != mid:
            parent[mid] = parent[parent[mid]]
            mid = parent[mid]
        return mid

    def union(a, b):
        a, b = find(a), find(b)
        parent[max(a, b)] = min(a, b)

    valid = []
    for d in decisions:
        if not {d.left, d.right} <= records.keys():
            warnings.add("IDENTITY_MISSING_MENTION:" + d.proposal_id)
            continue
        expected = {dataset_fingerprint(owners[m]) for m in (d.left, d.right)}
        if (
            not d.current
            or set(d.input_fingerprints) != expected
            or not expected <= fingerprints
            or any(owners[m].input_status == "stale" for m in (d.left, d.right))
        ):
            warnings.add("IDENTITY_STALE:" + d.proposal_id)
            continue
        valid.append(d)
        if d.status == "confirmed":
            union(d.left, d.right)
    # Existing C-01 externally confirmed identities may name a real registry person.
    person_members = defaultdict(set)
    for data in datasets:
        if data.input_status != "stale":
            for identity in data.identities:
                person_members[identity.person_id].update(identity.mention_ids)
    member_people = defaultdict(set)
    for person_id, members in person_members.items():
        for mid in members:
            member_people[mid].add(person_id)
    for members in person_members.values():
        members = sorted(members)
        for mid in members[1:]:
            union(members[0], mid)
    groups = defaultdict(list)
    for mid in sorted(records):
        groups[find(mid)].append(mid)
    blocked = set()
    for d in valid:
        if d.status == "rejected" and find(d.left) == find(d.right):
            blocked.add(find(d.left))
            warnings.add("IDENTITY_CONFLICT:" + d.proposal_id)
    for group, members in groups.items():
        people = set().union(*(member_people[mid] for mid in members))
        if len(people) > 1:
            blocked.add(group)
            warnings.add("PERSON_ID_CONFLICT:" + group)
    # Quarantine the entire contradictory component: no arbitrary partial merge.
    components = []
    for group, members in groups.items():
        components.extend([[m] for m in members] if group in blocked else [members])
    nodes, lookup = [], {}
    for members in sorted(components):
        people = sorted(set.intersection(*(member_people[mid] for mid in members)))
        pid = people[0] if len(people) == 1 and find(members[0]) not in blocked else None
        kind = (
            "confirmed_person"
            if pid
            else "confirmed_mention_group"
            if len(members) > 1
            else "unresolved_mention"
        )
        key = (
            "person:" + pid
            if pid
            else "group:" + digest(members)
            if len(members) > 1
            else "mention:" + members[0]
        )
        for mid in members:
            lookup[mid] = key
        nodes.append(
            GraphNode(
                key=key,
                identity_kind=kind,
                mention_ids=tuple(members),
                person_id=pid,
                records=tuple(records[m] for m in members),
                uncertain=kind == "unresolved_mention"
                or any(
                    records[m].mention.name.precision != "exact"
                    or records[m].facts
                    and any(f.contradicts_ids for f in records[m].facts)
                    for m in members
                ),
                current=all(owners[m].input_status != "stale" for m in members),
                identity_decision_ids=tuple(
                    d.decision_id
                    for d in valid
                    if d.status == "confirmed" and {d.left, d.right} <= set(members)
                ),
            )
        )
    grouped = defaultdict(list)
    for relation in relations:
        if not {relation.subject_id, relation.object_id} <= records.keys():
            raise ValueError("Relation refers to missing mention")
        current = relation.current
        for ref in relation.source_refs:
            v = versions.get(ref.input_version_id)
            candidates = source_datasets.get(ref.input_version_id, ())
            compatible = v is not None and (v.source_id, v.document_id, v.page_id, v.sha256) == (
                ref.source_id,
                ref.document_id,
                ref.page_id,
                ref.text_sha256,
            )
            compatible = compatible and bool(ref.quote) and ref.quote in v.text
            if ref.start is not None:
                compatible = (
                    compatible and v is not None and v.text[ref.start : ref.end] == ref.quote
                )
            compatible = compatible and any(
                (d.extraction_version_id, d.artifact_sha256)
                == (ref.extraction_version_id, ref.artifact_sha256)
                for d in candidates
            )
            compatible = compatible and set(ref.mention_ids) <= records.keys()
            compatible = compatible and set(ref.fact_ids) <= {
                f.id for d in candidates for f in d.facts
            }
            metadata_matches = False
            for data in candidates:
                source = data.source_snapshot
                if source and source.get("id") != ref.source_id:
                    source = None
                if (ref.source_snapshot_sha256, ref.archive_description, ref.source_url) == (
                    digest(source) if source else None,
                    source.get("archive_description") if source else None,
                    source.get("url") if source else None,
                ):
                    metadata_matches = True
            compatible = compatible and metadata_matches
            if not compatible or any(d.input_status == "stale" for d in candidates):
                current = False
                warnings.add("RELATION_STALE:" + relation.relation_id)
        relation = relation.model_copy(update={"current": current})
        a, b = lookup[relation.subject_id], lookup[relation.object_id]
        if relation.relationship.kind in {"spouse", "sibling"}:
            a, b = sorted((a, b))
        grouped[(a, b, digest(relation.relationship.model_dump(mode="json")))].append(relation)
    edges = []
    for (a, b, _), assertions in sorted(grouped.items()):
        spec = assertions[0].relationship
        edges.append(
            GraphEdge(
                key="edge:" + digest([a, b, spec.model_dump(mode="json")]),
                source=a,
                target=b,
                direction={
                    "parent": "parent_to_child",
                    "adoptive_parent": "adoptive_parent_to_child",
                }.get(spec.kind, "symmetric"),
                relationship=spec,
                assertions=tuple(assertions),
            )
        )
    # Reuse C-02 validator over effective projected endpoints, without inventing decisions.
    # validate_family only reads these attributes; a minimal internal view suffices.
    from types import SimpleNamespace

    links = tuple(
        SimpleNamespace(
            id=e.key, subject_id=e.source, object_id=e.target, relationship=e.relationship
        )
        for e in edges
        if any(a.current and a.status != "rejected" for a in e.assertions)
    )
    conflicts = validate_family((), confirmed_links=links)
    for conflict in conflicts:
        warnings.add(conflict.code + ":" + ",".join(conflict.proposal_ids))
    edges = tuple(
        e.model_copy(
            update={"conflicts": tuple(c.code for c in conflicts if e.key in c.proposal_ids)}
        )
        for e in edges
    )
    payload = dict(
        algorithm_version=VERSION,
        source_revision=snapshot.source_revision,
        config=config.model_dump(mode="json"),
        nodes=[n.model_dump(mode="json") for n in sorted(nodes, key=lambda n: n.key)],
        edges=[e.model_dump(mode="json") for e in edges],
        sources=[d.model_dump(mode="json") for d in datasets],
        identities=[d.model_dump(mode="json") for d in decisions],
        evidence=sorted(snapshot.evidence, key=digest),
        diagnostics=sorted(warnings),
    )
    fingerprint = digest(
        [
            sorted(fingerprints),
            [r.model_dump(mode="json") for r in relations],
            [d.model_dump(mode="json") for d in decisions],
            snapshot.source_revision,
            sorted(snapshot.evidence, key=digest),
        ]
    )
    return GraphSnapshot(
        **payload,
        input_fingerprint=fingerprint,
        snapshot_id=digest(payload),
        input_current_flags=tuple(
            (relation.relation_id, relation.current) for relation in relations
        ),
        current=all(d.input_status != "stale" for d in datasets)
        and all(e.get("current", True) for e in snapshot.evidence)
        and all(n.current for n in nodes)
        and all(a.current for e in edges for a in e.assertions),
    )


def validate_graph(snapshot: GraphSnapshot):
    """C-02 family diagnostics for the current active projection."""
    from types import SimpleNamespace

    return validate_family(
        (),
        confirmed_links=tuple(
            SimpleNamespace(
                id=e.key, subject_id=e.source, object_id=e.target, relationship=e.relationship
            )
            for e in snapshot.projection()
        ),
    )
