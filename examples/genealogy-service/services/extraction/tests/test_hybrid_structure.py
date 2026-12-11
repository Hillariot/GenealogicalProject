"""Structured OCR integration with fixed model replies; no real inference or network."""

import re
import socket
from unittest.mock import Mock

import pytest
from genealogy_extraction.core import ExtractionRequest, ExtractionResult
from genealogy_extraction.hybrid.hybrid_adaptive import AdaptiveHybridExtractor
from genealogy_extraction.hybrid.hybrid_batch import BatchResult, eligible, extract_batch
from genealogy_extraction.hybrid.hybrid_extractor import HybridQwenExtractor
from genealogy_extraction.hybrid.hybrid_reuse import HybridReuseSettings
from genealogy_extraction.qwen import QwenContextExceeded, QwenSettings
from genealogy_ocr.layout import PageLayout, TextArea
from genealogy_ocr.result import OCRFragment
from genealogy_ocr.structure import attach_structure


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Structured Hybrid tests must not use the network")

    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)


def source(*, explicit=True, heading=True):
    texts, boxes, areas = [], [], []
    if heading:
        texts.append("ГОРОДСКИЕ ИЗВЕСТИЯ")
        boxes.append((10, 5, 490, 20))
        areas.append(TextArea("heading", (5, 0, 495, 25), (boxes[0],), column_span=2))
    for column in range(2):
        x = 10 + column * 250
        local = []
        for article in range(4):
            name = ["Иванов", "Петров", "Сидоров", "Кузнецов"][article]
            for line, text in enumerate(
                [
                    f"Корреспондент {name} сообщил",
                    f"об итогах работы номер {column * 4 + article + 1}.",
                ]
            ):
                box = (x, 40 + article * 50 + line * 20, x + 220, 55 + article * 50 + line * 20)
                texts.append(text)
                boxes.append(box)
                local.append(box)
        areas.append(TextArea("column", (x, 30, x + 230, 250), tuple(local), column=column))
    output = attach_structure(
        {
            "text": "\n".join(texts),
            "fragments": [{"text": t, "bbox": list(b)} for t, b in zip(texts, boxes, strict=True)],
        },
        PageLayout("ready", (510, 270), tuple(areas)),
        "newspaper",
        "rapidocr",
    )
    metadata = output["document_structure"]
    if explicit:
        for column in range(2):
            ids = [m["fragment_id"] for m in metadata["fragments"] if m["column"] == column]
            for article in range(4):
                rid = f"article-{column}-{article}"
                group = ids[article * 2 : article * 2 + 2]
                metadata["records"].append(
                    {
                        "record_id": rid,
                        "status": "candidate",
                        "evidence": "explicit_number_anchor",
                        "fragment_ids": group,
                    }
                )
                for member in metadata["fragments"]:
                    if member["fragment_id"] in group:
                        member["record_id"] = rid
    fragments = [
        OCRFragment(
            kind="block",
            fragment_id=f["fragment_id"],
            text=f["text"],
            bbox=f["bbox"],
            order=i,
            role="heading_candidate" if heading and i == 0 else None,
        )
        for i, f in enumerate(output["text_layout"])
    ]
    fragments.extend(
        OCRFragment(
            kind="line",
            fragment_id=f"fragment-{i:06d}",
            parent_id=f["parent_id"],
            text=f["text"],
            bbox=f["bbox"],
            order=i,
            role=f.get("role"),
        )
        for i, f in enumerate(output["fragments"])
    )
    return ExtractionRequest(
        document_id="doc",
        page_id="page",
        source_id="archive",
        input_version_id="ocr-v1",
        document_type="newspaper",
        page_number=1,
        text=output["text"],
        fragments=fragments,
        structure=metadata,
    )


def reply(payload):
    text = "\n".join(payload["segments"])
    names = re.findall(r"Иванов|Петров|Сидоров|Кузнецов", text)
    return {
        "mentions": [{"id": f"m{i}", "name": name, "quote": name} for i, name in enumerate(names)],
        "facts": [],
    }


