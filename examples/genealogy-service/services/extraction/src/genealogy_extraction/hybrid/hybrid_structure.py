"""Adapt existing OCR membership validation to newspaper record/batch selection."""

from dataclasses import dataclass

from genealogy_extraction.records import _lines
from genealogy_extraction.segmentation import RecordUnit, _part_unit, structured_units
from genealogy_extraction.source_text import aligned_fragments


@dataclass
class StructuredNewspaperUnit(RecordUnit):
    batch_scope: tuple | None = None
    structure_hint: dict | None = None


def overlaps(bounds, other):
    return any(a < d and c < b for a, b in bounds for c, d in other)


def covered(text, bounds, ranges):
    return all(
        text[i].isspace() or any(c <= i < d for c, d in ranges)
        for a, b in bounds
        for i in range(a, b)
    )


def valid_box(box):
    return (
        isinstance(box, (tuple, list))
        and len(box) == 4
        and all(type(v) is int for v in box)
        and 0 <= box[0] < box[2]
        and 0 <= box[1] < box[3]
    )


def inside(box, area):
    return (
        valid_box(box)
        and valid_box(area)
        and (area[0] <= box[0] < box[2] <= area[2] and area[1] <= box[1] < box[3] <= area[3])
    )


def newspaper_structure(request, ordinary):
    """Use validated candidate groups; retain legacy newspaper splitting for column scopes."""
    validated = structured_units(request)
    if any(
        u.part.issues & {"invalid_ocr_structure", "unresolved_ocr_structure"} for u in validated
    ):
        return validated

    metadata = request.structure
    areas = {a["area_id"]: a for a in metadata["areas"]}
    members = {m["fragment_id"]: m for m in metadata["fragments"]}
    native = [(f, a, b) for f, a, b in aligned_fragments(request) if f.fragment_id in members]
    parents = {f.fragment_id: f for f in request.fragments if f.fragment_id}

    def requires_review(fragment):
        member = members[fragment.fragment_id]
        area = areas[member["area_id"]]
        if (
            member.get("review_status") is not None
            or area.get("review_status") is not None
            or area.get("boundary_status") == "uncertain"
        ):
            return True
        seen = set()
        current = fragment
        while current is not None:
            if current.review_status is not None or current.fragment_id in seen:
                return True
            seen.add(current.fragment_id)
            current = parents.get(current.parent_id)
        return False

    for unit in validated:
        if any(requires_review(f) and overlaps(unit.ranges, [(a, b)]) for f, a, b in native):
            unit.review_only = True
            unit.part.issues.add("newspaper_ocr_review_required")
    candidates = metadata["records"]
    explicit = bool(candidates) and any(c.get("evidence") != "column_scope" for c in candidates)
    selected = validated if explicit else ordinary

    def heading(fragment):
        area = areas[members[fragment.fragment_id]["area_id"]]
        return (
            area.get("kind") == "heading"
            or area.get("role") == "heading_candidate"
            or fragment.role is not None
        )

    headings = [(f, a, b) for f, a, b in native if heading(f)]
    heading_groups = []
    for line in _lines(request):
        refs = [(f, a, b) for f, a, b in headings if overlaps([(line.start, line.end)], [(a, b)])]
        ids = {members[f.fragment_id]["area_id"] for f, _, _ in refs}
        if (
            refs
            and len(ids) == 1
            and covered(request.text, [(line.start, line.end)], [(a, b) for _, a, b in refs])
        ):
            heading_groups.append((line, next(iter(ids)), refs))

    # Reuse source membership and geometry for local/spanning heading context.
    # A heading never expands the body's admissible evidence ranges.
    for unit in selected:
        if unit.review_only:
            continue
        if explicit:
            header_lines = [
                line
                for line in unit.part.lines
                if any(h.start <= line.start < line.end <= h.end for h, _, _ in heading_groups)
            ]
            if header_lines:
                unit.part.headers.extend(header_lines)
                unit.part.lines = [line for line in unit.part.lines if line not in header_lines]
                if not unit.part.lines:
                    unit.review_only = True
                    unit.part.issues.add("newspaper_heading_only")
                    continue
                unit.ranges = _part_unit(unit.part, request.text, set()).ranges
        headers = {
            (h.start, h.end): h
            for item in ordinary
            if overlaps(item.ranges, unit.ranges)
            for h in item.part.headers
            if not overlaps([(h.start, h.end)], unit.ranges)
        }
        headers.update({(h.start, h.end): h for h in unit.part.headers})
        headers = {
            key: h
            for key, h in headers.items()
            if not any(requires_review(f) and overlaps([key], [(a, b)]) for f, a, b in native)
        }
        body = [(f, a, b) for f, a, b in native if overlaps(unit.ranges, [(a, b)])]
        body_boxes = [f.bbox for f, _, _ in body if valid_box(f.bbox)]
        applicable = []
        for line, area_id, refs in heading_groups:
            area = areas[area_id]
            box = area.get("bbox")
            if (
                valid_box(box)
                and body_boxes
                and all(inside(f.bbox, box) and not requires_review(f) for f, _, _ in refs)
                and box[3] <= min(body_box[1] for body_box in body_boxes)
                and all(box[0] < body_box[2] and body_box[0] < box[2] for body_box in body_boxes)
            ):
                # The last heading over the same supplied column scopes replaces
                # older headings there; a spanning heading may coexist with a local one.
                scope = tuple(
                    sorted(
                        key
                        for key, body_area in areas.items()
                        if body_area.get("kind") in {"column", "block"}
                        and valid_box(body_area.get("bbox"))
                        and box[0] < body_area["bbox"][2]
                        and body_area["bbox"][0] < box[2]
                    )
                )
                applicable.append((scope, box[3], area_id, line))
        latest = {}
        for scope, bottom, area_id, _ in applicable:
            latest[scope] = max(latest.get(scope, (-1, "")), (bottom, area_id))
        chosen = {area_id for _, area_id in latest.values()}
        headers = {
            key: h
            for key, h in headers.items()
            if not any(
                overlaps([key], [(line.start, line.end)]) and area_id not in chosen
                for line, area_id, _ in heading_groups
            )
        }
        for _, _, area_id, line in applicable:
            if area_id in chosen:
                headers[(line.start, line.end)] = line
        unit.part.headers = [headers[k] for k in sorted(headers)]
    header_bounds = [(h.start, h.end) for u in selected for h in u.part.headers]
    selected = [
        u
        for u in selected
        if not (
            u.review_only
            and u.part.issues == {"unassigned_record_text"}
            and covered(request.text, u.ranges, header_bounds)
        )
    ]

    withheld = [
        u for u in validated if u.review_only and "unassigned_record_text" not in u.part.issues
    ]
    if not explicit:
        selected.extend(
            u for u in withheld if not any(overlaps(u.ranges, s.ranges) for s in selected)
        )
        selected.sort(key=lambda u: u.ranges[0][0])
    result = []
    for unit in selected:
        if any(overlaps(unit.ranges, u.ranges) for u in withheld):
            unit.review_only = True
            unit.part.issues.add("ambiguous_ocr_record")
        linked = [(f, a, b) for f, a, b in native if overlaps(unit.ranges, [(a, b)])]
        body_areas = {members[f.fragment_id]["area_id"] for f, _, _ in linked}
        # A reviewed fragment or area cannot enter inference through an explicit group.
        reviewed = any(requires_review(f) for f, _, _ in linked)
        if reviewed:
            unit.review_only = True
            unit.part.issues.add("newspaper_ocr_review_required")

        scope = None
        if (
            len(body_areas) == 1
            and linked
            and covered(request.text, unit.ranges, [(a, b) for _, a, b in linked])
            and all(any(c <= a < b <= d for c, d in unit.ranges) for _, a, b in linked)
        ):
            area_id = next(iter(body_areas))
            area = areas[area_id]
            # Geometry gates batching only; missing geometry falls back to one record.
            if (
                area.get("kind") in {"column", "block"}
                and area.get("boundary_status") != "uncertain"
                and area.get("row_span", 1) == 1
                and area.get("column_span", 1) == 1
                and not any(
                    other_id != area_id
                    and other.get("kind") in {"column", "block"}
                    and valid_box(area.get("bbox"))
                    and valid_box(other.get("bbox"))
                    and area["bbox"][0] < other["bbox"][2]
                    and other["bbox"][0] < area["bbox"][2]
                    and area["bbox"][1] < other["bbox"][3]
                    and other["bbox"][1] < area["bbox"][3]
                    for other_id, other in areas.items()
                )
                and all(
                    inside(f.bbox, area.get("bbox"))
                    and members[f.fragment_id].get("row_span", 1) == 1
                    and members[f.fragment_id].get("column_span", 1) == 1
                    for f, _, _ in linked
                )
            ):
                scope = (area_id, area.get("column"))

        hints = []
        for start, end in unit.ranges:
            refs = [members[f.fragment_id] for f, a, b in linked if start < b and a < end]
            cols = {r.get("column") for r in refs}
            rows = {r.get("row") for r in refs}
            hints.append(
                {
                    "start": start,
                    "end": end,
                    "fragment_ids": [r["fragment_id"] for r in refs],
                    "column": next(iter(cols)) if len(cols) == 1 else None,
                    "row": next(iter(rows)) if len(rows) == 1 else None,
                }
            )
        result.append(
            StructuredNewspaperUnit(
                unit.ranges,
                unit.part,
                unit.review_only,
                scope,
                {
                    "record_id": unit.part.label,
                    "uncertain": bool(unit.part.issues),
                    "segments": hints,
                },
            )
        )
    return result
