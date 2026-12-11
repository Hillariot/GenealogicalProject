"""Offline profile checks. Never invokes a runtime, Docker, HTTP or a GPU.

Uses the existing QwenSettings and dotenv parser. An installed --help capture
checks flag spelling only; it cannot establish model/backend compatibility or
prove that memory budgets fit the actual server. See qwen-resources.md.
"""

import argparse
import json
import re
from pathlib import Path

import yaml
from dotenv import dotenv_values
from genealogy_extraction.qwen import QwenSettings

INFRA = Path(__file__).resolve().parent
PROFILES = ("economy", "balanced", "quality")
REFERENCE = "https://github.com/ggml-org/llama.cpp/blob/b12754/tools/server/README.md"
# Reviewed against the versioned official help, not against an unknown server.
REFERENCE_FLAGS = frozenset(
    "--host --port --model --alias --ctx-size --n-predict --parallel --batch-size "
    "--ubatch-size --threads --threads-batch --n-gpu-layers --device --split-mode "
    "--tensor-split --cache-type-k --cache-type-v --fit --flash-attn --reasoning "
    "--ctx-checkpoints --no-context-shift --no-webui --no-cache-prompt --cache-ram".split()
)
ENV_EXPRESSION = re.compile(r"\$\{([A-Z_0-9]+)(:\?|:-)([^}]*)\}")


def load_env(path):
    return dict(dotenv_values(path, interpolate=False))


def validate_profile(values):
    settings = QwenSettings.model_validate(
        {key[6:].lower(): value for key, value in values.items() if key.startswith("QWEN__")}
    )
    batch = int(values["QWEN_BATCH_SIZE"])
    ubatch = int(values["QWEN_UBATCH_SIZE"])
    cpus = float(values["QWEN_CPUS"])
    if not 1 <= ubatch <= batch <= settings.context_tokens:
        raise ValueError("Require 1 <= micro-batch <= batch <= context")
    if not 1 <= int(values["QWEN_THREADS"]) <= cpus or not (
        1 <= int(values["QWEN_THREADS_BATCH"]) <= cpus
    ):
        raise ValueError("CPU threads exceed the container CPU budget")
    if not re.fullmatch(r"[1-9][0-9]*g", values["QWEN_RAM_LIMIT"] or ""):
        raise ValueError("RAM planning cap must use integer GiB (g)")
    if settings.parallel_requests != 1:
        raise ValueError("These OCR coexistence profiles require a single NLP slot")
    if settings.temperature != 0 or settings.json_mode != "schema":
        raise ValueError("Preserve deterministic schema-constrained extraction")
    if settings.context_tokens < 4096 or settings.max_tokens < 1536:
        raise ValueError("Do not shrink the existing extraction budget")
    layers = int(values["QWEN_GPU_LAYERS"])
    devices = values["QWEN_DEVICES"]
    split = values["QWEN_SPLIT_MODE"]
    shares = [float(part) for part in values["QWEN_TENSOR_SPLIT"].split(",")]
    if layers == 0:
        if devices != "none" or split != "none" or shares != [1]:
            raise ValueError("CPU profile must not select a GPU")
    elif not (1 <= layers <= 99 and re.fullmatch(r"CUDA[0-9]+(,CUDA[0-9]+)*", devices)):
        raise ValueError("Explicit CUDA device list and valid offloaded layer count required")
    elif split == "none":
        if "," in devices or shares != [1]:
            raise ValueError("Single-device placement requires one device and tensor share")
    elif split == "layer":
        selected = devices.split(",")
        if len(selected) != 2 or len(set(selected)) != 2 or len(shares) != 2:
            raise ValueError("The example multi-GPU overlay requires two distinct devices")
        if not all(0 < part < float("inf") for part in shares):
            raise ValueError("GPU tensor proportions must be finite and positive")
    else:
        raise ValueError("Only none or conditional layer split is reviewed")
    return settings


def command_for_profile(values):
    validate_profile(values)
    if not re.fullmatch(r"[^\s]+@sha256:[a-f0-9]{64}", values.get("QWEN_RUNTIME_IMAGE") or ""):
        raise ValueError("Supply an operator-verified image pinned by sha256 digest")
    filename = values.get("QWEN_GGUF") or ""
    if not filename.endswith(".gguf") or any(part in filename for part in ("/", "\\", "..", "$")):
        raise ValueError("Supply the verified GGUF basename, without path traversal")
    if not values.get("QWEN_MODELS_DIR"):
        raise ValueError("Supply the existing read-only model directory")
    if not values.get("QWEN__MODEL"):
        raise ValueError("Supply the API/server model alias")
    if int(values["QWEN_GPU_LAYERS"]):
        keys = (
            ("QWEN_GPU_ID_1", "QWEN_GPU_ID_2")
            if values["QWEN_SPLIT_MODE"] == "layer"
            else ("QWEN_GPU_ID",)
        )
        ids = [values.get(key) or "" for key in keys]
        if len(set(ids)) != len(ids) or any(
            not re.fullmatch(r"GPU-[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}", uuid)
            for uuid in ids
        ):
            raise ValueError("Supply distinct full GPU UUIDs from the actual inventory")

    def substitute(match):
        name, operator, argument = match.groups()
        value = values.get(name)
        if value:
            return value
        if operator == ":-":
            return argument
        raise ValueError(f"Missing required environment variable: {name}")

    template = yaml.safe_load((INFRA / "compose.qwen.resources.yaml").read_text(encoding="utf-8"))
    if set(template["services"]) != {"qwen"}:
        raise ValueError("Resource override must only configure the NLP service")
    command = [
        ENV_EXPRESSION.sub(substitute, arg) for arg in template["services"]["qwen"]["command"]
    ]
    if any("${" in arg for arg in command):
        raise ValueError("Unresolved Compose interpolation")
    flags = {arg for arg in command if arg.startswith("--")}
    if not flags <= REFERENCE_FLAGS:
        raise ValueError("Unreviewed runtime flags")
    return command


def check_help(command, help_text):
    supported = set(re.findall(r"(?<![\w-])--[a-z][a-z0-9-]*\b", help_text))
    missing = sorted({arg for arg in command if arg.startswith("--")} - supported)
    if missing:
        raise ValueError("Installed --help lacks flags: " + ", ".join(missing))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=PROFILES, required=True)
    parser.add_argument("--site-env", type=Path)
    parser.add_argument("--help-file", type=Path)
    args = parser.parse_args()
    try:
        values = load_env(INFRA / "qwen-profiles" / f"{args.profile}.env.example")
        if args.site_env:
            values.update(load_env(args.site_env))
        settings = validate_profile(values)
        result = {
            "profile": args.profile,
            "reference": REFERENCE,
            "context_tokens": settings.context_tokens,
            "output_tokens": settings.max_tokens,
            "hardware_fit": "not measured; operator admission required",
            "installed_flag_names": "not checked",
        }
        if args.site_env:
            command = command_for_profile(values)
            if args.help_file:
                check_help(command, args.help_file.read_text(encoding="utf-8"))
                result["installed_flag_names"] = (
                    "checked; values and backend still require a smoke test"
                )
            result["argv"] = command
        elif args.help_file:
            raise ValueError("--help-file requires --site-env to render the selected command")
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (ValueError, KeyError, OSError, yaml.YAMLError) as exc:
        # Do not echo arbitrary env contents, document text or model responses.
        detail = (
            str(exc) if type(exc) is ValueError else "check the profile, site env and input files"
        )
        parser.exit(2, f"Profile validation failed ({type(exc).__name__}): {detail}\n")


if __name__ == "__main__":
    main()
