"""Read-only production snapshot exporter; executed via stdin in the existing worker."""

import argparse
import json
import sys

from genealogy_api.config import Settings
from genealogy_api.pipeline import extraction_input
from genealogy_extraction.core import ExtractionRequest
from sqlalchemy import create_engine, text


class SnapshotError(ValueError):
    """Safe, fixed diagnostic for an expected acceptance condition."""


def source_request(connection, document, version):
    row = (
        connection.execute(
            text("""
            SELECT v.id, v.page_id, p.payload, page.page_number, d.kind, d.source_id
            FROM artifact_versions v
            JOIN artifact_payloads p ON p.artifact_version_id = v.id
            JOIN document_pages page ON page.id = v.page_id AND page.document_id = v.document_id
            JOIN documents d ON d.id = v.document_id
            WHERE v.document_id = :document AND v.id = :version
        """),
            {"document": document, "version": version},
        )
        .mappings()
        .one()
    )
    source, fragments, structure = extraction_input(
        row["payload"], row["page_number"], include_structure=True
    )
    if source is None:
        raise SnapshotError("Frozen source text unavailable")
    return ExtractionRequest(
        document_id=document,
        page_id=row["page_id"],
        source_id=row["source_id"],
        input_version_id=version,
        text=source,
        fragments=fragments,
        structure=structure,
        document_type=row["kind"],
        page_number=row["page_number"],
    )


def snapshot_job(connection, job_id, expected_chars, explicit_version=None, *, journal=False):
    job = (
        connection.execute(
            text("""
            SELECT document_id, status, kind, input_version_ids, semantic_progress, finished_at
            FROM processing_jobs WHERE id = :job
        """),
            {"job": job_id},
        )
        .mappings()
        .one()
    )
    if job["status"] in {"queued", "running"} or job["kind"] not in {"extraction", "integration"}:
        raise SnapshotError("Expected an inactive extraction or integration job")
    document = job["document_id"]
    # Existing immutable result artifacts retain the original ExtractionRequest,
    # including the exact text-version ID and OCR structure.
    artifacts = (
        connection.execute(
            text("""
            SELECT v.parent_version_id, p.payload
            FROM artifact_versions v
            JOIN artifact_payloads p ON p.artifact_version_id = v.id
            JOIN processing_job_attempts a ON a.id = v.attempt_id
            WHERE a.job_id = :job AND v.document_id = :document
              AND v.artifact_kind = 'extraction'
            ORDER BY a.attempt_number DESC, v.created_at DESC
        """),
            {"job": job_id, "document": document},
        )
        .mappings()
        .all()
    )
    requests = {}
    for row in artifacts:
        request = ExtractionRequest.model_validate(row["payload"]["data"]["request"])
        if (
            request.input_version_id == row["parent_version_id"]
            and len(request.text) == expected_chars
            and (explicit_version is None or request.input_version_id == explicit_version)
        ):
            canonical = source_request(connection, document, request.input_version_id)
            if any(
                getattr(request, field) != getattr(canonical, field)
                for field in (
                    "document_id",
                    "page_id",
                    "input_version_id",
                    "text",
                    "fragments",
                    "structure",
                )
            ):
                raise SnapshotError("Saved extraction request differs from the frozen source")
            requests.setdefault(request.input_version_id, request)
    if not requests:
        # A failed job may have no extraction artifact. Only its frozen
        # versions (or a user-selected immutable version) are eligible.
        versions = [explicit_version] if explicit_version else job["input_version_ids"] or []
        if not versions:
            # Integration jobs may have used a source version without freezing
            # input_version_ids. Only immutable versions available by the job's
            # end are candidates; ambiguity still requires an explicit ID.
            versions = list(
                connection.execute(
                    text("""
                    SELECT v.id FROM artifact_versions v
                    JOIN artifact_payloads p ON p.artifact_version_id = v.id
                    WHERE v.document_id = :document AND v.created_at <= :finished
                      AND (v.artifact_kind IN ('source_text', 'correction')
                        OR (v.artifact_kind = 'recognition'
                          AND p.payload -> 'data' ->> 'status' <> 'failed'))
                    ORDER BY v.created_at DESC LIMIT 65
                """),
                    {"document": document, "finished": job["finished_at"]},
                ).scalars()
            )
            if len(versions) > 64:
                raise SnapshotError("Select an explicit immutable input version")
        for version in versions:
            request = source_request(connection, document, version)
            if len(request.text) == expected_chars:
                requests[version] = request
    if len(requests) != 1:
        raise SnapshotError("Select exactly one frozen text version with the expected length")
    request = next(iter(requests.values()))
    result = {"request": request.model_dump(mode="json")}
    if journal:
        progress = job["semantic_progress"] or {}
        fingerprint = progress.get("key")
        if not isinstance(fingerprint, str) or not fingerprint.startswith("progress:"):
            raise SnapshotError("Semantic journal fingerprint unavailable")
        rows = dict(
            connection.execute(
                text("""
                SELECT unit, payload FROM semantic_units
                WHERE job_id = :job AND fingerprint = :fingerprint
            """),
                {"job": job_id, "fingerprint": fingerprint},
            ).all()
        )
        plan = rows.pop("plan", None)
        if not plan or not rows:
            raise SnapshotError("Semantic journal unavailable")
        result["journal"] = {
            "fingerprint": fingerprint,
            "plan": plan,
            "rows": rows,
            "calls": progress.get("calls", 0),
            "tokens": progress.get("tokens", 0),
            "retry_epoch": progress.get("retry_epoch", 0),
            "splits": progress.get("splits", 0),
            "cycles": progress.get("cycles", 0),
            "stalls": progress.get("stalls", 0),
        }
    return result


