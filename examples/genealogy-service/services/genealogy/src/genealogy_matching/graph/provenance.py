"""Read-only provenance projections over existing C-01/C-02 and source records."""

from typing import Literal, Protocol

from ..models import Digest, Identifier, MatchingDataset, MentionFacts, Model
from ..relationships import InferenceResult, RelationshipContext, infer_relationships
from ..relationships.models import digest
from .adapters import from_match_detail, from_relation_read
from .builder import build_graph, dataset_fingerprint
from .models import GraphInput, GraphRelation, GraphSnapshot
from .updates import dependency_ids, snapshot_input


class StoredReference(Model):
    system: Literal["C-01", "C-02", "artifact"]
    kind: str
    id: Identifier
    entity_id: Identifier | None = None
    revision_id: Identifier | None = None
    actor_id: Identifier | None = None
    fingerprint: Digest | None = None
    action: Literal["confirm", "reject"] | None = None
    payload_sha256: Digest | None = None


class NodeProvenance(Model):
    key: str
    mention_ids: tuple[Identifier, ...]
    person_id: Identifier | None
    records: tuple[MentionFacts, ...]
    sources: tuple[MatchingDataset, ...]
    decisions: tuple[StoredReference, ...]
    confirmations: tuple[dict, ...]


class AssertionProvenance(Model):
    relation: GraphRelation
    effective_revision_id: Identifier
    references: tuple[StoredReference, ...]
    evidence_type: Literal["direct", "derived", "mixed", "unspecified"]
    dependencies: tuple[str, ...]
    basis: tuple[dict, ...]
    missing_dependencies: tuple[str, ...]
    algorithm_versions: tuple[str, ...] = ()
    configuration_versions: tuple[str, ...] = ()
    positive_bases: tuple[str, ...] = ()
    negative_bases: tuple[str, ...] = ()


class EdgeProvenance(Model):
    key: str
    source: str
    target: str
    direction: str
    assertions: tuple[AssertionProvenance, ...]
    dependency_chain: tuple[str, ...]


class ProvenanceIssue(Model):
    code: str
    subject_id: str
    severity: Literal["error", "stale", "unavailable", "warning"]
    detail: str


class ProvenanceReport(Model):
    snapshot_id: Digest
    valid: bool
    current: bool | None
    scope: Literal["embedded", "authoritative"]
    issues: tuple[ProvenanceIssue, ...]
    checked_sources: int
    checked_records: int
    replay_verified: bool = False


class SourceRecord(Model):
    dataset: MatchingDataset
    current: bool


class ProvenanceReader(Protocol):
    """Authorized exact-version reads, not the search index or an implicit latest."""

    def checkpoint(self) -> str: ...

    def source(
        self, input_version_id: str, extraction_version_id: str | None
    ) -> SourceRecord | None: ...
    def record(self, reference: StoredReference) -> dict | None: ...


def _unique(refs):
    values = {r.model_dump_json(): r for r in refs}
    return tuple(values[k] for k in sorted(values))


def node_provenance(snapshot: GraphSnapshot, key: str) -> NodeProvenance:
    node = next((n for n in snapshot.nodes if n.key == key), None)
    if node is None:
        raise KeyError(key)
    mids = set(node.mention_ids)
    sources = tuple(d for d in snapshot.sources if mids & {m.id for m in d.mentions})
    refs = []
    confirmations = []
    for decision in snapshot.identities:
        if {decision.left, decision.right} & mids:
            raw = next(
                (
                    r
                    for r in decision.source_record.get("decisions", ())
                    if r["id"] == decision.decision_id
                ),
                {},
            )
            refs.append(
                StoredReference(
                    system="C-01",
                    kind="match_decision",
                    id=decision.decision_id,
                    entity_id=decision.proposal_id,
                    revision_id=decision.revision_id,
                    actor_id=raw.get("reviewer_id"),
                    action=raw.get("action")
                    or ("confirm" if decision.status == "confirmed" else "reject"),
                )
            )
            refs.append(
                StoredReference(
                    system="C-01",
                    kind="match_revision",
                    id=decision.revision_id,
                    entity_id=decision.proposal_id,
                    payload_sha256=digest(decision.source_record["comparison"])
                    if "comparison" in decision.source_record
                    else None,
                )
            )
    for ds in sources:
        for identity in ds.identities:
            if mids & set(identity.mention_ids):
                confirmations.append(identity.model_dump(mode="json"))
    return NodeProvenance(
        key=key,
        mention_ids=node.mention_ids,
        person_id=node.person_id,
        records=node.records,
        sources=sources,
        decisions=_unique(refs),
        confirmations=tuple(confirmations),
    )


