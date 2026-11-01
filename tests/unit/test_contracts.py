from copy import deepcopy

import pytest

from devbridge.agents import AgentContextManager
from devbridge.config import Status
from devbridge.contracts import ContractManager, compatibility
from devbridge.errors import DevBridgeError
from devbridge.tasks import TaskManager


def test_all_nine_contracts_and_fixtures(project):
    manager = ContractManager(project)
    assert len(manager.list()) == 9
    assert not manager.verify()
    for contract in manager.list():
        for side in ("input", "output"):
            manager.validate_payload(contract.name, contract.examples[side][0], side)


@pytest.mark.parametrize("name", ["Relationship", "MatchCandidate"])
def test_only_researcher_confirms_links_and_matches(project, name):
    manager = ContractManager(project)
    payload = deepcopy(manager.get(name).examples["output"][0])
    payload["status"] = "confirmed"
    with pytest.raises(DevBridgeError):
        manager.validate_payload(name, payload)
    payload["confirmation"] = {
        "researcher_id": "human-1",
        "role": "researcher",
        "confirmed_at": "2026-01-01T12:00:00Z",
    }
    manager.validate_payload(name, payload)


def test_merge_requires_researcher_and_confidence_bounds(project):
    manager = ContractManager(project)
    person = deepcopy(manager.get("Person").examples["output"][0])
    person["merged_from_ids"] = ["person-2"]
    with pytest.raises(DevBridgeError):
        manager.validate_payload("Person", person)
    mention = deepcopy(manager.get("PersonMention").examples["output"][0])
    mention["confidence"] = 1.1
    with pytest.raises(DevBridgeError):
        manager.validate_payload("PersonMention", mention)


def test_contract_drift_approval_and_pin_refresh(project):
    manager = ContractManager(project)
    tasks = TaskManager(project)
    tasks.claim("T-A", "A")
    payload = project.storage.read("contracts/Document.json")
    payload["description"] += " updated"
    project.storage.write("contracts/Document.json", payload)
    assert manager.verify()
    with pytest.raises(DevBridgeError, match="higher version"):
        manager.propose("Document")
    payload["version"] = "1.0.1"
    project.storage.write("contracts/Document.json", payload)
    assert not manager.propose("Document")["changes"]
    manager.approve("Document", "A")
    with pytest.raises(DevBridgeError, match="Missing approvals"):
        manager.accept("Document")
    for member in ["B", "C"]:
        manager.approve("Document", member)
    manager.accept("Document")
    assert not manager.verify()
    with pytest.raises(DevBridgeError, match="stale contract"):
        AgentContextManager(project).generate("T-A")
    tasks.sync_contracts("T-A")
    tasks.update("T-A", Status.ready)


def test_breaking_schema_requires_major_and_fresh_approval(project):
    manager = ContractManager(project)
    payload = project.storage.read("contracts/Document.json")
    payload["version"] = "1.1.0"
    payload["input_schema"]["properties"]["title"]["maxLength"] = 100
    project.storage.write("contracts/Document.json", payload)
    with pytest.raises(DevBridgeError, match="major"):
        manager.propose("Document")
    payload["version"] = "2.0.0"
    project.storage.write("contracts/Document.json", payload)
    assert manager.propose("Document")["changes"]
    manager.approve("Document", "A")
    payload["description"] += " changed after approval"
    project.storage.write("contracts/Document.json", payload)
    with pytest.raises(DevBridgeError, match="changed since"):
        manager.approve("Document", "B")


def test_property_named_title_is_not_treated_as_annotation(project):
    before = ContractManager(project).get("Document")
    after = before.model_copy(deep=True)
    after.input_schema["properties"]["title"]["minLength"] = 1
    assert compatibility(before, after)


def test_invalid_examples_and_remote_refs_rejected_without_network(project):
    payload = project.storage.read("contracts/Document.json")
    payload["examples"]["output"][0]["id"] = 7
    project.storage.write("contracts/Document.json", payload)
    with pytest.raises(DevBridgeError, match="example"):
        ContractManager(project).list()
    payload["examples"]["output"][0]["id"] = "doc-1"
    payload["input_schema"]["properties"]["id"] = {"$ref": "https://example.invalid/schema"}
    project.storage.write("contracts/Document.json", payload)
    with pytest.raises(DevBridgeError, match="local fragment"):
        ContractManager(project).list()


def test_deleted_contract_detected(project):
    (project.root / "contracts/Source.json").unlink()
    assert "deleted" in "; ".join(ContractManager(project).verify())


def test_dangling_reference_is_actionable(project):
    payload = project.storage.read("contracts/Document.json")
    payload["input_schema"]["properties"]["id"] = {"$ref": "#/$defs/missing"}
    project.storage.write("contracts/Document.json", payload)
    with pytest.raises(DevBridgeError, match="Cannot evaluate"):
        ContractManager(project).list()


def test_corrupt_accepted_registry_is_rejected(project):
    registry = project.storage.read("devbridge.contracts.lock.json")
    registry["Document"]["contract"]["description"] = "tampered baseline"
    project.storage.write("devbridge.contracts.lock.json", registry)
    with pytest.raises(DevBridgeError, match="Corrupt"):
        ContractManager(project).verify()


def test_datetime_validation_without_optional_format_dependencies(project):
    manager = ContractManager(project)
    payload = deepcopy(manager.get("Relationship").examples["output"][0])
    payload["status"] = "confirmed"
    payload["confirmation"] = {
        "researcher_id": "human-1",
        "role": "researcher",
        "confirmed_at": "not-a-date",
    }
    with pytest.raises(DevBridgeError):
        manager.validate_payload("Relationship", payload)


def test_const_object_metadata_names_are_semantic(project):
    before = ContractManager(project).get("Document")
    after = before.model_copy(deep=True)
    before.input_schema["properties"]["literal"] = {"const": {"title": "old"}}
    after.input_schema["properties"]["literal"] = {"const": {"title": "new"}}
    assert compatibility(before, after)
