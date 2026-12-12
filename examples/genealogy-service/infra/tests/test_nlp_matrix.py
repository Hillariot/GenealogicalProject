"""Verify the future model scenario cannot silently become a network measurement."""

import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = (
    Path(__file__).resolve().parents[2] / "services/extraction/experiment/backend_nlp_matrix.py"
)
spec = importlib.util.spec_from_file_location("backend_nlp_matrix", SCRIPT)
scenario = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scenario)


def test_plan_has_no_measurements_or_model_requests(monkeypatch, capsys, tmp_path):
    def forbidden(*args, **kwargs):
        pytest.fail("A plan must never construct a model client")

    monkeypatch.setattr(scenario, "QwenClient", forbidden)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "sys.argv",
        [str(SCRIPT), "--model", "existing-27b-alias", "--model-revision", "test-checksum"],
    )
    scenario.main()
    plan = json.loads(capsys.readouterr().out)
    assert plan["executed"] is False and plan["measurements"] is None
    assert len(plan["matrix"]) == 10 and plan["source_docx_verified"] is False
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("endpoint", ["https://model.example", "http://172.24.0.1:8080", None])
def test_scenario_rejects_non_loopback_endpoint(endpoint):
    with pytest.raises(ValueError):
        scenario.test_endpoint(endpoint)


def test_scenario_does_not_escape_output_root(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError):
        scenario.output_path("../other")
    with pytest.raises(ValueError):
        scenario.output_path(str(tmp_path / "absolute"))
    assert scenario.output_path("results") == tmp_path / "results"