def client(behavior=None):
    instance = Mock(settings=QwenSettings(context_tokens=4096, max_tokens=2048))

    def complete(instruction, payload, response_type):
        if behavior:
            custom = behavior(instruction, payload, response_type)
            if custom is not None:
                return response_type.model_validate(custom)
        if response_type is BatchResult:
            return BatchResult.model_validate(
                {"records": [{"record_id": r["record_id"], **reply(r)} for r in payload["records"]]}
            )
        return response_type.model_validate(reply(payload))

    instance.complete.side_effect = complete
    return instance


def adaptive(runtime, **kwargs):
    return AdaptiveHybridExtractor(
        runtime, max_reviews=0, min_batch_chars=1, min_batch_units=2, **kwargs
    )


def test_structured_columns_multiline_and_heading_preserve_backend_evidence():
    request = source()
    runtime = client()
    original = HybridQwenExtractor(runtime, max_reviews=0).extract(request)
    assert runtime.complete.call_count == 8
    runtime.complete.reset_mock()
    ext = adaptive(runtime)
    result = ext.extract(request)
    assert ext.selected_mode == "hybrid-v3"
    assert runtime.complete.call_count == 2
    assert len(result.mentions) == len(result.records) == 8
    assert original.model_dump(exclude={"limitations"}) == result.model_dump(
        exclude={"limitations"}
    )
    assert ExtractionResult.model_validate_json(result.model_dump_json()) == result
    assert result.locations and all(r.label.startswith("article-") for r in result.records)
    for call in runtime.complete.call_args_list:
        for record in call.args[1]["records"]:
            assert record["headers"] == ["ГОРОДСКИЕ ИЗВЕСТИЯ"]
            assert "ГОРОДСКИЕ" not in " ".join(record["segments"])
            assert len(record["structure"]["segments"][0]["fragment_ids"]) == 2
        columns = {r["structure"]["segments"][0]["column"] for r in call.args[1]["records"]}
        assert len(columns) == 1
    for location in result.locations:
        assert request.text[location.text_start : location.text_end] == location.fragment.text
        assert location.fragment in request.fragments


def test_column_scope_without_explicit_records_can_batch():
    request = source(explicit=False)
    # Paragraph boundaries are present in this source; column membership alone
    # must not invent article boundaries in the fixture without blank lines.
    request.text = request.text.replace("\n", "\n\n")
    for fragment in request.fragments:
        if fragment.kind == "block":
            fragment.text = fragment.text.replace("\n", "\n\n")
    runtime = client()
    ext = adaptive(runtime)
    units = ext._record_units(request)
    assert any(eligible(request, u) for u in units)
    single = HybridQwenExtractor(client(), max_reviews=0).extract(request)
    result = ext.extract(request)
    assert single.model_dump(exclude={"limitations"}) == result.model_dump(exclude={"limitations"})
    assert ext.batch_stats["batch_attempts"] > 0


def test_explicit_link_across_columns_is_kept_whole_but_not_batched():
    request = source(heading=False)
    meta = request.structure
    left, right = meta["records"][0], meta["records"][5]
    left["fragment_ids"].extend(right["fragment_ids"])
    for member in meta["fragments"]:
        if member.get("record_id") == right["record_id"]:
            member["record_id"] = left["record_id"]
    meta["records"].remove(right)
    runtime = client()
    ext = adaptive(runtime)
    units = ext._record_units(request)
    linked = next(u for u in units if u.part.label == left["record_id"])
    assert len(linked.ranges) == 2 and not linked.review_only
    assert not eligible(request, linked)
    result = ext.extract(request)
    assert len(result.mentions) == 8
    assert ExtractionResult.model_validate_json(result.model_dump_json()) == result
    assert any(
        "records" not in call.args[1] and len(call.args[1]["segments"]) == 2
        for call in runtime.complete.call_args_list
    )


