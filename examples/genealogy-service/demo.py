"""Offline three-module contract smoke test; no network or algorithms."""

import json
import runpy
from pathlib import Path

from devbridge.contracts import ContractManager
from devbridge.project import ProjectManager


def run():
    root = Path(__file__).resolve().parent
    contracts = ContractManager(ProjectManager(root))

    def example(name):
        return contracts.get(name).examples["output"][0]

    document = example("Document")
    contracts.validate_payload("Document", document, "input")
    recognize = runpy.run_path(str(root / "services/recognition/stub.py"))["recognize"]
    suggest = runpy.run_path(str(root / "services/genealogy/stub.py"))["suggest"]
    assemble = runpy.run_path(str(root / "apps/api/stub.py"))["assemble"]
    mention = recognize(document, example("PersonMention"))
    contracts.validate_payload("PersonMention", mention)
    relationship = suggest(mention, example("Relationship"))
    contracts.validate_payload("Relationship", relationship)
    job = assemble(document, mention, relationship, example("ProcessingJob"))
    contracts.validate_payload("ProcessingJob", job)
    assert relationship["status"] == "proposed"
    assert mention["person_id"] is None
    print(
        json.dumps(
            {
                "document": document["id"],
                "mention": mention["id"],
                "relationship": relationship["id"],
                "job": job["id"],
                "passed": True,
            }
        )
    )
    return job


if __name__ == "__main__":
    run()
