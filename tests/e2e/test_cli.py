import json
import shutil

import pytest
from typer.testing import CliRunner

from devbridge.cli import app

runner = CliRunner()


def test_version():
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert "0.3.0" in result.output


@pytest.mark.parametrize(
    "command",
    [
        [],
        ["init"],
        ["doctor"],
        ["members"],
        ["tasks"],
        ["task"],
        ["task", "create"],
        ["task", "claim"],
        ["task", "update"],
        ["context"],
        ["contracts"],
        ["validate"],
        ["test"],
        ["status"],
        ["report"],
        ["workspace", "snapshot"],
        ["workspace", "approve"],
        ["contracts", "approve"],
    ],
)
def test_help_for_all_required_commands(command):
    result = runner.invoke(app, [*command, "--help"])
    assert result.exit_code == 0, result.output


def test_cli_all_required_commands(tmp_path):
    root = tmp_path / "cli"
    assert runner.invoke(app, ["init", str(root)]).exit_code == 0
    prefix = ["--project", str(root)]
    for command in [
        ["doctor"],
        ["members"],
        ["tasks"],
        ["contracts"],
        ["validate"],
        ["test"],
        ["status"],
    ]:
        result = runner.invoke(app, [*prefix, *command])
        assert result.exit_code == 0, result.output
    result = runner.invoke(app, [*prefix, "report", "--run-tests"])
    assert result.exit_code == 1  # The example has unfinished tasks.
    definition = tmp_path / "task.json"
    definition.write_text(
        json.dumps(
            {
                "id": "T-extra",
                "title": "Extra",
                "description": "Local fixture",
                "direction": "platform",
                "allowed_paths": ["apps/api"],
                "completion_criteria": ["Review"],
            }
        ),
        encoding="utf-8",
    )
    for command in [
        ["task", "create", "--file", str(definition)],
        ["task", "claim", "T-extra", "--member", "A"],
        ["context", "T-extra"],
        ["task", "update", "T-extra", "ready"],
        ["task", "update", "T-extra", "in_progress"],
        ["workspace", "snapshot", "T-extra"],
        ["workspace", "check", "T-extra"],
        ["task", "update", "T-extra", "review"],
        ["task", "update", "T-extra", "done"],
    ]:
        result = runner.invoke(app, [*prefix, *command])
        assert result.exit_code == 0, result.output
    assert runner.invoke(app, [*prefix, "task", "claim", "Missing", "--member", "A"]).exit_code == 2
    (root / "services/search/foreign.txt").write_text("unattributed\n")
    assert runner.invoke(app, [*prefix, "validate"]).exit_code == 1


def test_copied_example_prepares_local_state(project, tmp_path):
    root = tmp_path / "copied"
    shutil.copytree(project.root, root, ignore=shutil.ignore_patterns(".devbridge"))
    prefix = ["--project", str(root)]
    result = runner.invoke(app, [*prefix, "workspace", "prepare"])
    assert result.exit_code == 0, result.output
    assert runner.invoke(app, [*prefix, "doctor"]).exit_code == 0
    assert runner.invoke(app, [*prefix, "validate"]).exit_code == 0
    assert runner.invoke(app, [*prefix, "workspace", "prepare"]).exit_code == 2