def _assertion_trace(relation, known):
    external = next(
        (entry["confirmed_kinship"] for entry in relation.evidence if "confirmed_kinship" in entry),
        None,
    )
    refs = [
        StoredReference(
            system="C-02",
            kind="external_confirmation"
            if external
            else "local_computation"
            if relation.revision_id.startswith("local-c02:")
            else "relation_revision",
            id=relation.revision_id,
            entity_id=relation.relation_id,
            actor_id=external["confirmation"]["researcher_id"] if external else None,
        )
    ]
    dto_record = next(
        (
            entry["backend_relation_read"]
            for entry in relation.evidence
            if "backend_relation_read" in entry
        ),
        None,
    )
    types = set()
    basis = []
    deps = set()
    for entry in relation.evidence:
        proposal = entry.get("c02_proposal")
        dto = entry.get("backend_relation_read")
        history = entry.get("c02_records")
        if history and dto is None:
            dto = dto_record
        if proposal:
            types.update(proposal.get("evidence_types", ()))
            basis.append(proposal)
        if dto:
            basis.append(dto)
            basis.append(dto.get("result", {}))
            refs.append(
                StoredReference(
                    system="C-02",
                    kind="relation",
                    id=relation.relation_id,
                    actor_id=dto.get("author_id"),
                )
            )
            for evidence in dto.get("evidence", ()):
                types.add(evidence.get("evidence_type", "unspecified"))
            if dto.get("reviewed_revision_id"):
                refs.append(
                    StoredReference(
                        system="C-02",
                        kind="relation_revision",
                        id=dto["reviewed_revision_id"],
                        entity_id=relation.relation_id,
                    )
                )
        if history:
            version = dto.get("decision_version") if dto else None
            for decision in history["decisions"]:
                if version is None or decision["decision_version"] == version:
                    refs.append(
                        StoredReference(
                            system="C-02",
                            kind="relation_decision",
                            id=decision["id"],
                            entity_id=relation.relation_id,
                            revision_id=decision["revision_id"],
                            actor_id=decision["reviewer_id"],
                            action=decision["action"],
                        )
                    )
            for revision in history["revisions"]:
                if revision["id"] in {relation.revision_id, relation.reviewed_revision_id}:
                    refs.append(
                        StoredReference(
                            system="C-02",
                            kind="relation_revision",
                            id=revision["id"],
                            entity_id=relation.relation_id,
                            fingerprint=revision.get("fingerprint"),
                            payload_sha256=digest(revision["result"]),
                        )
                    )
                    if revision.get("run_id"):
                        refs.append(
                            StoredReference(
                                system="C-02",
                                kind="relation_run",
                                id=revision["run_id"],
                                entity_id=relation.relation_id,
                                fingerprint=dto.get("input_fingerprint")
                                if dto and revision["id"] == relation.revision_id
                                else None,
                            )
                        )
                    basis.append(
                        {"config_version": revision.get("config_version"), **revision["result"]}
                    )
            basis.append(history)
        if entry.get("confirmed_kinship"):
            basis.append(entry["confirmed_kinship"])
        deps.update(dependency_ids(entry))

    # Evidence IDs are also retained in basis; only actual declared dependencies
    # form a derivation chain, not every contextual source identifier.
    def declared(value):
        result = set()
        if isinstance(value, dict):
            result.update(value.get("dependency_ids", ()))
            result.update(value.get("depends_on_ids", ()))
            for item in value.values():
                result.update(declared(item))
        elif isinstance(value, (list, tuple)):
            for item in value:
                result.update(declared(item))
        return result

    selected = next(
        (
            revision
            for entry in relation.evidence
            for revision in entry.get("c02_records", {}).get("revisions", ())
            if revision["id"] == (relation.reviewed_revision_id or relation.revision_id)
        ),
        None,
    )
    display_bases = [
        entry["c02_proposal"] for entry in relation.evidence if "c02_proposal" in entry
    ]
    if selected:
        display_bases = [{"config_version": selected.get("config_version"), **selected["result"]}]
        types = set(selected["result"].get("evidence_types", ()))
        if not types and selected["id"] == relation.revision_id and dto_record:
            types = {e.get("evidence_type", "unspecified") for e in dto_record.get("evidence", ())}
    elif dto_record:
        if relation.reviewed_revision_id and relation.reviewed_revision_id != relation.revision_id:
            display_bases = []
            types = set()
        else:
            display_bases = [
                {"config_version": dto_record.get("config_version"), **dto_record.get("result", {})}
            ]
    deps = declared(display_bases)
    derived = "indirect" in types or any(
        f.get("code") == "SHARED_CONFIRMED_PARENT"
        for p in display_bases
        for f in p.get("factors", ())
    )
    kind = (
        "mixed"
        if derived and "direct" in types
        else "derived"
        if derived
        else "direct"
        if "direct" in types
        else "unspecified"
    )
    return AssertionProvenance(
        relation=relation,
        effective_revision_id=relation.reviewed_revision_id or relation.revision_id,
        references=_unique(refs),
        evidence_type=kind,
        dependencies=tuple(sorted(deps)),
        basis=tuple(basis),
        missing_dependencies=tuple(sorted(deps - known)),
        algorithm_versions=tuple(
            sorted({p["algorithm_version"] for p in display_bases if p.get("algorithm_version")})
        ),
        configuration_versions=tuple(
            sorted(
                {
                    str(p.get("config_sha256") or p.get("config_version"))
                    for p in display_bases
                    if p.get("config_sha256") or p.get("config_version")
                }
            )
        ),
        positive_bases=tuple(
            dict.fromkeys(reason for p in display_bases for reason in p.get("positives", ()))
        ),
        negative_bases=tuple(
            dict.fromkeys(reason for p in display_bases for reason in p.get("negatives", ()))
        ),
    )


