"""Dependency closure and scoped C-02 reanalysis; no persistence or scheduling."""

from collections import defaultdict, deque
from typing import Literal

from pydantic import Field

from ..models import Digest, Model
from ..relationships import (
    InferenceConfig,
    InferenceResult,
    RelationshipContext,
    infer_relationships,
)
from ..relationships.inference_models import INFERENCE_VERSION
from ..relationships.models import digest
from .adapters import from_proposal
from .builder import build_graph, dataset_fingerprint
from .models import GraphInput, GraphRelation, GraphSnapshot


class UpdateLimits(Model):
    max_documents: int = Field(default=1000, ge=1)
    max_relations: int = Field(default=20000, ge=1)


class DependencyPlan(Model):
    previous_snapshot_id: Digest
    target_fingerprint: Digest
    changed_ids: tuple[str, ...]
    affected_relation_ids: tuple[str, ...]
    document_ids: tuple[str, ...]
    diagnostics: tuple[str, ...] = ()
    blocked: bool = False
    action: Literal["none", "reanalyze_scope", "resolve_source_conflict"] = "none"


class GraphDifference(Model):
    added_nodes: tuple[str, ...]
    removed_nodes: tuple[str, ...]
    changed_nodes: tuple[str, ...]
    added_edges: tuple[str, ...]
    removed_edges: tuple[str, ...]
    changed_edges: tuple[str, ...]


class GraphUpdate(Model):
    previous: GraphSnapshot
    snapshot: GraphSnapshot
    plan: DependencyPlan
    difference: GraphDifference
    inference_results: tuple[InferenceResult, ...] = ()
    automatic_candidates: tuple[GraphRelation, ...] = ()
    applied: bool
    diagnostics: tuple[str, ...] = ()


def source_basis(data: GraphInput, config: InferenceConfig) -> str:
    # Exclude generated proposals/source_revision to prevent self-triggered loops.
    reviewed = sorted(
        (
            r.model_dump(mode="json")
            for r in data.relations
            if r.status != "proposed" or r.origin == "manual"
        ),
        key=lambda r: r["relation_id"],
    )
    return digest(
        [
            sorted(dataset_fingerprint(d) for d in data.datasets),
            sorted(
                (d.model_dump(mode="json") for d in data.identities), key=lambda d: d["proposal_id"]
            ),
            reviewed,
            config.model_dump(mode="json"),
            INFERENCE_VERSION,
        ]
    )


def snapshot_input(snapshot: GraphSnapshot) -> GraphInput:
    return GraphInput(
        datasets=snapshot.sources,
        identities=snapshot.identities,
        relations=tuple(a for e in snapshot.edges for a in e.assertions),
        evidence=snapshot.evidence,
        diagnostics=snapshot.diagnostics,
        source_revision=snapshot.source_revision,
    )


def dependency_ids(value):
    """Read actual C-02 proposal/factor/dependency manifests recursively."""
    found = set()
    if isinstance(value, dict):
        for key, item in value.items():
            if key in {
                "dependency_ids",
                "depends_on_ids",
                "evidence_ids",
                "input_version_ids",
                "mention_ids",
                "fact_ids",
            } and isinstance(item, (list, tuple)):
                found.update(v for v in item if isinstance(v, str))
            elif key in {
                "context_sha256",
                "input_fingerprint",
                "fingerprint",
                "extraction_version_id",
                "input_version_id",
                "page_id",
                "document_id",
                "source_id",
            } and isinstance(item, str):
                found.add(item)
            found.update(dependency_ids(item))
    elif isinstance(value, (tuple, list)):
        for item in value:
            found.update(dependency_ids(item))
    return found


def dependency_index(snapshot: GraphSnapshot) -> dict[str, tuple[str, ...]]:
    index = defaultdict(set)
    for edge in snapshot.edges:
        for relation in edge.assertions:
            deps = dependency_ids(relation.model_dump(mode="json"))
            deps.update(
                (
                    relation.subject_id,
                    relation.object_id,
                    relation.relation_id,
                    relation.revision_id,
                )
            )
            for ref in relation.source_refs:
                deps.update((ref.source_id, ref.document_id, ref.page_id, ref.input_version_id))
            for dep in deps:
                index[dep].add(relation.relation_id)
    return {k: tuple(sorted(v)) for k, v in sorted(index.items())}


