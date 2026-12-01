"""Synthetic structure fixtures; no model, historical approval, GPU or network."""

import copy

import pytest
from genealogy_ocr import adapters
from genealogy_ocr.api import OCRService, PageRequest
from genealogy_ocr.contracts import Profile
from genealogy_ocr.data import HumanReview, Result, Sample, digest_file, reference_digest
from genealogy_ocr.generative import STRICT_PROMPT
from genealogy_ocr.layout import (
    LayoutSettings,
    LayoutUnavailable,
    PageLayout,
    TextArea,
    detect_layout,
    prepare_layout_raster,
    recognize_lines,
)
from genealogy_ocr.newspaper import restore_geometry
from genealogy_ocr.result import OCRPageResult
from genealogy_ocr.structure import attach_structure
from PIL import Image, ImageDraw

from devbridge.storage import LocalStorage


def ink_line(draw, x, y, width, color=0):
    # Separate narrow strokes: structure fixture, not a purported historical scan.
    for left in range(x, x + width - 2, 5):
        draw.rectangle((left, y, left + 2, y + 7), fill=color)
    return (x, y, left + 3, y + 8)


def columns(widths=(95, 95), heading=False, stagger=0):
    image = Image.new("L", (sum(widths) + 35 * len(widths), 180), 255)
    draw = ImageDraw.Draw(image)
    boxes = []
    if heading:
        boxes.append(ink_line(draw, 12, 8, image.width - 24))
    x = 12
    for column, width in enumerate(widths):
        boxes.extend(ink_line(draw, x, 35 + row * 22 + column * stagger, width) for row in range(5))
        x += width + 35
    return image, boxes


def table(*, missing=None, horizontal_only=False):
    image = Image.new("L", (280, 190), 255)
    draw = ImageDraw.Draw(image)
    xs, ys = [10, 100, 265], [10, 60, 120, 180]
    for y in ys:
        draw.line((10, y, 265, y), fill=0)
    if not horizontal_only:
        for x in xs:
            draw.line((x, 10, x, 180), fill=0)
    if missing == "vertical":
        draw.line((100, 61, 100, 119), fill=255)
    elif missing == "horizontal":
        draw.line((11, 120, 99, 120), fill=255)
    elif missing == "weak":
        draw.line((100, 61, 100, 100), fill=255)
    boxes = []
    for top in (22, 75, 135):
        boxes += [ink_line(draw, 22, top, 60), ink_line(draw, 125, top, 115)]
        boxes.append(ink_line(draw, 125, top + 16, 105))
    return image, boxes


def payload(boxes, texts=None):
    texts = texts or [f"literal-{i}" for i in range(len(boxes))]
    return {
        "text": "\n".join(texts),
        "device": "cpu",
        "engine_version": "synthetic",
        "fragments": [
            {"text": text, "bbox": list(box)} for box, text in zip(boxes, texts, strict=True)
        ],
    }


@pytest.mark.parametrize(
    "widths,heading,stagger",
    [
        ((95, 95), False, 0),
        ((60, 180), False, 5),
        ((65, 110, 75), False, 3),
        ((75, 165), True, 2),
        ((180,), False, 0),
    ],
)
def test_columns_heading_and_single_column(widths, heading, stagger):
    image, _ = columns(widths, heading, stagger)
    layout = detect_layout(image, "newspaper")
    assert layout.status == "ready", layout.reason
    body = [a for a in layout.areas if a.kind != "heading"]
    assert len({a.column for a in body}) == len(widths)
    assert [a.bbox[0] for a in body] == sorted(a.bbox[0] for a in body)
    assert all(len(a.lines) == 5 for a in body)
    if heading:
        assert layout.areas[0].kind == "heading"
    assert layout == detect_layout(image, "newspaper")


@pytest.mark.parametrize("category", ["metric_book", "revision_list"])
@pytest.mark.parametrize("missing", [None, "vertical", "horizontal"])
def test_table_cells_and_multiline_spans(category, missing):
    image, boxes = table(missing=missing)
    layout = detect_layout(image, category)
    assert layout.status == "ready", layout.reason
    assert {a.row for a in layout.areas} == {0, 1, 2}
    assert any(len(a.lines) > 1 for a in layout.areas)
    if missing == "vertical":
        assert any(
            a.column_span == 2 and a.boundary_status == "spanning_candidate" for a in layout.areas
        )
    elif missing == "horizontal":
        assert any(a.row_span == 2 for a in layout.areas)
    else:
        assert len(layout.areas) == 6
        assert [(a.row, a.column) for a in layout.areas] == [
            (r, c) for r in range(3) for c in range(2)
        ]
    result = attach_structure(payload(boxes), layout, category)
    assert result["document_structure"]["assignment_status"] == "assigned"
    assert sorted(f["text"] for f in result["fragments"]) == sorted(
        f["text"] for f in payload(boxes)["fragments"]
    )
    for member in result["document_structure"]["fragments"]:
        if member["row_span"] > 1:
            assert member["record_id"] is None