def edge_provenance(snapshot: GraphSnapshot, key: str) -> EdgeProvenance:
    edge = next((e for e in snapshot.edges if e.key == key), None)
    if edge is None:
        raise KeyError(key)
    relations = {r.relation_id: r for e in snapshot.edges for r in e.assertions}
    known = {
        v.id for d in snapshot.sources for v in (*d.inputs, *d.mentions, *d.facts, *d.identities)
    }
    known.update(ds.extraction_version_id for ds in snapshot.sources if ds.extraction_version_id)
    known.update(
        value
        for ds in snapshot.sources
        for version in ds.inputs
        for value in (version.source_id, version.document_id, version.page_id)
    )
    known.update(relations)
    known.update(d.proposal_id for d in snapshot.identities)
    known.update(d.decision_id for d in snapshot.identities)
    chain = set()
    pending = [r.relation_id for r in edge.assertions]
    traces = {}
    while pending:
        rid = pending.pop()
        if rid in chain:
            continue
        chain.add(rid)
        trace = _assertion_trace(relations[rid], known)
        traces[rid] = trace
        pending.extend(dep for dep in trace.dependencies if dep in relations and dep not in chain)
    return EdgeProvenance(
        key=key,
        source=edge.source,
        target=edge.target,
        direction=edge.direction,
        assertions=tuple(traces[r.relation_id] for r in edge.assertions),
        dependency_chain=tuple(sorted(chain)),
    )