def _entities(data):
    result = {}
    owners = defaultdict(set)
    for ds in data.datasets:
        docs = {v.document_id for v in ds.inputs}
        for entity in (*ds.inputs, *ds.mentions, *ds.facts, *ds.identities):
            value = entity.model_dump(mode="json")
            if entity.id in result and result[entity.id] != value:
                raise ValueError("Conflicting source entity IDs")
            result[entity.id] = value
            owners[entity.id].update(docs)
        for v in ds.inputs:
            # Page key detects replacement versions, extraction/structured/metadata changes.
            result["page:" + v.page_id] = dataset_fingerprint(ds)
            owners["page:" + v.page_id].update(docs)
            for key in (v.document_id, v.page_id, v.source_id, ds.extraction_version_id):
                if key:
                    owners[key].update(docs)
    mention_fingerprints = {}
    for dataset in data.datasets:
        fingerprint = dataset_fingerprint(dataset)
        mention_fingerprints.update((m.id, fingerprint) for m in dataset.mentions)
    for decision in data.identities:
        expected = {mention_fingerprints.get(mid) for mid in (decision.left, decision.right)}
        supported = (
            decision.current
            and None not in expected
            and set(decision.input_fingerprints) == expected
        )
        result["identity:" + decision.proposal_id] = {
            "decision": decision.model_dump(mode="json"),
            "supported": supported,
        }
        owners["identity:" + decision.proposal_id].update(
            owners[decision.left] | owners[decision.right]
        )
    for r in data.relations:
        if r.status != "proposed" or r.origin == "manual":
            result[r.relation_id] = r.model_dump(mode="json")
            owners[r.relation_id].update(owners[r.subject_id] | owners[r.object_id])
    return result, owners


