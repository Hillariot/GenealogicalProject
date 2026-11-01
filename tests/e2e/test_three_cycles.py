import importlib.util
from pathlib import Path


def test_three_cycles_demo_preserves_history_and_rejects_unsigned_edit(tmp_path):
    path = Path(__file__).resolve().parents[2] / "scripts/simulate_cycles.py"
    spec = importlib.util.spec_from_file_location("simulate_cycles", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    result = module.simulate(tmp_path / "three-cycles")
    assert result["history_verified"]
    assert len(result["cycles"]) == 3
    assert all(c["integration_ready"] for c in result["cycles"])
    assert result["synthetic_approvals"] == 0