def from_relation_history(dto, history) -> GraphRelation:
    """Bind real RelationRead to complete existing C-02 history; no new decisions."""
    if hasattr(dto, "model_dump"):
        dto = dto.model_dump(mode="json")
    if hasattr(history, "model_dump"):
        history = history.model_dump(mode="json")
    if (
        history["offset"]
        or len(history["revisions"]) != history["revision_total"]
        or len(history["decisions"]) != history["decision_total"]
    ):
        raise ValueError("Complete relation revision/decision history required")
    revisions = {r["id"]: r for r in history["revisions"]}
    if (
        len(revisions) != len(history["revisions"])
        or len({d["id"] for d in history["decisions"]}) != len(history["decisions"])
        or len({d["decision_version"] for d in history["decisions"]}) != len(history["decisions"])
    ):
        raise ValueError("Duplicate history record IDs/versions")
    if any(d["revision_id"] not in revisions for d in history["decisions"]):
        raise ValueError("History decision refers to missing revision")
    if dto["revision_id"] not in revisions:
        raise ValueError("Current revision is absent from history")
    if dto["status"] != "proposed":
        decisions = [
            d for d in history["decisions"] if d["decision_version"] == dto["decision_version"]
        ]
        if len(decisions) != 1 or decisions[0]["revision_id"] != dto["reviewed_revision_id"]:
            raise ValueError("Reviewed decision/revision mismatch")
        if {"confirm": "confirmed", "reject": "rejected"}[decisions[0]["action"]] != dto["status"]:
            raise ValueError("Reviewed status mismatch")
        if decisions[0]["revision_id"] not in revisions:
            raise ValueError("Reviewed revision is absent from history")
        if (
            revisions[decisions[0]["revision_id"]]["result"]["relationship"]
            != dto["reviewed_relationship"]
        ):
            # Pydantic defaults are normalized by RelationshipSpec before comparison.
            from ..relationships.models import RelationshipSpec

            if RelationshipSpec.model_validate(
                revisions[decisions[0]["revision_id"]]["result"]["relationship"]
            ) != RelationshipSpec.model_validate(dto["reviewed_relationship"]):
                raise ValueError("Reviewed semantics mismatch")
    relation = from_relation_read(dto)
    selected_ids = {relation.revision_id, relation.reviewed_revision_id}
    records = {
        "revisions": [
            {k: v for k, v in row.items() if k not in {"current", "freshness"}}
            for row in history["revisions"]
            if row["id"] in selected_ids
        ],
        "decisions": [
            row
            for row in history["decisions"]
            if row["decision_version"] == dto["decision_version"]
        ],
    }
    return GraphRelation.model_validate(
        {**relation.model_dump(), "evidence": (*relation.evidence, {"c02_records": records})}
    )


def reconstruct_graph(
    datasets, *, match_details=(), relation_records=(), source_revision, config=None
):
    """Reconstruct a selected authorized checkpoint from actual stored record formats.

    relation_records are (RelationRead, complete RelationHistory) pairs. Selecting
    an as-of checkpoint and access checks belong to the Backend reader.
    """
    identities = tuple(
        value
        for detail in match_details
        if (value := from_match_detail(detail, datasets)) is not None
    )
    relations = tuple(from_relation_history(dto, history) for dto, history in relation_records)
    return build_graph(
        GraphInput(
            datasets=datasets,
            identities=identities,
            relations=relations,
            source_revision=source_revision,
        ),
        config,
    )