def plan_update(
    previous: GraphSnapshot,
    latest: GraphInput,
    *,
    config: InferenceConfig | None = None,
    limits: UpdateLimits | None = None,
    expected_snapshot_id: str | None = None,
) -> DependencyPlan:
    if expected_snapshot_id is not None and expected_snapshot_id != previous.snapshot_id:
        raise ValueError("Stale previous graph snapshot")
    config = config or InferenceConfig()
    limits = limits or UpdateLimits()
    latest = GraphInput.model_validate(latest.model_dump(mode="json"))
    before = snapshot_input(previous)
    basis = source_basis(latest, config)
    if previous.update_basis == basis:
        return DependencyPlan(
            previous_snapshot_id=previous.snapshot_id,
            target_fingerprint=basis,
            changed_ids=(),
            affected_relation_ids=(),
            document_ids=(),
        )
    old_versions = {v.id: v for ds in previous.sources for v in ds.inputs}
    if any(
        v.id in old_versions and old_versions[v.id] != v
        for ds in latest.datasets
        for v in ds.inputs
    ):
        raise ValueError("Immutable source version conflict: publish a new input version")
    old, oldowners = _entities(before)
    new, newowners = _entities(latest)
    changed = {k for k in old.keys() | new.keys() if old.get(k) != new.get(k)}
    docs = set().union(*(oldowners[k] | newowners[k] for k in changed)) if changed else set()
    if not changed and previous.update_basis is not None and previous.update_basis != basis:
        changed.add("inference_configuration")
        docs.update(v.document_id for ds in latest.datasets for v in ds.inputs)
    # Include explicit changed entity IDs and their fact dependency descendants.
    pending = set(changed)
    facts = [f for d in (*previous.sources, *latest.datasets) for f in d.facts]
    while True:
        more = {f.id for f in facts if set(f.depends_on_ids) & pending} - pending
        if not more:
            break
        pending.update(more)
    index = dependency_index(previous)
    affected = set()
    while True:
        more = {r for dep in pending for r in index.get(dep, ())} - affected
        if not more:
            break
        affected.update(more)
        pending.update(more)
    previous_relations = {r.relation_id: r for r in before.relations}
    latest_relations = {r.relation_id: r for r in latest.relations}
    for r in before.relations:
        if any(ref.document_id in docs for ref in r.source_refs):
            affected.add(r.relation_id)
    frontier = deque(sorted(pending | affected))
    visited = set(frontier)
    while frontier:
        for relation_id in index.get(frontier.popleft(), ()):
            affected.add(relation_id)
            if relation_id not in visited:
                visited.add(relation_id)
                frontier.append(relation_id)
    diagnostics = []
    # New/rejected reviewed parents and identities can join/split family branches.
    identity_groups = [
        group for ds in (*previous.sources, *latest.datasets) for group in ds.identities
    ]
    changed_identity_ids = {group.id for group in identity_groups} & changed
    expanded = bool(changed_identity_ids) or any(
        k.startswith("identity:") or k in previous_relations or k in latest_relations
        for k in changed
    )
    if expanded:
        mids = {
            m
            for r in (*before.relations, *latest.relations)
            if r.relation_id in changed or r.relation_id in affected
            for m in (r.subject_id, r.object_id)
        }
        for d in (*before.identities, *latest.identities):
            if "identity:" + d.proposal_id in changed:
                mids.update((d.left, d.right))
        people = defaultdict(set)
        for group in identity_groups:
            people[group.person_id].update(group.mention_ids)
        for group in identity_groups:
            if group.id in changed_identity_ids:
                mids.update(people[group.person_id])
        neighbors = defaultdict(set)
        for relation in (*before.relations, *latest.relations):
            neighbors[relation.subject_id].add(relation.object_id)
            neighbors[relation.object_id].add(relation.subject_id)
        for group in [*people.values(), *(set(node.mention_ids) for node in previous.nodes)]:
            ordered = sorted(group)
            if ordered:
                for member in ordered[1:]:
                    neighbors[ordered[0]].add(member)
                    neighbors[member].add(ordered[0])
        frontier = deque(sorted(mids))
        while frontier:
            fresh = neighbors[frontier.popleft()] - mids
            mids.update(fresh)
            frontier.extend(sorted(fresh))
        for mid in mids:
            docs.update(oldowners[mid] | newowners[mid])
        affected.update(
            r.relation_id for r in before.relations if {r.subject_id, r.object_id} & mids
        )
        diagnostics.append(
            "FAMILY_SCOPE_EXPANDED: identity/review affects connected family branches"
        )
    for rid in affected:
        r = previous_relations[rid]
        docs.update(oldowners[r.subject_id] | oldowners[r.object_id])
        docs.update(ref.document_id for ref in r.source_refs)
    blocked = len(docs) > limits.max_documents or len(affected) > limits.max_relations
    if blocked:
        diagnostics.append("UPDATE_SCOPE_LIMIT: no partial reanalysis applied")
    stale = any(
        d.input_status == "stale"
        for d in latest.datasets
        if {v.document_id for v in d.inputs} & docs
    )
    if stale:
        blocked = True
        diagnostics.append("SOURCE_STALE: obtain current OCR/extraction/structured context")
    return DependencyPlan(
        previous_snapshot_id=previous.snapshot_id,
        target_fingerprint=basis,
        changed_ids=tuple(sorted(pending)),
        affected_relation_ids=tuple(sorted(affected)),
        document_ids=tuple(sorted(docs)),
        diagnostics=tuple(diagnostics),
        blocked=blocked,
        action="resolve_source_conflict" if blocked else "reanalyze_scope" if changed else "none",
    )


def compare_graphs(previous: GraphSnapshot, current: GraphSnapshot) -> GraphDifference:
    def changes(old, new):
        a = {v.key: v for v in old}
        b = {v.key: v for v in new}
        return (
            tuple(sorted(b.keys() - a.keys())),
            tuple(sorted(a.keys() - b.keys())),
            tuple(sorted(k for k in a.keys() & b.keys() if a[k] != b[k])),
        )

    an, rn, cn = changes(previous.nodes, current.nodes)
    ae, re, ce = changes(previous.edges, current.edges)
    return GraphDifference(
        added_nodes=an,
        removed_nodes=rn,
        changed_nodes=cn,
        added_edges=ae,
        removed_edges=re,
        changed_edges=ce,
    )


def _anchor(r):
    a, b = r.subject_id, r.object_id
    if r.relationship.kind in {"spouse", "sibling"}:
        a, b = sorted((a, b))
    return a, b, r.relationship.kind, r.relationship.event_id


