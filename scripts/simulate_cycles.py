"""Three real local integration cycles; no synthetic approvals or external services."""

import argparse
import json
import runpy
from pathlib import Path

from devbridge.agents import AgentContextManager
from devbridge.config import Status
from devbridge.cycles import IntegrationCycleManager
from devbridge.project import ProjectManager
from devbridge.tasks import TaskManager
from devbridge.workspace import WorkspaceManager

PATHS = {
    "A": "apps/api/stub.py",
    "B": "services/recognition/stub.py",
    "C": "services/genealogy/stub.py",
}


def simulate(root: Path) -> dict:
    project = ProjectManager.initialize(root)
    cycles, tasks, workspace = (
        IntegrationCycleManager(project),
        TaskManager(project),
        WorkspaceManager(project),
    )
    summaries = []
    first_archive = None
    for number in (1, 2, 3):
        cycle = cycles.start(
            name=f"Team iteration {number}",
            description="Independent contract-based fixture modules",
        )
        ids = {member: f"T-{member}" for member in PATHS}
        if number > 1:
            for member in PATHS:
                original = f"T-{member}" if number == 2 else f"T-{member}-{number - 1}"
                task = tasks.follow_up(original, f"T-{member}-{number}")
                ids[member] = task.id
                if number == 3 and member == "C":
                    task.allowed_paths.append("docs/architecture")
                    tasks.save(task)
                cycles.add_task(task.id)
        for member, task_id in ids.items():
            tasks.claim(task_id, member)
            tasks.update(task_id, Status.ready)
            project.storage.write_text(
                f".devbridge/contexts/{task_id}.md", AgentContextManager(project).generate(task_id)
            )
            tasks.update(task_id, Status.in_progress)
        for member, filename in PATHS.items():
            task_id = ids[member]
            task = tasks.get(task_id)
            workspace.snapshot(task)
            if number == 3 and member == "C":
                shared = project.root / "docs/architecture/overview.md"
                original = shared.read_bytes()
                shared.write_bytes(original + b"\nUnsigned common-resource experiment\n")
                assert not workspace.check(task)["passed"]
                blocked = cycles.close(run_tests=True)
                assert not blocked["completed"]
                assert any("Shared changes" in i for i in blocked["report"]["validation"]["issues"])
                # No participant's approval is manufactured. Revert this exact demonstration
                # edit; its failed check/attempt remains in cycle history.
                shared.write_bytes(original)
            file = project.root / filename
            contents = file.read_text(encoding="utf-8")
            if number == 1:
                contents += '\n\ndef fixture_revision() -> int:\n    """Deterministic interface fixture, not a domain algorithm."""\n    return 1\n'
            else:
                contents = contents.replace(f"    return {number - 1}\n", f"    return {number}\n")
            contents += f"\n# Cycle {number}, participant {member}: fixture extension.\n"
            file.write_text(contents, encoding="utf-8")
            assert runpy.run_path(str(file))["fixture_revision"]() == number
            assert workspace.check(task)["passed"]
            tasks.update(task_id, Status.review)
            tasks.update(task_id, Status.done)
        closed = cycles.close(run_tests=True)
        assert closed["completed"], closed
        assert not cycles.verify()
        if first_archive is None:
            first_archive = {
                key: project.storage.read_bytes(key)
                for key in project.storage.files(cycles.prefix(1))
            }
        else:
            assert all(project.storage.read_bytes(k) == v for k, v in first_archive.items())
        summaries.append(
            {
                "number": cycle.number,
                "cycle_id": cycle.cycle_id,
                "integration_ready": True,
                "baseline_hash": closed["cycle"]["baseline_hash"],
                "final_state_hash": closed["cycle"]["final_state_hash"],
            }
        )
    result = {
        "cycles": summaries,
        "history_verified": not cycles.verify(),
        "synthetic_approvals": 0,
    }
    project.storage.write("reports/three-cycles.json", result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        required=True,
        type=Path,
        help="New folder; existing projects are never overwritten",
    )
    arguments = parser.parse_args()
    print(json.dumps(simulate(arguments.output), ensure_ascii=False, indent=2))