def test_incomplete_table_keeps_rows_without_invented_columns():
    image, boxes = table(horizontal_only=True)
    layout = detect_layout(image, "revision_list")
    assert layout.status == "ready"
    assert all(a.kind == "row" and a.column is None for a in layout.areas)
    structured = attach_structure(payload(boxes), layout, "revision_list")["document_structure"]
    assert len(structured["records"]) == 3
    assert all(r["status"] == "candidate" for r in structured["records"])


def test_weak_border_preserves_uncertainty_and_native_text():
    image, boxes = table(missing="weak")
    layout = detect_layout(image, "metric_book")
    assert layout.status == "ambiguous"
    assert layout.areas  # retain candidate geometry for review
    source = payload(boxes)
    actual = attach_structure(source, layout, "metric_book")
    assert actual["text"] == source["text"]
    assert actual["fragments"] == source["fragments"]
    assert actual["document_structure"]["assignment_status"] == "unavailable"
    original_metadata = layout.metadata()
    actual["document_structure"]["separator_ranges"]["coordinate_space"] = "test mutation"
    assert layout.metadata() == original_metadata


def test_numbered_records_span_lines_without_guessing_boundaries():
    boxes = [(10, y, 180, y + 8) for y in (10, 30, 50, 80, 100)]
    layout = PageLayout("ready", (200, 130), (TextArea("block", (10, 10, 180, 108), tuple(boxes)),))
    texts = ["Заголовокъ", "№ 12 Іоаннъ Ѳедоровъ", "продолженіе ѣ ѵ", "Дворъ 14", "другая строка"]
    source = payload(boxes, texts)
    actual = attach_structure(source, layout, "revision_list")
    records = actual["document_structure"]["records"]
    assert [r["marker"] for r in records] == ["№ 12", "Дворъ 14"]
    assert [len(r["fragment_ids"]) for r in records] == [2, 2]
    assert actual["document_structure"]["fragments"][0]["record_id"] is None
    assert [f["text"] for f in actual["fragments"]] == texts
    unnumbered = attach_structure(payload(boxes), layout, "metric_book")["document_structure"]
    assert unnumbered["records"] == [] and unnumbered["record_status"] == "unresolved"


def test_unavailable_or_crossing_native_geometry_never_gets_fabricated():
    image, boxes = columns()
    layout = detect_layout(image, "newspaper")
    source = payload(boxes)
    source["fragments"][0]["bbox"] = None
    actual = attach_structure(source, layout, "newspaper")
    assert actual["text"] == source["text"] and actual["fragments"] == source["fragments"]
    assert actual["document_structure"]["assignment_status"] == "ambiguous"
    assert actual["document_structure"]["fragments"] == []
    source["fragments"][0]["bbox"] = [12, 35, image.width - 12, 43]
    assert (
        attach_structure(source, layout, "newspaper")["document_structure"]["assignment_status"]
        == "ambiguous"
    )


def test_analysis_illumination_and_skew_are_optional_and_bounded():
    image, _ = columns((180,))
    source = image.tobytes()
    same, inverse, _ = prepare_layout_raster(image, LayoutSettings())
    assert same.tobytes() == source and inverse is None
    tilted = image.rotate(2, expand=True, fillcolor=255).convert("RGB")
    prepared, inverse, evidence = prepare_layout_raster(tilted, LayoutSettings(auto_deskew=True))
    assert inverse is not None
    assert abs(evidence["deskew_degrees"] + 2) <= 0.5
    assert image.tobytes() == source
    # Uneven light with faint ink; only the analysis copy is thresholded.
    faint = Image.new("L", image.size)
    faint.putdata(
        [
            180 + x // 5 - (35 if image.getpixel((x, y)) == 0 else 0)
            for y in range(image.height)
            for x in range(image.width)
        ]
    )
    draw = ImageDraw.Draw(faint)
    for x, y in ((2, 4), (190, 25), (195, 160)):
        draw.point((x, y), fill=90)
    assert (
        detect_layout(faint, "newspaper", LayoutSettings(adaptive_threshold=True)).status == "ready"
    )
    assert prepared.size[0] >= tilted.width


