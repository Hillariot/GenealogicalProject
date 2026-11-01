import json
import sys

import pytest

from devbridge.config import ProjectConfig
from devbridge.errors import DevBridgeError
from devbridge.integration import IntegrationManager
from devbridge.project import ProjectManager


def configure_checks(project, checks):
    data = project.config.model_dump(mode="json")
    data["checks"] = checks
    project.storage.write("devbridge.yaml", data)
    ProjectConfig.model_validate(data)
    return ProjectManager(project.root)


def test_trusted_checks_exit_failure_missing_executable_timeout(project):
    project = configure_checks(
        project,
        {
            "ok": {"argv": ["{python}", "-c", "print('passed')"]},
            "fail": {"argv": ["{python}", "-c", "raise SystemExit(7)"]},
            "missing": {"argv": ["devbridge-nonexistent-executable-73491"]},
            "timeout": {
                "argv": ["{python}", "-c", "import time; time.sleep(5)"],
                "timeout_seconds": 1,
            },
        },
    )
    result = IntegrationManager(project).run_checks()
    assert not result["passed"]
    assert [r["passed"] for r in result["results"]] == [True, False, False, False]
    assert "exit code 7" in result["results"][1]["details"]
    assert "Timeout" in result["results"][3]["details"]
    with pytest.raises(DevBridgeError, match="trusted"):
        IntegrationManager(project).run_checks(["not-allowed"])


def test_commands_are_not_interpreted_by_shell(project):
    project = configure_checks(
        project,
        {
            "literal": {
                "argv": [
                    sys.executable,
                    "-c",
                    "import sys; assert sys.argv[1] == '; echo HACKED'",
                    "; echo HACKED",
                ]
            }
        },
    )
    assert IntegrationManager(project).run_checks()["passed"]


def test_mutating_test_command_fails(project):
    project = configure_checks(
        project,
        {
            "mutates": {
                "argv": [
                    "{python}",
                    "-c",
                    "from pathlib import Path; Path('apps/api/leak.txt').write_text('bad')",
                ]
            }
        },
    )
    result = IntegrationManager(project).run_checks()
    assert not result["passed"]
    assert result["results"][-1]["name"] == "read-only-checks"


def test_report_pending_and_stale_test_evidence(project):
    manager = IntegrationManager(project)
    assert manager.validate()["passed"]
    report = manager.report(run_tests=True)
    assert not report["integration_ready"]
    assert report["tests"]["passed"]
    assert len(report["pending_tasks"]) == 3
    assert (project.root / "reports/integration.md").is_file()
    assert (
        json.loads((project.root / "reports/integration.json").read_text(encoding="utf-8"))[
            "project"
        ]
        == "Genealogy Service"
    )
    (project.root / "apps/api/README.md").write_text("later edit\n")
    assert not manager.report()["tests"]["passed"]


def test_structure_missing_required_file(project):
    (project.root / "apps/api/stub.py").unlink()
    result = IntegrationManager(project).validate()
    assert not result["passed"]
    assert any("Missing required file" in i for i in result["issues"])


def test_test_fingerprint_includes_task_state(project):
    from devbridge.tasks import TaskManager

    manager = IntegrationManager(project)
    before = manager.fingerprint()
    TaskManager(project).claim("T-A", "A")
    assert manager.fingerprint() != before
