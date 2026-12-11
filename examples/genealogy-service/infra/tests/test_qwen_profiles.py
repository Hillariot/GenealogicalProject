"""Offline safety/compatibility tests; do not measure actual model performance."""

import importlib.util
import json
from pathlib import Path

import pytest
import yaml

INFRA = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("qwen_profiles", INFRA / "verify_qwen_profiles.py")
profiles = importlib.util.module_from_spec(spec)
spec.loader.exec_module(profiles)


def values(name="balanced"):
    data = profiles.load_env(INFRA / "qwen-profiles" / f"{name}.env.example")
    data.update(
        QWEN_RUNTIME_IMAGE="local/verified@sha256:" + "a" * 64,
        QWEN_GGUF="operator-verified.gguf",
        QWEN_MODELS_DIR="/operator/models",
        QWEN__MODEL="qwen3.8-27b",
        QWEN_GPU_ID="GPU-11111111-2222-3333-4444-555555555555",
    )
    return data


@pytest.mark.parametrize("name", profiles.PROFILES)
def test_rendered_server_and_existing_client_have_matching_budgets(name):
    data = values(name)
    settings = profiles.validate_profile(data)
    command = profiles.command_for_profile(data)
    assert int(command[command.index("--ctx-size") + 1]) == settings.context_tokens
    assert int(command[command.index("--n-predict") + 1]) == settings.max_tokens
    assert int(command[command.index("--parallel") + 1]) == settings.parallel_requests == 1
    assert command[command.index("--model") + 1] == "/models/operator-verified.gguf"
    assert command[command.index("--alias") + 1] == settings.model
    assert settings.review_retries == 0
    assert settings.review_max_calls == 8
    assert settings.max_tokens >= 1536


def test_actual_help_missing_flag_rejected():
    command = profiles.command_for_profile(values())
    help_text = " ".join(profiles.REFERENCE_FLAGS - {"--ctx-checkpoints"})
    with pytest.raises(ValueError, match="--ctx-checkpoints"):
        profiles.check_help(command, help_text)


def test_help_supports_aliases_but_not_partial_names():
    command = profiles.command_for_profile(values())
    profiles.check_help(command, "\n".join("-x, " + f + " VALUE" for f in profiles.REFERENCE_FLAGS))
    with pytest.raises(ValueError, match="--ctx-size"):
        profiles.check_help(
            command, " ".join(profiles.REFERENCE_FLAGS).replace("--ctx-size", "--ctx-size-other")
        )


@pytest.mark.parametrize(
    "change",
    [
        {"QWEN_UBATCH_SIZE": "512"},
        {"QWEN_THREADS": "16"},
        {"QWEN__MAX_TOKENS": "8192"},
        {"QWEN__CONTEXT_TOKENS": "2048"},
        {"QWEN__PARALLEL_REQUESTS": "2"},
        {"QWEN_GPU_LAYERS": "0"},
        {"QWEN_DEVICES": "CUDA0,CUDA1"},
        {"QWEN_SPLIT_MODE": "tensor"},
    ],
)
def test_inconsistent_or_unreviewed_settings_rejected(change):
    data = values()
    data.update(change)
    with pytest.raises(ValueError):
        profiles.validate_profile(data)


@pytest.mark.parametrize(
    "change",
    [
        {"QWEN_RUNTIME_IMAGE": "local/runtime:latest"},
        {"QWEN_GGUF": "../other.gguf"},
        {"QWEN_GPU_ID": "0"},
        {"QWEN_MODELS_DIR": ""},
    ],
)
def test_missing_or_unpinned_site_inventory_rejected(change):
    data = values()
    data.update(change)
    with pytest.raises(ValueError):
        profiles.command_for_profile(data)


def test_multigpu_requires_distinct_explicit_devices_and_uuids():
    data = values("quality")
    data.update(
        QWEN_DEVICES="CUDA0,CUDA1",
        QWEN_SPLIT_MODE="layer",
        QWEN_TENSOR_SPLIT="1,1",
        QWEN_GPU_ID_1=data["QWEN_GPU_ID"],
        QWEN_GPU_ID_2="GPU-aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
    )
    profiles.command_for_profile(data)
    data["QWEN_GPU_ID_2"] = data["QWEN_GPU_ID_1"]
    with pytest.raises(ValueError, match="UUID"):
        profiles.command_for_profile(data)
    data["QWEN_TENSOR_SPLIT"] = "1,nan"
    with pytest.raises(ValueError):
        profiles.validate_profile(data)


def test_overrides_only_touch_nlp_and_do_not_publish_ports_or_enable_processing():
    for filename in ("compose.qwen.resources.yaml", "compose.qwen.multigpu.example.yaml"):
        template = yaml.safe_load((INFRA / filename).read_text(encoding="utf-8"))
        assert set(template["services"]) == {"qwen"}
        assert "ports" not in template["services"]["qwen"]
    for name in profiles.PROFILES:
        data = profiles.load_env(INFRA / "qwen-profiles" / f"{name}.env.example")
        assert not any(key.startswith(("OCR", "PROCESSING", "EXTRACTION")) for key in data)
        assert "QWEN_GGUF" not in data  # Profiles cannot silently replace the model/quantization.


def test_static_cli_does_not_claim_hardware_compatibility(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["verify_qwen_profiles.py", "--profile", "balanced"])
    profiles.main()
    result = json.loads(capsys.readouterr().out)
    assert result["installed_flag_names"] == "not checked"
    assert "not measured" in result["hardware_fit"]
    assert "argv" not in result