def test_line_ocr_preserves_archaic_text_and_original_coordinates():
    image, _ = columns((180,))
    layout = detect_layout(image, "newspaper")
    text = "ѣ і ѳ ѵ конечныйъ"
    actual = recognize_lines(layout, image, lambda crop: {"text": text, "device": "cpu"}, "cpu")
    assert all(f["text"] == text for f in actual["fragments"])
    assert [tuple(f["bbox"]) for f in actual["fragments"]] == [
        box for area in layout.areas for box in area.lines
    ]
    assert all(letter in STRICT_PROMPT for letter in "ѣіѳѵъ")


def test_public_pipeline_structure_and_restored_coordinates(tmp_path, monkeypatch):
    image, boxes = table()
    image.save(tmp_path / "scan.png")
    before = (tmp_path / "scan.png").read_bytes()
    monkeypatch.setattr(adapters, "weight_inventory", lambda *a: (tmp_path, {}))
    # Native provider deliberately returns interleaved cells in source coordinates.
    native = payload(boxes, [f"ѣ-{i} і ѳ ѵ ъ" for i in range(len(boxes))])
    monkeypatch.setattr(adapters, "python_backend", lambda *a: copy.deepcopy(native))
    request = PageRequest(
        processing_id="fixture",
        source_ids={"source_id": "s", "document_id": "d", "page_id": "p"},
        image_id="scan",
        image={
            "path": "scan.png",
            "sha256": digest_file(tmp_path / "scan.png"),
            "width": image.width,
            "height": image.height,
        },
        document_type="metric_book",
        page_number=1,
        synthetic=True,
        model="fixture",
        source={"description": "Artificial structure test"},
    )
    profile = Profile(adapter={"engine": "rapidocr", "weights": "local", "layout": {}})
    outcome = OCRService(tmp_path, tmp_path, {"fixture": profile}).recognize_page(request)
    actual = outcome.to_ocr_page_result()
    assert actual.status == "completed"
    assert actual.structure["assignment_status"] == "assigned"
    assert {f.fragment_id for f in actual.fragments if f.kind == "line"} == {
        m["fragment_id"] for m in actual.structure["fragments"]
    }
    assert OCRPageResult.model_validate_json(actual.model_dump_json()) == actual
    assert (tmp_path / "scan.png").read_bytes() == before
    mapped = copy.deepcopy(outcome.attempts[-1].result.configuration)
    transformed = {"fragments": [], "document_structure": mapped["document_structure"]}
    expected = list(transformed["document_structure"]["areas"][0]["bbox"])
    restore_geometry(transformed, (1, 0, 3, 0, 1, 4), image.width + 3, image.height + 4)
    assert transformed["document_structure"]["areas"][0]["bbox"] == [
        expected[0] + 3,
        expected[1] + 4,
        expected[2] + 3,
        expected[3] + 4,
    ]
    assert transformed["document_structure"]["image_size"] == [image.width + 3, image.height + 4]


def test_native_words_keep_line_parents_and_error_identity():
    image, boxes = columns((180,))
    layout = detect_layout(image, "newspaper")
    native = payload(list(reversed(boxes)), [f"ѣ{i}" for i in range(len(boxes))])
    native["errors"] = [
        {"code": "fixture_error", "message": "synthetic", "region_id": "fragment-000000"}
    ]
    actual = attach_structure(native, layout, "newspaper", "tesseract")
    assert actual["errors"][0]["region_id"] == "fragment-000004"
    assert all(f["parent_id"].startswith("line-") for f in actual["fragments"])
    assert [f["bbox"] for f in actual["fragments"]] == [list(box) for box in boxes]


def test_unruled_cells_do_not_imply_record_links():
    boxes = [(10, 10, 70, 18), (110, 10, 180, 18), (10, 30, 70, 38), (110, 30, 180, 38)]
    areas = (
        TextArea("row", (10, 10, 180, 18), tuple(boxes[:2])),
        TextArea("row", (10, 30, 180, 38), tuple(boxes[2:])),
    )
    actual = attach_structure(
        payload(boxes, ["№ 1", "чужая запись", "№ 2", "другой текст"]),
        PageLayout("ready", (200, 50), areas),
        "metric_book",
    )
    assert actual["document_structure"]["record_status"] == "unresolved"
    assert not actual["document_structure"]["records"]


