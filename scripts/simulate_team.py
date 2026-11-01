"""Reproducible three-agent coordination example. Run after installing DevBridge."""

import argparse
from pathlib import Path

from devbridge.agents import AgentContextManager
from devbridge.config import Status
from devbridge.integration import IntegrationManager
from devbridge.project import ProjectManager
from devbridge.tasks import TaskManager
from devbridge.workspace import WorkspaceManager


def simulate(root: Path) -> dict:
    project = ProjectManager.initialize(root)
    tasks = TaskManager(project)
    workspace = WorkspaceManager(project)
    for member in ("A", "B", "C"):
        task_id = f"T-{member}"
        tasks.claim(task_id, member)
        tasks.update(task_id, Status.ready)
        project.storage.write_text(
            f".devbridge/contexts/{task_id}.md", AgentContextManager(project).generate(task_id)
        )
        tasks.update(task_id, Status.in_progress)
    paths = {
        "A": "apps/api/stub.py",
        "B": "services/recognition/stub.py",
        "C": "services/genealogy/stub.py",
    }
    # All tasks are independent and active. Only their write/checkpoint windows are serialized.
    for member, filename in paths.items():
        task_id = f"T-{member}"
        task = tasks.get(task_id)
        workspace.snapshot(task)
        file = project.root / filename
        file.write_text(
            file.read_text(encoding="utf-8") + f"\n# Fixture reviewed by participant {member}.\n",
            encoding="utf-8",
        )
        if not workspace.check(task)["passed"]:
            raise RuntimeError(f"Workspace validation failed: {task_id}")
        tasks.update(task_id, Status.review)
        tasks.update(task_id, Status.done)
    result = IntegrationManager(project).report(run_tests=True)
    if not result["integration_ready"]:
        raise RuntimeError("Three-participant simulation did not pass integration")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="New directory; existing projects are never overwritten",
    )
    args = parser.parse_args()
    report = simulate(args.output)
    print(f"Integration ready: {report['integration_ready']}")
    print((args.output / "reports/integration.md").resolve())