def reassess(
    previous: GraphSnapshot,
    latest: GraphInput,
    contexts: tuple[RelationshipContext, ...],
    *,
    config: InferenceConfig | None = None,
    plan: DependencyPlan | None = None,
    limits: UpdateLimits | None = None,
) -> GraphUpdate:
    """Contexts are authoritative current C-02 inputs scoped to plan.document_ids.

    Caller supplies real ConfirmedKinship decisions; none are fabricated from IDs.
    Contexts may merge pages like Backend does; generated refs are rehydrated below.
    """
    config = config or InferenceConfig()
    actual = plan_update(previous, latest, config=config, limits=limits)
    if plan is not None and plan != actual:
        raise ValueError("Stale or incompatible dependency plan")
    plan = actual
    unchanged = compare_graphs(previous, previous)
    if plan.blocked or plan.action == "none":
        return GraphUpdate(
            previous=previous,
            snapshot=previous,
            plan=plan,
            difference=unchanged,
            applied=False,
            diagnostics=plan.diagnostics,
        )
    scoped = [
        d for d in latest.datasets if {v.document_id for v in d.inputs} & set(plan.document_ids)
    ]
    if not contexts and scoped:
        return GraphUpdate(
            previous=previous,
            snapshot=previous,
            plan=plan,
            difference=unchanged,
            applied=False,
            diagnostics=(*plan.diagnostics, "CONTEXT_REQUIRED: reanalyze_scope action for caller"),
        )
    inputs = {v.id: v for d in scoped for v in d.inputs}
    mentions = {m.id: m for d in scoped for m in d.mentions}
    facts = {f.id: f for d in scoped for f in d.facts}
    identities = {group.id: group for dataset in scoped for group in dataset.identities}
    old_relations = {r.relation_id: r for e in previous.edges for r in e.assertions}
    old_pages = {v.page_id: dataset_fingerprint(ds) for ds in previous.sources for v in ds.inputs}
    changed_docs = {
        v.document_id
        for ds in latest.datasets
        for v in ds.inputs
        if old_pages.get(v.page_id) != dataset_fingerprint(ds)
    }
    fresh_relations = []
    current_mentions = {m.id for ds in latest.datasets for m in ds.mentions}
    for relation in latest.relations:
        if not {relation.subject_id, relation.object_id} <= current_mentions:
            if relation.relation_id not in old_relations:
                raise ValueError("New relation refers to missing mention")
            # A source deletion may reach the caller before its old relation rows
            # disappear. Their historical evidence remains in previous, not as a
            # dangling edge in the new source snapshot.
            continue
        if old_relations.get(relation.relation_id) == relation and any(
            ref.document_id in changed_docs for ref in relation.source_refs
        ):
            relation = relation.model_copy(update={"current": False})
        fresh_relations.append(relation)
    effective_relations = {
        r.relation_id: r
        for e in build_graph(
            GraphInput(**{**latest.model_dump(), "relations": tuple(fresh_relations)}),
            previous.config,
        ).edges
        for r in e.assertions
    }
    covered = set()
    covered_links = set()
    results = []
    candidates = []
    for supplied in contexts:
        ctx = RelationshipContext.model_validate(supplied.model_dump())
        if not ctx.dataset.inputs or covered & {v.id for v in ctx.dataset.inputs}:
            raise ValueError("Empty or overlapping inference contexts")
        if not {v.document_id for v in ctx.dataset.inputs} <= set(plan.document_ids):
            raise ValueError("Inference context exceeds planned scope")
        if (
            any(inputs.get(v.id) != v for v in ctx.dataset.inputs)
            or any(mentions.get(m.id) != m for m in ctx.dataset.mentions)
            or any(facts.get(f.id) != f for f in ctx.dataset.facts)
        ):
            raise ValueError("Inference context differs from current source versions")
        if {m.id for m in ctx.dataset.mentions} != {
            m.id
            for m in mentions.values()
            if set(m.input_version_ids) & {v.id for v in ctx.dataset.inputs}
        }:
            raise ValueError("Incomplete inference mention context")
        if {f.id for f in ctx.dataset.facts} != {
            f.id for f in facts.values() if f.subject_id in {m.id for m in ctx.dataset.mentions}
        }:
            raise ValueError("Incomplete inference fact context")
        context_mids = {m.id for m in ctx.dataset.mentions}
        if ctx.dataset.input_status != "available":
            raise ValueError("Stale inference source context")
        wanted_identities = {
            key: group
            for key, group in identities.items()
            if set(group.mention_ids) <= context_mids
        }
        if {group.id: group for group in ctx.dataset.identities} != wanted_identities:
            raise ValueError("Inference identities differ from current source decisions")
        if ctx.dataset.extraction_version_id is not None and len(ctx.dataset.inputs) == 1:
            owner = next(
                dataset
                for dataset in scoped
                if ctx.dataset.inputs[0].id in {v.id for v in dataset.inputs}
            )
            if (
                ctx.dataset.extraction_version_id,
                ctx.dataset.artifact_sha256,
                ctx.dataset.source_snapshot,
            ) != (owner.extraction_version_id, owner.artifact_sha256, owner.source_snapshot):
                raise ValueError("Inference extraction differs from current source version")
        eligible = {
            r.relation_id: r
            for r in effective_relations.values()
            if r.status == "confirmed" and r.current and {r.subject_id, r.object_id} <= context_mids
        }
        if {link.id for link in ctx.confirmed_links} != eligible.keys():
            raise ValueError("Current reviewed kinship context is incomplete or obsolete")
        for link in ctx.confirmed_links:
            relation = eligible[link.id]
            if (link.subject_id, link.object_id, link.relationship) != (
                relation.subject_id,
                relation.object_id,
                relation.relationship,
            ):
                raise ValueError("Reviewed kinship semantics differ from current decision")
        covered.update(v.id for v in ctx.dataset.inputs)
        covered_links.update(link.id for link in ctx.confirmed_links)
        result = infer_relationships(ctx, config)
        results.append(result)
        if result.truncated:
            return GraphUpdate(
                previous=previous,
                snapshot=previous,
                plan=plan,
                difference=unchanged,
                inference_results=tuple(results),
                applied=False,
                diagnostics=(*plan.diagnostics, *result.truncation_reasons),
            )
        for proposal in result.proposals:
            relation = from_proposal(
                proposal,
                revision_id="local-c02:"
                + digest(
                    [
                        result.context_sha256,
                        result.algorithm_version,
                        result.config_sha256,
                        proposal.model_dump(mode="json"),
                    ]
                ),
            )
            refs = []
            for ref in relation.source_refs:
                owner = next(d for d in scoped if ref.input_version_id in {v.id for v in d.inputs})
                source = owner.source_snapshot
                if source and source.get("id") != ref.source_id:
                    source = None
                refs.append(
                    ref.model_copy(
                        update=dict(
                            extraction_version_id=owner.extraction_version_id,
                            artifact_sha256=owner.artifact_sha256,
                            source_snapshot_sha256=digest(source) if source else None,
                            archive_description=source.get("archive_description")
                            if source
                            else None,
                            source_url=source.get("url") if source else None,
                        )
                    )
                )
            candidates.append(relation.model_copy(update={"source_refs": tuple(refs)}))
    required_links = {
        r.relation_id
        for r in effective_relations.values()
        if r.status == "confirmed" and r.current and {r.subject_id, r.object_id} <= mentions.keys()
    }
    if covered_links != required_links:
        raise ValueError("Reviewed relations across contexts require a combined C-02 context")
    if covered != inputs.keys():
        raise ValueError("Incomplete inference input context")
    old_relations = {r.relation_id: r for e in previous.edges for r in e.assertions}
    # Latest trusted reviewed state wins over the old decision, never overlaid by inference.
    retained = {
        rid: relation
        for rid, relation in {**old_relations, **effective_relations}.items()
        if {relation.subject_id, relation.object_id} <= current_mentions
    }
    for rid in plan.affected_relation_ids:
        if rid in retained and retained[rid].status == "proposed":
            retained[rid] = retained[rid].model_copy(update={"current": False})
    reviewed = {
        _anchor(r): r for r in retained.values() if r.status != "proposed" or r.origin == "manual"
    }
    for r in candidates:
        if _anchor(r) in reviewed:
            continue
        retained[r.relation_id] = r
    snapshot = build_graph(
        GraphInput(
            **{**latest.model_dump(), "relations": tuple(retained[k] for k in sorted(retained))}
        ),
        previous.config,
    )
    snapshot = snapshot.model_copy(
        update={
            "previous_snapshot_id": previous.snapshot_id,
            "update_basis": plan.target_fingerprint,
            "snapshot_id": digest(
                [snapshot.snapshot_id, previous.snapshot_id, plan.target_fingerprint]
            ),
        }
    )
    return GraphUpdate(
        previous=previous,
        snapshot=snapshot,
        plan=plan,
        difference=compare_graphs(previous, snapshot),
        inference_results=tuple(results),
        automatic_candidates=tuple(candidates),
        applied=True,
        diagnostics=plan.diagnostics,
    )