@pytest.mark.parametrize(
    "mutation",
    ["ambiguous", "unassigned", "unknown_id", "overlap_records", "bad_column", "boundary"],
)
def test_invalid_structure_never_calls_model(mutation):
    request = source()
    meta = request.structure
    if mutation == "ambiguous":
        meta["status"] = "ambiguous"
    elif mutation == "unassigned":
        meta["assignment_status"] = "ambiguous"
    elif mutation == "unknown_id":
        meta["fragments"][1]["fragment_id"] = "missing"
    elif mutation == "overlap_records":
        meta["records"][1]["fragment_ids"].append(meta["records"][0]["fragment_ids"][0])
    elif mutation == "bad_column":
        meta["fragments"][1]["column"] = 100
    else:
        meta["fragments"][1]["boundary_status"] = "uncertain"
    runtime = client()
    result = adaptive(runtime).extract(request)
    runtime.complete.assert_not_called()
    assert not result.mentions and not result.facts
    assert result.records[0].uncertain


@pytest.mark.parametrize("where", ["native", "parent_block", "area", "member", "candidate"])
def test_review_required_fragments_stay_out_of_single_and_batch(where):
    request = source()
    forbidden = request.structure["records"][0]["fragment_ids"]
    if where == "native":
        next(
            f for f in request.fragments if f.fragment_id == forbidden[0]
        ).review_status = "review_required"
    elif where == "parent_block":
        next(
            f for f in request.fragments if f.kind == "block" and f.fragment_id == "block-1-2"
        ).review_status = "review_required"
    elif where == "area":
        request.structure["areas"][1]["review_status"] = "review_required"
    elif where == "member":
        next(m for m in request.structure["fragments"] if m["fragment_id"] == forbidden[0])[
            "review_status"
        ] = "review_required"
    else:
        request.structure["records"][0]["status"] = "ambiguous"
    runtime = client()
    result = adaptive(runtime).extract(request)
    withheld = [
        r
        for r in result.records
        if "review" in " ".join(r.issues) or "ambiguous_ocr_record" in r.issues
    ]
    assert withheld
    for call in runtime.complete.call_args_list:
        records = call.args[1].get("records", [call.args[1]])
        for record in records:
            ids = [
                fid
                for segment in record.get("structure", {}).get("segments", [])
                for fid in segment["fragment_ids"]
            ]
            assert not set(ids) & set(forbidden)


@pytest.mark.parametrize(
    "mutation", ["missing_box", "outside_area", "overlapping_areas", "spanning_member"]
)
def test_unsafe_geometry_falls_back_to_single_records(mutation):
    request = source(heading=False)
    if mutation == "missing_box":
        request.fragments[-1].bbox = None
    elif mutation == "outside_area":
        request.structure["areas"][0]["bbox"] = [0, 0, 1, 1]
    elif mutation == "overlapping_areas":
        request.structure["areas"][1]["bbox"] = request.structure["areas"][0]["bbox"][:]
    else:
        request.structure["fragments"][0]["column_span"] = 2
    runtime = client()
    ext = adaptive(runtime)
    units = ext._record_units(request)
    assert any(not eligible(request, u) and not u.review_only for u in units)
    result = ext.extract(request)
    assert result.mentions
    assert any("records" not in call.args[1] for call in runtime.complete.call_args_list)


def test_cross_column_batch_and_review_unit_cannot_bypass_plan():
    request = source()
    runtime = client()
    ext = adaptive(runtime)
    units = ext._record_units(request)
    with pytest.raises(ValueError, match="Incompatible"):
        extract_batch(runtime, request, [(1, units[0]), (5, units[4])])
    units[0].review_only = True
    with pytest.raises(ValueError, match="Ineligible"):
        extract_batch(runtime, request, [(1, units[0])])
    runtime.complete.assert_not_called()


