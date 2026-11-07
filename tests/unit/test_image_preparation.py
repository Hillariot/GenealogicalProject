"""Library-backed image operations on small artificial fixtures, entirely offline."""

import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("cv2", reason="Install experiments/image_preparation/requirements.txt")
pytest.importorskip("PIL")
import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

from devbridge.storage import LocalStorage  # noqa: E402
from experiments.image_preparation.prepare import (  # noqa: E402
    Batch,
    Config,
    Page,
    Variant,
    prepare,
    sha256,
)


def save(root, name, image, format="PNG", **kwargs):
    stream = io.BytesIO()
    image.save(stream, format=format, **kwargs)
    LocalStorage(root).write_bytes(name, stream.getvalue())
    return stream.getvalue()


def run(tmp_path, image=None, variants=None, regions=None, **config):
    if image is None:
        image = Image.fromarray(np.tile(np.arange(64, dtype=np.uint8) + 90, (48, 1)))
    raw = save(tmp_path, "input.png", image)
    batch = Batch(pages=[Page(image_id="test-page", path="input.png", regions=regions or [])])
    cfg = Config(variants=variants or [Variant(name="original", kind="original")], **config)
    output = tmp_path / "output"
    result = prepare(batch, cfg, tmp_path, output)
    assert (tmp_path / "input.png").read_bytes() == raw
    return result, output


@pytest.mark.parametrize("format,suffix", [("JPEG", "jpg"), ("PNG", "png"), ("TIFF", "tiff")])
def test_original_is_exact_copy_and_has_provenance(tmp_path, format, suffix):
    raw = save(tmp_path, "source." + suffix, Image.new("RGB", (32, 24), "white"), format)
    batch = Batch(pages=[Page(image_id="original-001", path="source." + suffix)])
    config = Config(variants=[Variant(name="original", kind="original")])
    output = tmp_path / "output"
    summary = prepare(batch, config, tmp_path, output)
    assert summary["status"] == "success"
    meta_path = output / summary["pages"][0]["artifacts"][0]
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert (output / meta["output"]["path"]).read_bytes() == raw
    assert meta["source"]["sha256"] == meta["output"]["sha256"] == sha256(raw)
    assert meta["source"]["image_id"] == "original-001"
    assert summary["libraries"]["pillow"] and summary["libraries"]["opencv"]
    assert (tmp_path / ("source." + suffix)).read_bytes() == raw


@pytest.mark.parametrize("method", ["otsu", "adaptive"])
def test_binarization_outputs_only_binary_levels(tmp_path, method):
    summary, output = run(
        tmp_path, variants=[Variant(name="binary", binarization={"method": method})]
    )
    assert summary["status"] == "success"
    with Image.open(output / "test-page/binary/page.png") as image:
        assert image.mode == "L"
        assert set(np.asarray(image).flat) <= {0, 255}


def test_variants_are_independent_and_no_operations_are_implicit(tmp_path):
    variants = [
        Variant(name="contrast", contrast_factor=2),
        Variant(name="identity"),
        Variant(name="scaled", scale=2, interpolation="nearest"),
    ]
    summary, output = run(tmp_path, variants=variants)
    assert summary["status"] == "success"
    with Image.open(tmp_path / "input.png") as original:
        with Image.open(output / "test-page/identity/page.png") as identity:
            assert np.array_equal(np.asarray(original.convert("RGB")), np.asarray(identity))
        with Image.open(output / "test-page/scaled/page.png") as scaled:
            assert scaled.size == (128, 96)
            assert scaled.getpixel((20, 20)) == original.convert("RGB").getpixel((10, 10))
        with Image.open(output / "test-page/contrast/page.png") as contrast:
            assert np.ptp(np.asarray(contrast)) > np.ptp(np.asarray(original))


def test_median_filter_removes_isolated_noise(tmp_path):
    pixels = np.full((32, 32), 255, dtype=np.uint8)
    pixels[16, 16] = 0
    summary, output = run(
        tmp_path, Image.fromarray(pixels), [Variant(name="denoise", denoise_kernel=3)]
    )
    assert summary["status"] == "success"
    with Image.open(output / "test-page/denoise/page.png") as image:
        assert image.getpixel((16, 16)) == (255, 255, 255)


def test_rotation_moves_mark_and_inverse_mapping_is_valid(tmp_path):
    image = Image.new("RGB", (40, 40), "white")
    image.putpixel((10, 20), (0, 0, 0))
    summary, output = run(
        tmp_path, image, [Variant(name="rotate", rotation_deg=90, interpolation="nearest")]
    )
    assert summary["status"] == "success"
    with Image.open(output / "test-page/rotate/page.png") as rotated:
        assert rotated.getpixel((20, 29)) == (0, 0, 0)
        assert rotated.getpixel((10, 20)) == (255, 255, 255)
    meta = json.loads((output / "test-page/rotate/page.json").read_text())
    forward, inverse = np.array(meta["original_to_output"]), np.array(meta["output_to_original"])
    assert np.allclose(inverse @ forward, np.eye(3))
    assert np.allclose(forward @ [10, 20, 1], [20, 29, 1])


def test_manual_crop_uses_original_coordinates_and_preserves_order(tmp_path):
    regions = [{"region_id": "column", "bbox": [8, 4, 24, 20], "reading_order": 3}]
    summary, output = run(
        tmp_path,
        variants=[Variant(name="scale", scale=2, interpolation="nearest")],
        regions=regions,
    )
    assert summary["status"] == "success"
    meta = json.loads((output / "test-page/scale/regions/column.json").read_text())
    assert meta["region"] == regions[0]
    assert (meta["output"]["width"], meta["output"]["height"]) == (32, 32)
    assert np.allclose(np.array(meta["original_to_output"]) @ [8, 4, 1], [0.5, 0.5, 1])
    assert sha256((output / meta["output"]["path"]).read_bytes()) == meta["output"]["sha256"]


