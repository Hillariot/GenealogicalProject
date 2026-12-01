"""Spatial membership and record candidates; no historical facts are inferred."""

import re

from genealogy_ocr.newspaper_columns import Line, box_of, envelope, intersection

MARKER = re.compile(
    r"^\s*(?:№\s*\d+\b|\d+[.)](?:\s|$)|(?:двор[ъ]?|семья|семейство|хозяйство)\s*(?:№\s*)?\d+\b)",
    re.IGNORECASE,
)


def attach_structure(payload, layout, category, engine=None):
    """Reorder only when every native fragment has unambiguous spatial membership."""
    metadata = {
        **layout.metadata(),
        "document_type": category,
        "fragments": [],
        "records": [],
        "assignment_status": "unavailable",
        "record_status": "unresolved",
    }
    result = {**payload, "document_structure": metadata}
    if layout.status != "ready":
        return result
    assigned = []
    for source_order, fragment in enumerate(payload["fragments"]):
        box = box_of(fragment, layout.image_size)
        if box is None:
            metadata.update(
                assignment_status="ambiguous",
                assignment_reason="Native coordinates unavailable; text order retained",
            )
            return result
        area = (box[2] - box[0]) * (box[3] - box[1])
        matches = [
            index
            for index, candidate in enumerate(layout.areas)
            if intersection(box, candidate.bbox) >= area * 0.9
        ]
        if len(matches) != 1:
            metadata.update(
                assignment_status="ambiguous",
                assignment_reason="Fragment crosses or misses detected areas; text order retained",
            )
            return result
        index = matches[0]
        lines = layout.areas[index].lines
        line_matches = [i for i, line in enumerate(lines) if intersection(box, line) >= area * 0.8]
        # A provider block may span several detected lines. Keep it intact.
        assigned.append(
            (index, line_matches[0] if len(line_matches) == 1 else None, source_order, fragment)
        )
    if not assigned:
        return result
    assigned.sort(key=lambda item: (item[0], item[1] if item[1] is not None else -1, item[2]))
    fragments = []
    for order, (area_index, line_index, source_order, fragment) in enumerate(assigned):
        area = layout.areas[area_index]
        fragments.append(
            dict(
                fragment,
                parent_id=f"block-1-{area_index + 1}",
                **(
                    {"role": "heading_candidate"}
                    if (area.kind == "heading" or area.role == "heading_candidate")
                    and not fragment.get("role")
                    else {}
                ),
            )
        )
        metadata["fragments"].append(
            {
                "fragment_id": f"fragment-{order:06d}",
                "source_order": source_order,
                "area_id": f"block-1-{area_index + 1}",
                "line": line_index,
                "row": area.row,
                "column": area.column,
                "row_span": area.row_span,
                "column_span": area.column_span,
                "boundary_status": area.boundary_status,
                "record_id": None,
            }
        )
    # Do not silently flatten provider block text or rewrite its diplomatic spelling.
    paragraphs, text_layout = [], []
    for area_index in sorted({item[0] for item in assigned}):
        entries = [
            (member, fragment)
            for member, fragment in zip(metadata["fragments"], fragments, strict=True)
            if member["area_id"] == f"block-1-{area_index + 1}"
        ]
        lines, previous_line = [], object()
        for member, fragment in entries:
            if member["line"] is not None and member["line"] == previous_line:
                lines[-1] += " " + fragment["text"]
            else:
                lines.append(fragment["text"])
            previous_line = member["line"]
        paragraph = "\n".join(lines)
        paragraphs.append(paragraph)
        text_layout.append(
            {
                "kind": "block",
                "fragment_id": f"block-1-{area_index + 1}",
                "text": paragraph,
                "bbox": list(
                    envelope(
                        [
                            Line(box_of(fragment, layout.image_size), "", [])
                            for _, fragment in entries
                        ]
                    )
                ),
            }
        )
        if engine == "tesseract":
            for line_index in sorted(
                {member["line"] for member, _ in entries if member["line"] is not None}
            ):
                members = [
                    (member, fragment)
                    for member, fragment in entries
                    if member["line"] == line_index
                ]
                line_id = f"line-1-{area_index + 1}-1-{line_index + 1}"
                text_layout.append(
                    {
                        "kind": "line",
                        "fragment_id": line_id,
                        "parent_id": f"block-1-{area_index + 1}",
                        "text": " ".join(fragment["text"] for _, fragment in members),
                        "bbox": list(
                            envelope(
                                [
                                    Line(box_of(fragment, layout.image_size), "", [])
                                    for _, fragment in members
                                ]
                            )
                        ),
                    }
                )
                for _, fragment in members:
                    fragment["parent_id"] = line_id
    text = "\n\n".join(paragraphs)
    if text.split() != payload["text"].split() and sorted(text.split()) != sorted(
        payload["text"].split()
    ):
        metadata.update(
            assignment_status="ambiguous",
            assignment_reason="Native text/fragments disagree; text order retained",
            fragments=[],
        )
        return result
    if category != "newspaper":
        record_candidates(metadata, fragments, layout)
    metadata["assignment_status"] = "assigned"
    source_to_current = {
        f"fragment-{member['source_order']:06d}": member["fragment_id"]
        for member in metadata["fragments"]
    }
    errors = [
        {
            **error,
            **(
                {"region_id": source_to_current[error["region_id"]]}
                if error.get("region_id") in source_to_current
                else {}
            ),
        }
        for error in payload.get("errors", [])
    ]
    return {
        **result,
        "text": text,
        "fragments": fragments,
        "errors": errors,
        "text_layout": text_layout if engine is not None else [],
        "order_policy": "Detected areas in document reading order; native text inside fragments retained",
    }