@pytest.mark.parametrize("error", [QwenContextExceeded, ValueError])
def test_batch_failure_uses_original_single_record_proofs(error):
    def fail(_instruction, _payload, response_type):
        if response_type is BatchResult:
            raise error("test batch failure")

    runtime = client(fail)
    result = adaptive(runtime).extract(source())
    assert len(result.mentions) == 8
    assert sum("records" not in c.args[1] for c in runtime.complete.call_args_list) == 8


def test_structured_cache_and_memory_replay_same_source_proofs(tmp_path):
    request = source()
    runtime = client()
    ext = adaptive(
        runtime,
        reuse=HybridReuseSettings(
            cache_enabled=True,
            memory_enabled=True,
            cache_root=tmp_path / "cache",
            model_revision="fixed-test-weights",
        ),
    )
    first = ext.extract(request, user_id="alice")
    count = runtime.complete.call_count
    second = ext.extract(request, user_id="alice")
    assert runtime.complete.call_count == count == 2
    assert first.model_dump(exclude={"limitations"}) == second.model_dump(exclude={"limitations"})


@pytest.mark.parametrize(
    "kind,phrase",
    [
        ("newspaper", "Дата выпуска"),
        ("metric_book", "восприемников"),
        ("revision_list", "age_previous"),
    ],
)
def test_document_prompts_keep_current_evidence_and_dto(kind, phrase):
    request = ExtractionRequest(
        document_id="doc",
        page_id="page",
        source_id="archive",
        input_version_id="v1",
        text="Иванов выступил на собрании.",
        document_type=kind,
    )
    if kind == "metric_book":
        request.text = "Запись №1. Рождение\nРодившийся: Иванов"
    if kind == "revision_list":
        request.text = "Двор №1\nГлава: Иванов"
    runtime = client()
    result = HybridQwenExtractor(runtime, max_reviews=0).extract(request)
    assert result.mentions and phrase in runtime.complete.call_args.args[0]
    assert all(f.status == "proposed" for f in result.facts)
    assert ExtractionResult.model_validate_json(result.model_dump_json()) == result


@pytest.mark.parametrize("explicit", [True, False])
def test_heading_areas_work_without_native_block_roles_and_manual_heading_is_excluded(explicit):
    request = source(explicit=explicit)
    for fragment in request.fragments:
        if fragment.kind == "block":
            fragment.role = None  # Actual rapidocr text_layout does not mark block roles.
    if not explicit:
        request.text = request.text.replace("\n", "\n\n")
        for fragment in request.fragments:
            if fragment.kind == "block":
                fragment.text = fragment.text.replace("\n", "\n\n")
    runtime = client()
    ext = adaptive(runtime)
    result = ext.extract(request)
    assert result.mentions
    assert all(
        r["headers"] == ["ГОРОДСКИЕ ИЗВЕСТИЯ"]
        for c in runtime.complete.call_args_list
        for r in c.args[1].get("records", [c.args[1]])
    )
    request.structure["areas"][0]["review_status"] = "review_required"
    runtime.complete.reset_mock()
    result = ext.extract(request)
    assert result.mentions
    assert all("ГОРОДСКИЕ" not in str(c.args[1]) for c in runtime.complete.call_args_list)
    assert any("review" in " ".join(record.issues) for record in result.records)