def test_transparency_is_composited_on_white(tmp_path):
    summary, output = run(
        tmp_path, Image.new("RGBA", (10, 10), (0, 0, 0, 0)), [Variant(name="rgb")]
    )
    assert summary["status"] == "success"
    with Image.open(output / "test-page/rgb/page.png") as image:
        assert image.getpixel((0, 0)) == (255, 255, 255)


def test_tiff_frame_is_selected_explicitly(tmp_path):
    raw = save(
        tmp_path,
        "pages.tiff",
        Image.new("L", (16, 16), 0),
        "TIFF",
        save_all=True,
        append_images=[Image.new("L", (16, 16), 200)],
    )
    batch = Batch(pages=[Page(image_id="second-page", path="pages.tiff", frame_index=1)])
    result = prepare(batch, Config(variants=[Variant(name="rgb")]), tmp_path, tmp_path / "output")
    assert result["status"] == "success"
    with Image.open(tmp_path / "output/second-page/rgb/page.png") as image:
        assert image.getpixel((0, 0)) == (200, 200, 200)
    assert (tmp_path / "pages.tiff").read_bytes() == raw


def test_corrupt_and_unsupported_files_fail_without_stopping_batch(tmp_path):
    LocalStorage(tmp_path).write_bytes("corrupt.jpg", b"not an image")
    save(tmp_path, "unsupported.gif", Image.new("RGB", (16, 16)), "GIF")
    save(tmp_path, "valid.png", Image.new("RGB", (16, 16)))
    batch = Batch(
        pages=[
            Page(image_id="bad", path="corrupt.jpg"),
            Page(image_id="unsupported", path="unsupported.gif"),
            Page(image_id="good", path="valid.png"),
        ]
    )
    result = prepare(
        batch,
        Config(variants=[Variant(name="original", kind="original")]),
        tmp_path,
        tmp_path / "output",
    )
    assert result["status"] == "failed"
    assert all(p["errors"] and not p["artifacts"] for p in result["pages"][:2])
    assert not result["pages"][2]["errors"] and result["pages"][2]["artifacts"]


@pytest.mark.parametrize(
    "page",
    [
        {"path": "missing.png"},
        {"path": "source.png", "frame_index": 2},
        {"path": "source.png", "expected_sha256": "0" * 64},
        {
            "path": "source.png",
            "regions": [{"region_id": "outside", "bbox": [0, 0, 100, 100], "reading_order": 0}],
        },
    ],
)
def test_invalid_source_or_geometry_is_reported(tmp_path, page):
    save(tmp_path, "source.png", Image.new("L", (16, 16)))
    result = prepare(
        Batch(pages=[Page(image_id="bad-page", **page)]),
        Config(variants=[Variant(name="rgb")]),
        tmp_path,
        tmp_path / "output",
    )
    assert result["status"] == "failed" and result["pages"][0]["errors"]


@pytest.mark.parametrize(
    "options",
    [
        {"denoise_kernel": 4},
        {"scale": 0},
        {"rotation_deg": float("nan")},
        {"kind": "original", "contrast_factor": 1.4},
        {"binarization": {"method": "adaptive", "block_size": 4}},
    ],
)
def test_invalid_operations_are_rejected(options):
    with pytest.raises(ValueError):
        Variant(name="bad", **options)


def test_limits_and_no_overwrite(tmp_path):
    result, output = run(tmp_path, variants=[Variant(name="big", scale=4)], max_pixels=4_000)
    assert result["status"] == "failed"
    before = (output / "manifest.json").read_bytes()
    with pytest.raises(FileExistsError):
        prepare(
            Batch(pages=[Page(image_id="test", path="input.png")]),
            Config(variants=[Variant(name="original", kind="original")]),
            tmp_path,
            output,
        )
    assert (output / "manifest.json").read_bytes() == before


def test_path_escape_and_duplicate_ids_are_rejected(tmp_path):
    with pytest.raises(ValueError):
        Page(image_id="test", path="../outside.png")
    page = Page(image_id="test", path="input.png")
    with pytest.raises(ValueError):
        Batch(pages=[page, page])
    with pytest.raises(ValueError):
        Config(variants=[Variant(name="same"), Variant(name="same")])


@pytest.mark.parametrize("command", ["page", "batch"])
def test_cli_on_synthetic_image(tmp_path, command):
    save(tmp_path, "source.png", Image.new("L", (16, 16), 100))
    LocalStorage(tmp_path).write(
        "config.json", {"variants": [{"name": "original", "kind": "original"}]}
    )
    LocalStorage(tmp_path).write(
        "batch.json", {"pages": [{"image_id": "test", "path": "source.png"}]}
    )
    args = [
        sys.executable,
        "-m",
        "experiments.image_preparation.prepare",
        command,
        "--input-root",
        str(tmp_path),
        "--output",
        str(tmp_path / "output"),
        "--config",
        str(tmp_path / "config.json"),
    ]
    args += (
        ["--image", "source.png", "--image-id", "test"]
        if command == "page"
        else ["--manifest", str(tmp_path / "batch.json")]
    )
    run = subprocess.run(
        args,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        cwd=Path(__file__).resolve().parents[2],
    )
    assert run.returncode == 0, run.stderr
    assert json.loads(run.stdout)["status"] == "success"
