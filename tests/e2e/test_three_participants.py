import importlib.util
from pathlib import Path

from devbridge.config import Status
from devbridge.integration import IntegrationManager
from devbridge.project import ProjectManager
from devbridge.tasks import TaskManager


def test_three_independent_agents_to_integration(tmp_path):
    path = Path(__file__).resolve().parents[2] / "scripts/simulate_team.py"
    spec = importlib.util.spec_from_file_location("simulate_team", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    root = tmp_path / "three-participants"
    report = module.simulate(root)
    assert report["integration_ready"]
    assert report["tests"]["passed"]
    project = ProjectManager(root)
    assert all(t.status == Status.done for t in TaskManager(project).list())
    assert len(project.storage.keys(".devbridge/contexts", ".md")) == 3
    assert len(project.storage.keys(".devbridge/receipts")) == 3
    assert IntegrationManager(project).report()["integration_ready"]
    # A post-review edit invalidates both the receipt and cached test evidence.
    (root / "services/genealogy/stub.py").write_text("raise RuntimeError('incompatible change')\n")
    failed = IntegrationManager(project).report(run_tests=True)
    assert not failed["integration_ready"]
    assert not failed["tests"]["passed"]