def export(settings, args):
    engine = create_engine(settings.database_url, hide_parameters=True, pool_pre_ping=True)
    try:
        with engine.connect() as connection, connection.begin():
            connection.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            connection.exec_driver_sql("SET LOCAL statement_timeout = '15s'")
            if connection.exec_driver_sql("SHOW transaction_read_only").scalar_one() != "on":
                raise SnapshotError("Read-only transaction required")
            active = connection.execute(
                text("""
                SELECT count(*) FROM processing_jobs
                WHERE status IN ('queued', 'running') AND kind IN ('extraction', 'integration')
            """)
            ).scalar_one()
            if active:
                raise SnapshotError("Active NLP jobs; run acceptance during an idle period")
            if args.check_idle:
                return {"active_nlp_jobs": 0}
            target = snapshot_job(
                connection, args.target_job, 5183, args.target_version, journal=True
            )
            reference = (
                snapshot_job(connection, args.reference_job, 10672, args.reference_version)
                if args.reference_job
                else None
            )
            # Only model configuration is exported, never database credentials,
            # tokens, environment contents or the worker's lease.
            return {
                "target": target,
                "reference": reference,
                "qwen": settings.qwen.model_dump(mode="json"),
            }
    finally:
        engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target-job")
    parser.add_argument("--target-version")
    parser.add_argument("--reference-job")
    parser.add_argument("--reference-version")
    parser.add_argument("--check-idle", action="store_true")
    args = parser.parse_args()
    try:
        if not args.check_idle and not args.target_job:
            raise SnapshotError("Target job required")
        print(json.dumps(export(Settings(_env_file=None), args), ensure_ascii=False))
    except SnapshotError as exc:
        print(json.dumps({"status": "snapshot_failed", "reason": str(exc)}), file=sys.stderr)
        raise SystemExit(2) from None
    except Exception as exc:
        # A database exception or DTO validation error can contain source data.
        print(
            json.dumps({"status": "snapshot_failed", "exception": type(exc).__name__}),
            file=sys.stderr,
        )
        raise SystemExit(2) from None


if __name__ == "__main__":
    main()