def test_ambiguous_line_layout_refuses_inference():
    image, _ = columns()
    layout = PageLayout("ambiguous", image.size, reason="synthetic uncertainty")
    with pytest.raises(LayoutUnavailable):
        recognize_lines(
            layout, image, lambda crop: pytest.fail("must not recognize ambiguous crops"), "cpu"
        )


def test_downscaled_analysis_returns_full_resolution_coordinates():
    image, _ = columns((110, 220, 100))
    image = image.resize((image.width * 4, image.height * 4), Image.Resampling.NEAREST)
    layout = detect_layout(image, "newspaper")
    assert layout.status == "ready"
    assert len({a.column for a in layout.areas}) == 3
    assert layout.image_size == image.size
    assert max(a.bbox[2] for a in layout.areas) > 1600
    assert all(
        0 <= box[0] < box[2] <= image.width and 0 <= box[1] < box[3] <= image.height
        for a in layout.areas
        for box in a.lines
    )


@pytest.mark.parametrize("category", ["newspaper", "metric_book", "revision_list"])
def test_b061_evaluates_synthetic_order_before_and_after(tmp_path, category):
    pytest.importorskip("jiwer")
    from experiments.ocr_evaluation.evaluate import (
        EvaluationConfig,
        evaluate_dataset,
        export_report,
    )

    if category == "newspaper":
        image, boxes = columns()
        ordered = [list(range(5)), list(range(5, 10))]
    else:
        image, boxes = table()
        # Add second left-cell lines to distinguish row-wise from cell-wise order.
        draw = ImageDraw.Draw(image)
        for top in (22, 75, 135):
            boxes.append(ink_line(draw, 22, top + 16, 55))
        ordered = [[3 * r, 9 + r] for r in range(3)]
        ordered = [
            group for r, left in enumerate(ordered) for group in (left, [3 * r + 1, 3 * r + 2])
        ]
    texts = [f"синтетика-{i} ѣ і ѳ ѵ ъ" for i in range(len(boxes))]
    reference = "\n\n".join("\n".join(texts[i] for i in group) for group in ordered)
    native_order = sorted(range(len(boxes)), key=lambda i: (boxes[i][1], boxes[i][0]))
    native = payload([boxes[i] for i in native_order], [texts[i] for i in native_order])
    structured = attach_structure(native, detect_layout(image, category), category)
    assert structured["text"] == reference
    store = LocalStorage(tmp_path)
    image.save(tmp_path / "synthetic.png")
    sample = Sample(
        schema_version="1.0",
        image_id="synthetic-page",
        document_type=category,
        synthetic=True,
        page_number=1,
        image={
            "path": "synthetic.png",
            "sha256": digest_file(tmp_path / "synthetic.png"),
            "width": image.width,
            "height": image.height,
        },
        source={"description": "Artificial order comparison, not real OCR"},
        language="ru",
        script="printed",
        orthography="prereform",
        quality={"assessment": "good"},
        transcript={"status": "draft", "original_text": reference},
    )
    sample.transcript.status = "approved"
    sample.transcript.review = HumanReview(
        reviewer_id="synthetic-fixture",
        checked_at="2026-12-01T12:00:00+04:00",
        decision="approved",
        content_sha256=reference_digest(sample),
    )
    store.write(f"samples/{category}/{sample.image_id}.json", sample.model_dump(mode="json"))
    for label, response in (("before", native), ("after", structured)):
        result = Result(
            schema_version="1.0",
            engine="synthetic-layout-test",
            model_id="synthetic-fixture",
            model_version="test-only",
            image_id=sample.image_id,
            image_sha256=sample.image.sha256,
            synthetic=True,
            recognized_text=response["text"],
            regions=[],
            runtime={"seconds": 0, "includes_model_loading": False},
            device={"kind": "cpu", "name": "no model executed"},
            configuration={
                "variant": label,
                "document_structure": response.get("document_structure"),
            },
            status="success",
            errors=[],
        )
        store.write(f"results/{label}.json", result.model_dump(mode="json"))
    report = evaluate_dataset(
        tmp_path, [tmp_path / "results"], EvaluationConfig(include_synthetic=True)
    )
    summaries = {m["configuration"]["variant"]: m["summary"] for m in report["models"]}
    assert summaries["before"]["metrics"]["diplomatic"]["cer"]["rate"] > 0
    assert summaries["after"]["metrics"]["diplomatic"]["cer"]["rate"] == 0
    assert len(report["quality_comparisons"][0]["shared_units"]) == 1
    export_report(report, tmp_path / "synthetic-report", markdown=True)
    assert "Synthetic" in (tmp_path / "synthetic-report/report.md").read_text(encoding="utf-8")