def record_candidates(metadata, fragments, layout):
    """Only numbered anchors or actual table row boundaries can group content."""
    area_by_id = {f"block-1-{i + 1}": area for i, area in enumerate(layout.areas)}
    virtual_lines = {}
    for member, fragment in zip(metadata["fragments"], fragments, strict=True):
        key = (
            member["area_id"],
            member["line"] if member["line"] is not None else member["fragment_id"],
        )
        virtual_lines.setdefault(key, []).append((member, fragment))

    def markers(members):
        ids = {m["fragment_id"] for m in members}
        return [
            MARKER.match(" ".join(fragment["text"] for member, fragment in entries))
            for entries in virtual_lines.values()
            if entries[0][0]["fragment_id"] in ids
        ]

    rows = {}
    for member in metadata["fragments"]:
        area = area_by_id[member["area_id"]]
        if (
            member["row"] is not None
            and member["row_span"] == 1
            and area.role != "heading_candidate"
        ):
            rows.setdefault(member["row"], []).append(member)
    if rows:
        for row, members in sorted(rows.items()):
            anchor_members = [m for m in members if m["column"] in {None, 0}]
            if sum(match is not None for match in markers(anchor_members)) > 1:
                metadata["records"].append(
                    {
                        "status": "ambiguous",
                        "evidence": "multiple_numbers_in_one_table_row",
                        "row": row,
                        "fragment_ids": [],
                    }
                )
                continue
            record_id = f"record-{len(metadata['records']) + 1:04d}"
            metadata["records"].append(
                {
                    "record_id": record_id,
                    "status": "candidate",
                    "evidence": "table_row_boundaries",
                    "row": row,
                    "fragment_ids": [m["fragment_id"] for m in members],
                }
            )
            for member in members:
                member["record_id"] = record_id
        metadata["record_status"] = "candidates"
        return
    # Unruled pages: only explicit numbers at the left margin, not ages/dates in
    # arbitrary cells. Continuations remain together until the next anchor.
    if any(area.kind == "row" and area.row is None for area in layout.areas):
        metadata["record_reason"] = "Unruled cell relationships are not proven"
        return
    if any(area.row is not None for area in layout.areas):
        metadata["record_reason"] = "Spanning or heading cells do not prove record boundaries"
        return
    page_left = min(area.bbox[0] for area in layout.areas)
    page_right = max(area.bbox[2] for area in layout.areas)
    anchors = []
    for entries in virtual_lines.values():
        box = envelope(
            [Line(box_of(fragment, layout.image_size), "", []) for _, fragment in entries]
        )
        if box and box[0] <= page_left + (page_right - page_left) * 0.2:
            if match := MARKER.match(" ".join(fragment["text"] for _, fragment in entries)):
                anchors.append((box[1], entries[0][0]["area_id"], match.group().strip()))
    anchors.sort()
    for index, (top, anchor_area, marker) in enumerate(anchors):
        bottom = anchors[index + 1][0] if index + 1 < len(anchors) else layout.image_size[1]
        if bottom <= top or (index and top == anchors[index - 1][0]):
            continue
        members = [
            member
            for member, fragment in zip(metadata["fragments"], fragments, strict=True)
            if (box := box_of(fragment, layout.image_size))
            and top <= box[1]
            and box[3] <= bottom
            and member["area_id"] == anchor_area
        ]
        record_id = f"record-{len(metadata['records']) + 1:04d}"
        metadata["records"].append(
            {
                "record_id": record_id,
                "status": "candidate",
                "evidence": "explicit_number_anchor",
                "marker": marker,
                "fragment_ids": [m["fragment_id"] for m in members],
            }
        )
        for member in members:
            member["record_id"] = record_id
    if metadata["records"]:
        metadata["record_status"] = "candidates"
