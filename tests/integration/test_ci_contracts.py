import runpy
import shutil
from pathlib import Path

from devbridge.contracts import digest
from devbridge.project import ProjectManager
from devbridge.version_control import GitAdapter


def test_ci_rejects_replacing_both_schema_and_accepted_lock(project, tmp_path):
    root = tmp_path / "tool-repository"
    shutil.copytree(
        project.root,
        root / "examples/genealogy-service",
        ignore=shutil.ignore_patterns(".devbridge"),
    )
    adapter = GitAdapter(root)
    adapter.initialize()
    adapter._run("config", "user.name", "CI fixture")
    adapter._run("config", "user.email", "local@example.invalid")
    adapter._run("add", ".")
    adapter._run("commit", "-m", "Trusted contracts")
    base = adapter.resolve()
    check = runpy.run_path(str(Path(__file__).resolve().parents[2] / "scripts/check_contracts.py"))[
        "check"
    ]
    assert check(root, base) == []
    candidate = ProjectManager(root / "examples/genealogy-service")
    registry = candidate.storage.read("devbridge.contracts.lock.json")
    contract = registry["Document"]["contract"]
    contract["description"] += " unapproved replacement"
    registry["Document"]["sha256"] = digest(contract)
    candidate.storage.write("contracts/Document.json", contract)
    candidate.storage.write("devbridge.contracts.lock.json", registry)
    issues = check(root, base)
    assert any("declarations" in issue for issue in issues)
    assert any("version" in issue for issue in issues)