def verify_graph_provenance(
    snapshot: GraphSnapshot,
    *,
    reader: ProvenanceReader | None = None,
    analysis_results: tuple[InferenceResult, ...] = (),
    contexts: tuple[RelationshipContext, ...] = (),
    historical_sources: tuple[MatchingDataset, ...] = (),
) -> ProvenanceReport:
    issues = []
    checked_sources = checked_records = 0

    def issue(code, subject, severity, detail):
        issues.append(
            ProvenanceIssue(code=code, subject_id=subject, severity=severity, detail=detail)
        )

    try:
        snapshot = GraphSnapshot.model_validate(snapshot.model_dump(mode="json"))
        flags = dict(snapshot.input_current_flags)
        relation_ids = {r.relation_id for edge in snapshot.edges for r in edge.assertions}
        if snapshot.input_current_flags and (
            len(flags) != len(snapshot.input_current_flags) or flags.keys() != relation_ids
        ):
            issue(
                "INPUT_MANIFEST_MISMATCH",
                snapshot.snapshot_id,
                "error",
                "Original freshness manifest must cover each relation exactly once",
            )
        data = snapshot_input(snapshot)
        raw = tuple(
            r.model_copy(update={"current": flags.get(r.relation_id, r.current)})
            for r in data.relations
        )
        expected = build_graph(
            GraphInput(**{**data.model_dump(), "relations": raw}), snapshot.config
        )
        if expected.input_fingerprint != snapshot.input_fingerprint:
            issue(
                "INPUT_FINGERPRINT_MISMATCH",
                snapshot.snapshot_id,
                "error",
                "Exact build inputs do not match the stored fingerprint",
            )
        expected_id = (
            digest([expected.snapshot_id, snapshot.previous_snapshot_id, snapshot.update_basis])
            if snapshot.previous_snapshot_id and snapshot.update_basis
            else expected.snapshot_id
        )
        if expected_id != snapshot.snapshot_id:
            issue(
                "SNAPSHOT_FINGERPRINT_MISMATCH",
                snapshot.snapshot_id,
                "error",
                "Projection content or previous-state binding changed",
            )
        if (
            expected.nodes != snapshot.nodes
            or expected.edges != snapshot.edges
            or expected.current != snapshot.current
        ):
            issue(
                "PROJECTION_MISMATCH",
                snapshot.snapshot_id,
                "error",
                "Nodes/edges differ from their declared sources and decisions",
            )
    except (ValueError, KeyError) as exc:
        issue("INVALID_SOURCE_REFERENCES", snapshot.snapshot_id, "error", str(exc))
    if reader and reader.checkpoint() != snapshot.source_revision:
        issue(
            "STALE_CHECKPOINT",
            snapshot.snapshot_id,
            "stale",
            "The source/decision checkpoint has advanced since this snapshot",
        )
    seen = set()
    for ds in snapshot.sources:
        for v in ds.inputs:
            key = (v.id, ds.extraction_version_id)
            if key in seen:
                continue
            seen.add(key)
            checked_sources += 1
            if reader:
                record = reader.source(*key)
                if record is None:
                    issue(
                        "MISSING_SOURCE",
                        v.id,
                        "unavailable",
                        "Exact source version is unavailable; no substitute link generated",
                    )
                else:
                    record = SourceRecord.model_validate(record.model_dump())
                    if dataset_fingerprint(record.dataset) != dataset_fingerprint(ds):
                        issue(
                            "SOURCE_VERSION_MISMATCH",
                            v.id,
                            "error",
                            "Authoritative exact version differs from the embedded source snapshot",
                        )
                    if not record.current:
                        issue(
                            "STALE_SOURCE",
                            v.id,
                            "stale",
                            "Historical source exists but is no longer current",
                        )
            elif ds.input_status == "stale":
                issue("STALE_SOURCE", v.id, "stale", "Embedded source is marked stale")
    versions = {
        (v.id, ds.extraction_version_id): (v, ds)
        for ds in (*historical_sources, *snapshot.sources)
        for v in ds.inputs
    }
    for node in snapshot.nodes:
        for record in node.records:
            for ref in record.mention.source_refs:
                candidates = [
                    v
                    for (version_id, _), (v, _) in versions.items()
                    if version_id in record.mention.input_version_ids
                ]
                if not any(
                    (v.source_id, v.document_id, v.page_id)
                    == (ref.source_id, ref.document_id, ref.page_id)
                    and ref.quote in v.text
                    for v in candidates
                ):
                    issue(
                        "QUOTE_MISMATCH",
                        record.mention.id,
                        "error",
                        "Node citation differs from the literal original source text",
                    )
    for edge in snapshot.edges:
        for relation in edge.assertions:
            for ref in relation.source_refs:
                key = (ref.input_version_id, ref.extraction_version_id)
                resolved = versions.get(key)
                if reader and key not in seen:
                    seen.add(key)
                    checked_sources += 1
                    archived = reader.source(*key)
                    if archived is None:
                        issue(
                            "MISSING_SOURCE",
                            ref.input_version_id,
                            "unavailable",
                            "Historical source is no longer available in the authoritative archive",
                        )
                    else:
                        archived = SourceRecord.model_validate(archived.model_dump())
                        resolved = next(
                            (
                                (v, archived.dataset)
                                for v in archived.dataset.inputs
                                if v.id == ref.input_version_id
                            ),
                            None,
                        )
                        if not archived.current:
                            issue(
                                "STALE_SOURCE",
                                ref.input_version_id,
                                "stale",
                                "Exact historical evidence is available but noncurrent",
                            )
                if resolved is None:
                    issue(
                        "MISSING_SOURCE",
                        ref.input_version_id,
                        "unavailable",
                        "Exact evidence source version unavailable; no replacement quote or URL created",
                    )
                    continue
                version, owner = resolved
                if (
                    version.source_id,
                    version.document_id,
                    version.page_id,
                    version.sha256,
                    owner.artifact_sha256,
                ) != (
                    ref.source_id,
                    ref.document_id,
                    ref.page_id,
                    ref.text_sha256,
                    ref.artifact_sha256,
                ):
                    issue(
                        "SOURCE_VERSION_MISMATCH",
                        relation.relation_id,
                        "error",
                        "Evidence source IDs, text checksum or extraction checksum differ",
                    )
                source = owner.source_snapshot
                if source and source.get("id") != ref.source_id:
                    source = None
                if (ref.source_snapshot_sha256, ref.archive_description, ref.source_url) != (
                    digest(source) if source else None,
                    source.get("archive_description") if source else None,
                    source.get("url") if source else None,
                ):
                    issue(
                        "SOURCE_METADATA_MISMATCH",
                        relation.relation_id,
                        "error",
                        "Archive description or source snapshot checksum differs",
                    )
                if (
                    not ref.quote
                    or ref.quote not in version.text
                    or ref.start is not None
                    and version.text[ref.start : ref.end] != ref.quote
                ):
                    issue(
                        "QUOTE_MISMATCH",
                        relation.relation_id,
                        "error",
                        "Relationship quote or offsets differ from exact source text",
                    )
    resolved_analysis = {
        item.id for result in analysis_results for item in (*result.evidence, *result.proposals)
    }
    refs = []
    for node in snapshot.nodes:
        refs.extend(node_provenance(snapshot, node.key).decisions)
    for edge in snapshot.edges:
        trace = edge_provenance(snapshot, edge.key)
        for item in trace.assertions:
            refs.extend(item.references)
            for entry in item.relation.evidence:
                dto = entry.get("backend_relation_read")
                if dto:
                    expected_relation = from_relation_read(dto)
                    names = (
                        "relation_id",
                        "revision_id",
                        "subject_id",
                        "object_id",
                        "relationship",
                        "origin",
                        "confidence_percent",
                        "reviewed_revision_id",
                    )
                    if any(
                        getattr(item.relation, name) != getattr(expected_relation, name)
                        for name in names
                    ):
                        issue(
                            "ASSERTION_RECORD_MISMATCH",
                            item.relation.relation_id,
                            "error",
                            "Displayed semantics/confidence differ from the referenced C-02 record",
                        )
                elif entry.get("c02_proposal"):
                    from ..relationships.models import RelationshipSpec

                    raw = entry["c02_proposal"]
                    if (
                        item.relation.relationship
                        != RelationshipSpec.model_validate(raw["relationship"])
                        or item.relation.confidence_percent != raw["confidence_percent"]
                    ):
                        issue(
                            "ASSERTION_RECORD_MISMATCH",
                            item.relation.relation_id,
                            "error",
                            "Displayed hypothesis differs from its actual C-02 proposal",
                        )
            if not item.relation.current:
                issue(
                    "STALE_REFERENCE",
                    item.relation.relation_id,
                    "stale",
                    "Review status is preserved independently of evidence freshness",
                )
            if item.evidence_type == "derived" and not item.dependencies:
                issue(
                    "MISSING_DERIVATION",
                    item.relation.relation_id,
                    "error",
                    "Derived relationship has no source dependency chain",
                )
            for missing in item.missing_dependencies:
                if missing in resolved_analysis:
                    continue
                issue(
                    "MISSING_DEPENDENCY",
                    missing,
                    "unavailable",
                    "Dependency record must be resolved from the existing source/revision ledger",
                )
            if item.relation.status != "proposed" and not any(
                r.kind in {"relation_decision", "external_confirmation"} for r in item.references
            ):
                issue(
                    "REVIEW_RECORD_NOT_ATTACHED",
                    item.relation.relation_id,
                    "unavailable" if reader else "warning",
                    "No Backend decision ID is embedded; external confirmation is not a fabricated decision",
                )
    for ref in _unique(refs):
        if ref.kind == "local_computation":
            continue
        checked_records += 1
        if reader:
            record = reader.record(ref)
            if record is None:
                issue(
                    "MISSING_RECORD",
                    ref.id,
                    "unavailable",
                    "Existing revision/decision record unavailable",
                )
            elif (
                record.get("id") != ref.id
                or ref.revision_id
                and record.get("revision_id", ref.id) != ref.revision_id
                or ref.actor_id
                and record.get(
                    "reviewer_id",
                    record.get("author_id", record.get("confirmation", {}).get("researcher_id")),
                )
                != ref.actor_id
            ):
                issue(
                    "RECORD_MISMATCH",
                    ref.id,
                    "error",
                    "Stored record ID/revision/researcher differs",
                )
            if record is not None:
                if ref.action and record.get("action") != ref.action:
                    issue(
                        "RECORD_MISMATCH",
                        ref.id,
                        "error",
                        "Researcher action differs from its stored decision",
                    )
                if ref.fingerprint:
                    actual = (
                        digest(record["comparison"])
                        if ref.kind == "match_revision" and "comparison" in record
                        else record.get("fingerprint")
                    )
                    if actual != ref.fingerprint:
                        issue(
                            "RECORD_FINGERPRINT_MISMATCH",
                            ref.id,
                            "error",
                            "Existing revision fingerprint differs",
                        )
                if ref.payload_sha256:
                    payload = (
                        record.get("comparison")
                        if ref.kind == "match_revision"
                        else record.get("result")
                    )
                    if payload is None or digest(payload) != ref.payload_sha256:
                        issue(
                            "RECORD_FINGERPRINT_MISMATCH",
                            ref.id,
                            "error",
                            "Existing revision payload differs from the referenced record",
                        )
    replayed = bool(analysis_results)
    by_hash = {context.sha256: context for context in contexts}
    for result in analysis_results:
        context = by_hash.get(result.context_sha256)
        if context is None:
            replayed = False
            issue(
                "REPLAY_CONTEXT_UNAVAILABLE",
                result.context_sha256,
                "warning",
                "Exact historical C-02 context is not supplied",
            )
        else:
            replay = infer_relationships(context, result.config)
            if replay != result:
                replayed = False
                issue(
                    "C02_REPLAY_MISMATCH",
                    result.context_sha256,
                    "error",
                    "Existing C-02 inference cannot reproduce the evidence",
                )
    issues = tuple(
        sorted(
            {i.model_dump_json(): i for i in issues}.values(),
            key=lambda i: (i.code, i.subject_id, i.detail),
        )
    )
    valid = not any(i.severity in {"error", "unavailable"} for i in issues)
    return ProvenanceReport(
        snapshot_id=snapshot.snapshot_id,
        valid=valid,
        current=(valid and not any(i.severity == "stale" for i in issues) and snapshot.current)
        if reader
        else None,
        scope="authoritative" if reader else "embedded",
        issues=issues,
        checked_sources=checked_sources,
        checked_records=checked_records,
        replay_verified=replayed,
    )