def test_word_membership_and_layout_lines_retain_native_locations():
    request = source()
    mapping = {m["fragment_id"]: m for m in request.structure["fragments"]}
    converted, words, members = {}, [], []
    for fragment in request.fragments:
        if fragment.kind != "line":
            continue
        old_id = fragment.fragment_id
        record = mapping[old_id]
        converted[old_id] = []
        pieces = fragment.text.split()
        x1, y1, x2, y2 = fragment.bbox
        for index, text in enumerate(pieces):
            fid = f"word-{len(words)}"
            converted[old_id].append(fid)
            words.append(
                OCRFragment(
                    kind="word",
                    fragment_id=fid,
                    parent_id="layout-" + old_id,
                    order=len(words),
                    text=text,
                    bbox=(
                        x1 + (x2 - x1) * index // len(pieces),
                        y1,
                        x1 + (x2 - x1) * (index + 1) // len(pieces),
                        y2,
                    ),
                    role=fragment.role,
                )
            )
            members.append({**record, "fragment_id": fid})
        fragment.fragment_id = "layout-" + old_id
    request.structure["fragments"] = members
    for record in request.structure["records"]:
        record["fragment_ids"] = [fid for old in record["fragment_ids"] for fid in converted[old]]
    request.fragments.extend(words)
    single = HybridQwenExtractor(client(), max_reviews=0).extract(request)
    runtime = client()
    result = adaptive(runtime).extract(request)
    assert len(result.mentions) == 8
    assert runtime.complete.call_count == 2
    assert result.model_dump(exclude={"limitations"}) == single.model_dump(exclude={"limitations"})
    assert any(location.fragment.kind == "word" for location in result.locations)
    assert all(
        r["headers"] == ["ГОРОДСКИЕ ИЗВЕСТИЯ"]
        for c in runtime.complete.call_args_list
        for r in c.args[1]["records"]
    )


def test_heading_quote_and_neighbor_record_quote_are_rejected_before_fallback():
    def contaminate(_instruction, payload, response_type):
        if response_type is not BatchResult:
            return None
        records = [{"record_id": r["record_id"], **reply(r)} for r in payload["records"]]
        records[0]["mentions"].extend(
            [
                {"id": "heading", "name": "ИЗВЕСТИЯ", "quote": "ГОРОДСКИЕ ИЗВЕСТИЯ"},
                {"id": "neighbor", "name": "Петров", "quote": "Петров"},
            ]
        )
        return {"records": records}

    runtime = client(contaminate)
    result = adaptive(runtime).extract(source())
    assert len(result.mentions) == 8
    assert not any(m.original_text == "ИЗВЕСТИЯ" for m in result.mentions)
    assert sum("records" not in c.args[1] for c in runtime.complete.call_args_list) == 2


def test_new_local_heading_replaces_previous_heading_for_later_records():
    request = source(heading=False)
    lines = [f for f in request.fragments if f.kind == "line"]
    headers = []
    for index, (text, top) in enumerate([("ПЕРВАЯ РУБРИКА", 25), ("ВТОРАЯ РУБРИКА", 128)]):
        fid, aid = f"heading-{index}", f"heading-area-{index}"
        box = [10, top, 240, top + 8]
        headers.append(
            OCRFragment(
                kind="line", fragment_id=fid, text=text, order=0, bbox=box, role="heading_candidate"
            )
        )
        request.structure["areas"].append(
            {"area_id": aid, "kind": "heading", "bbox": box, "row": None, "column": 0}
        )
        request.structure["fragments"].append(
            {"fragment_id": fid, "area_id": aid, "row": None, "column": 0, "record_id": None}
        )
    ordered = [headers[0], *lines[:4], headers[1], *lines[4:]]
    for index, fragment in enumerate(ordered):
        fragment.order = index
    request.fragments.extend(headers)
    request.text = "\n".join(f.text for f in ordered)
    runtime = client()
    result = adaptive(runtime).extract(request)
    assert len(result.mentions) == 8
    seen = {}
    for call in runtime.complete.call_args_list:
        for record in call.args[1].get("records", [call.args[1]]):
            seen[record["structure"]["record_id"]] = record["headers"]
    assert seen["article-0-0"] == ["ПЕРВАЯ РУБРИКА"]
    assert seen["article-0-1"] == ["ПЕРВАЯ РУБРИКА"]
    assert seen["article-0-2"] == ["ВТОРАЯ РУБРИКА"]
    assert seen["article-0-3"] == ["ВТОРАЯ РУБРИКА"]
    assert seen["article-1-0"] == []
