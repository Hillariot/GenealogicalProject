"""Offline preparation of a control-test inventory from existing API exports.

Counts describe outputs, never an independent reference or a measured accuracy.
Relationship scoring remains in genealogy_matching.relationship_evaluation.
"""

import argparse
import hashlib
import json
import os
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

from genealogy_matching import from_artifact

from genealogy_api.schemas.relationships import RelationList
from genealogy_api.schemas.results import ResultList


def prepare_report(results, relationships=None):
    exports = [ResultList.model_validate(item) for item in results]
    if len({item.document_id for item in exports}) != len(exports):
        raise ValueError("Export each document exactly once with all artifact pages combined")
    pages, versions = [], {}
    for export in exports:
        if export.offset or export.total != len(export.artifacts):
            raise ValueError("Complete artifact export required; combine pagination first")
        groups = defaultdict(list)
        for artifact in export.artifacts:
            if artifact.document_id != export.document_id or artifact.id in versions:
                raise ValueError("Duplicate artifact or document mismatch")
            versions[artifact.id] = artifact
            if artifact.page_id:
                groups[artifact.page_id].append(artifact)
        for page_id, history in sorted(groups.items()):
            history.sort(key=lambda row: (row.created_at, row.id))
            corrections = [row for row in history if row.kind == "correction"]
            ocr = [
                row
                for row in history
                if row.kind == "recognition" and row.payload["data"].get("text") is not None
            ]
            text = (corrections or ocr or [None])[-1]
            candidates = [
                row
                for row in history
                if row.kind == "extraction" and text and row.parent_version_id == text.id
            ]
            row = candidates[-1] if candidates else None
            item = {
                "document_id": export.document_id,
                "page_id": page_id,
                "status": "available" if row else "not_extracted",
                "text_version_id": text.id if text else None,
            }
            if row:
                dataset = from_artifact(row.model_dump(mode="json"))
                if dataset.inputs[0].text != text.payload["data"]["text"]:
                    raise ValueError("Extraction differs from its exported text input")
                data = row.payload["data"]
                item.update(
                    extraction_version_id=row.id,
                    artifact_sha256=row.sha256,
                    text_sha256=dataset.inputs[0].sha256,
                    mentions=len(dataset.mentions),
                    facts=len(dataset.facts),
                    records=len(data.get("records", [])),
                    predicates=dict(sorted(Counter(f.predicate for f in dataset.facts).items())),
                    uncertain_values=sum(f.value.precision != "exact" for f in dataset.facts),
                    contradictory_facts=sum(bool(f.contradicts_ids) for f in dataset.facts),
                    located_entities=len({loc["entity_id"] for loc in data.get("locations", [])}),
                    source_snapshot=row.payload["source_snapshot"],
                    page_snapshot=row.payload.get("page_snapshot"),
                )
            pages.append(item)
    relation_counts = None
    if relationships is not None:
        relations = RelationList.model_validate(relationships)
        if relations.offset or relations.total != len(relations.items):
            raise ValueError(
                "Complete relationship export required, including low/stale/rejected rows"
            )
        if len({row.id for row in relations.items}) != len(relations.items):
            raise ValueError("Duplicate relationship rows")
        relation_counts = {
            "rows": len(relations.items),
            "automatic": sum(row.origin == "automatic" for row in relations.items),
            "manually_reviewed": sum(row.decision_version > 0 for row in relations.items),
            "stale": sum(not row.current for row in relations.items),
            "types": dict(sorted(Counter(row.type for row in relations.items).items())),
            "display_threshold": relations.publication_threshold,
        }
    return {
        "schema_version": "ext06-control-preparation-1",
        "evaluation_status": "NOT_EVALUATED",
        "precision": None,
        "recall": None,
        "official_75_percent": "NOT_EVALUATED",
        "documents": len(exports),
        "observed_pages": len(pages),
        "available_pages": sum(page["status"] == "available" for page in pages),
        "mentions": sum(page.get("mentions", 0) for page in pages),
        "facts": sum(page.get("facts", 0) for page in pages),
        "pages": pages,
        "relationships": relation_counts,
        "required_reference": {
            "minimum_distinct_people": 50,
            "independent_human_annotation": True,
            "required_fields": [
                "document/page/text SHA",
                "person occurrence spans and identities",
                "facts with source/uncertainty",
                "relationship endpoints and type",
                "approved identity map",
                "reviewer and frozen final split",
            ],
            "relationship_evaluator": "python -m genealogy_matching.relationship_evaluation --predictions ... --reference ... --identity-map ...",
        },
        "limitations": [
            "This is output inventory, not an accuracy estimate or a generated reference",
            "Pages without any artifact are absent; compare with the existing document page list",
            "Fact counts describe immutable automatic extraction, not structured review overlays",
            "Pagination completeness does not prove that a relationship export included every display/status filter",
            "Reference approval, independence and absence of tuning require external verification",
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, action="append", required=True)
    parser.add_argument("--relationships", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    paths = [*args.results, *([args.relationships] if args.relationships else [])]
    if args.output.resolve() in {path.resolve() for path in paths}:
        parser.error("Output must not overwrite an input export")
    contents = [path.read_bytes() for path in paths]
    try:
        report = prepare_report(
            [json.loads(data) for data in contents[: len(args.results)]],
            json.loads(contents[-1]) if args.relationships else None,
        )
    except ValueError as exc:
        parser.error(str(exc))
    report["export_files_sha256"] = {
        str(path): hashlib.sha256(data).hexdigest()
        for path, data in zip(paths, contents, strict=True)
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=args.output.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        Path(name).replace(args.output)
    finally:
        Path(name).unlink(missing_ok=True)


if __name__ == "__main__":
    main()
