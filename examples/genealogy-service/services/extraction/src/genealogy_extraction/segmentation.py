"""Partition historical input by source evidence before any Qwen request."""

import re
from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from itertools import combinations, pairwise

from genealogy_extraction.core import ExtractionRequest
from genealogy_extraction.records import (
    EVENT_START,
    Line,
    Part,
    _discover,
    _lines,
    record_layout,
)
from genealogy_extraction.source_text import aligned_fragments, historical_shadow
from genealogy_extraction.source_values import DATE

HISTORICAL_TYPES = {"metric_book", "revision_list"}
PRIMARY_ROLE = re.compile(
    r"(?:^|[;|])\s*(?:\d+[.):]\s*)?(родивш(?:ий|ая)ся|младенец|младеница|жених|невеста|"
    r"умерший|умершая|глава двора|хозяин)\b",
    re.I,
)
DATE_EVENT = re.compile(r"[ .,:—-]*(" + EVENT_START.pattern + ")", re.I)
INLINE_MARKER = re.compile(r"\b(?:запись|двор|семья|хозяйство)\s*№\s*\d+", re.I)
CONTINUES = re.compile(
    r"^\s*(?:продолжение\s+(?:следует|на\s+(?:следующей странице|следующем листе))"
    r"|см\.?\s+следующ(?:ую страницу|ий лист))\b",
    re.I,
)
ROLE_GROUPS = {
    "младенец": "ребёнок",
    "младеница": "ребёнок",
    "родившийся": "ребёнок",
    "родившаяся": "ребёнок",
    "умершая": "умерший",
    "хозяин": "глава двора",
}


@dataclass
class RecordUnit:
    ranges: list[tuple[int, int]]
    part: Part | None = None
    review_only: bool = False


def _box(line):
    return line.fragment.bbox if line.fragment else None


def _side_by_side(left, right):
    a, b = _box(left), _box(right)
    if a is None or b is None or not (a[2] <= b[0] or b[2] <= a[0]):
        return False
    overlap = min(a[3], b[3]) - max(a[1], b[1])
    return 2 * overlap >= min(a[3] - a[1], b[3] - b[1])


def _unresolved_layout(lines):
    # Side-by-side lines need distinct native blocks to establish separate reading order.
    positioned = sorted((line for line in lines if _box(line)), key=lambda line: _box(line)[1])
    unsafe = set()
    for index, left in enumerate(positioned):
        for right_index in range(index + 1, len(positioned)):
            right = positioned[right_index]
            if _box(right)[1] >= _box(left)[3]:
                break
            unknown_parent = left.block is None or right.block is None or left.block == right.block
            if unknown_parent and _side_by_side(left, right):
                unsafe.update((left.start, right.start))
    return unsafe


def _row_keys(part):
    rows = [line.row for line in part.lines if line != part.marker]
    return set(rows) if rows and None not in rows and len(set(rows)) == len(rows) else set()


def _compatible_columns(group):
    if any(
        not part.marker.block
        or set(part.columns) != {part.marker.block}
        or part.kind == "unknown"
        or part.issues - {"continuation_without_prior_page"}
        for part in group
    ):
        return False
    roles = {role: part for part in group for role in part.columns.values()}
    if len(roles) != len(group) or len({part.continued for part in group}) != 1:
        return False
    if any(not _side_by_side(a.marker, b.marker) for a, b in combinations(group, 2)):
        return False
    for role, part in roles.items():
        if "_age_" in role:
            sex = role.split("_", 1)[0]
            names = roles.get(f"{sex}_names") or roles.get(f"{sex}_names_with_age")
            ages = _row_keys(part)
            if not names or not ages or not ages <= _row_keys(names):
                return False
    return True


def _join_native_columns(parts):
    groups = defaultdict(list)
    for part in parts:
        groups[(part.kind, part.label)].append(part)
    for group in groups.values():
        if len(group) > 1 and _compatible_columns(group):
            yield replace(
                group[0],
                lines=[line for part in group for line in part.lines],
                headers=[line for part in group for line in part.headers],
                columns={block: role for part in group for block, role in part.columns.items()},
                issues=set().union(*(part.issues for part in group)),
            )
        else:
            if len(group) > 1 and any(part.columns for part in group):
                for part in group:
                    part.issues.add("unverified_column_alignment")
            yield from group


def _ambiguous_body(part, text):
    roles = Counter()
    for line in part.lines:
        content = historical_shadow(text[line.start : line.end])[0]
        if CONTINUES.match(content):
            part.issues.add("continues_on_next_page")
        for role in PRIMARY_ROLE.finditer(content):
            name = role[1].lower()
            roles[ROLE_GROUPS.get(name, name)] += 1
        if len(INLINE_MARKER.findall(content)) > 1:
            return True
        if part.kind != "household":
            events = {
                event.start(1)
                for date in DATE.finditer(content)
                if (event := DATE_EVENT.match(content, date.end()))
            }
            events.update(
                event.start()
                for event in EVENT_START.finditer(content)
                if DATE.match(content[event.end() :].lstrip(" .,:—-"))
            )
            if len(events) > 1:
                return True
    return any(count > 1 for count in roles.values())


def _part_unit(part, text, unsafe):
    lines = sorted(part.lines, key=lambda line: line.start)
    ranges = [(lines[0].start, lines[0].end)]
    for left, right in pairwise(lines):
        if (
            left.block == right.block
            and left.column == right.column
            and not text[left.end : right.start].strip()
        ):
            ranges[-1] = (ranges[-1][0], right.end)
        else:
            ranges.append((right.start, right.end))
    if any(line.start in unsafe for line in lines):
        part.issues.add("ambiguous_ocr_layout")
    if _ambiguous_body(part, text):
        part.issues.add("multiple_possible_records")
    if part.columns and all(
        "_age_" in role or role == "unknown_age" for role in part.columns.values()
    ):
        part.issues.add("column_without_participants")
    review_only = bool(
        part.issues
        & {
            "ambiguous_ocr_layout",
            "multiple_possible_records",
            "column_without_participants",
            "untrusted_column_heading",
        }
    )
    return RecordUnit(ranges, part, review_only)


def _unassigned(text, covered, lines, has_records):
    cursor = 0
    starts = [line.start for line in lines]
    # A synthetic end boundary handles a trailing gap with the same coverage rule.
    for start, end in [*sorted(covered), (len(text), len(text))]:
        if start > cursor and (value := text[cursor:start]).strip():
            first = cursor + len(value) - len(value.lstrip())
            last = cursor + len(value.rstrip())
            evidence = []
            for index in range(bisect_left(starts, cursor), len(lines)):
                line = lines[index]
                if line.start >= start:
                    break
                if line.end <= start:
                    evidence.append(line)
            issues = {"unassigned_record_text" if has_records else "no_reliable_record_boundary"}
            if historical_shadow(value.lstrip())[0].lower().startswith("продолжение"):
                issues.add("unresolved_continuation")
            marker = evidence[0] if evidence else Line(first, last)
            part = Part(f"fragment-{first}", "unknown", marker, False, evidence, issues=issues)
            yield RecordUnit([(first, last)], part, review_only=True)
        cursor = max(cursor, end)


def record_units(request: ExtractionRequest) -> list[RecordUnit]:
    text = request.text
    if not text.strip():
        return []
    if request.structure is not None:
        return structured_units(request)
    if request.document_type not in HISTORICAL_TYPES:
        return [RecordUnit([(0, len(text))])]
    lines, parts = record_layout(request)
    unsafe = _unresolved_layout(lines)
    units = [_part_unit(part, text, unsafe) for part in _join_native_columns(parts)]
    covered = [bounds for unit in units for bounds in unit.ranges] + [
        (line.start, line.end) for part in parts for line in part.headers
    ]
    units.extend(_unassigned(text, covered, lines, bool(parts)))
    return sorted(units, key=lambda unit: unit.ranges[0][0])


def structured_units(request):
    """Use B-06.2 candidates as bounded scopes, never as established genealogy."""
    text = request.text
    lines = _lines(request)

    def unresolved(reason):
        marker = lines[0] if lines else Line(0, len(text))
        part = Part("ocr-unresolved", "unknown", marker, False, lines, issues={reason})
        return [RecordUnit([(0, len(text))], part, review_only=True)]

    structure = request.structure
    if structure.get("status") != "ready" or structure.get("assignment_status") != "assigned":
        return unresolved("unresolved_ocr_structure")
    try:
        areas = structure["areas"]
        members = structure["fragments"]
        candidates = structure["records"]
        if not all(
            isinstance(value, list) and len(value) <= 10000
            for value in (areas, members, candidates)
        ):
            raise ValueError
        area_ids = {a["area_id"] for a in areas}
        if len(area_ids) != len(areas):
            raise ValueError
        area_by_id = {a["area_id"]: a for a in areas}
        native = {}
        for fragment, start, end in aligned_fragments(request):
            if fragment.kind in {"line", "word", "fragment"} and fragment.fragment_id:
                if fragment.fragment_id in native:
                    raise ValueError
                native[fragment.fragment_id] = (fragment, start, end)
        mapping = {}
        for member in members:
            fid = member["fragment_id"]
            if fid in mapping or fid not in native or member["area_id"] not in area_ids:
                raise ValueError
            if member.get("boundary_status") == "uncertain":
                raise ValueError
            if any(
                member.get(key) is not None and (type(member[key]) is not int or member[key] < 0)
                for key in ("row", "column")
            ):
                raise ValueError
            area = area_by_id[member["area_id"]]
            if member.get("row") != area.get("row") or member.get("column") != area.get("column"):
                raise ValueError
            if any(
                type(member.get(key, 1)) is not int or member.get(key, 1) < 1
                for key in ("row_span", "column_span")
            ):
                raise ValueError
            mapping[fid] = member
        if request.document_type == "newspaper" and not candidates:
            candidates = [
                {
                    "record_id": a["area_id"],
                    "status": "candidate",
                    "evidence": "column_scope",
                    "fragment_ids": [
                        fid for fid, member in mapping.items() if member["area_id"] == a["area_id"]
                    ],
                }
                for a in areas
                if a["kind"] in {"column", "block", "heading"}
            ]
        units, covered, used_ids = [], [], set()
        for candidate in candidates:
            ids = candidate["fragment_ids"]
            if (
                not isinstance(ids, list)
                or not ids
                or len(ids) != len(set(ids))
                or used_ids.intersection(ids)
                or not set(ids) <= mapping.keys()
            ):
                raise ValueError
            used_ids.update(ids)
            if candidate.get("evidence") != "column_scope" and any(
                mapping[fid].get("record_id") != candidate["record_id"] for fid in ids
            ):
                raise ValueError
            if candidate.get("evidence") == "table_row_boundaries" and any(
                mapping[fid].get("row") is None or mapping[fid].get("row") != candidate.get("row")
                for fid in ids
            ):
                raise ValueError
            bounds = sorted((native[fid][1], native[fid][2]) for fid in ids)
            selected = []
            for line in lines:
                overlaps = any(start < line.end and line.start < end for start, end in bounds)
                if not overlaps:
                    continue
                if any(
                    not text[i].isspace() and not any(a <= i < b for a, b in bounds)
                    for i in range(line.start, line.end)
                ):
                    raise ValueError
                refs = [
                    mapping[fid]
                    for fid in ids
                    if native[fid][1] < line.end and line.start < native[fid][2]
                ]
                rows = {member.get("row") for member in refs}
                cols = {member.get("column") for member in refs}
                selected.append(
                    replace(
                        line,
                        block=f"ocr:{candidate['record_id']}",
                        row=str(next(iter(rows))) if len(rows) == 1 and None not in rows else None,
                        column=f"column:{next(iter(cols))}"
                        if len(cols) == 1 and None not in cols
                        else None,
                    )
                )
            if not selected:
                raise ValueError
            # Reuse the text-marker/section interpretation from EXT-10.
            discovered = _discover(request, selected, historical_shadow, separate=True)
            if len(discovered) == 1:
                part = discovered[0]
                part.lines = selected
            else:
                kind = "household" if request.document_type == "revision_list" else "unknown"
                part = Part(str(candidate["record_id"]), kind, selected[0], False, selected)
            part.issues.add("ocr_record_candidate")
            ambiguous = (
                candidate.get("status") != "candidate"
                or len(discovered) > 1
                or any(
                    native[fid][0].review_status is not None or mapping[fid].get("row_span", 1) != 1
                    for fid in ids
                )
            )
            if ambiguous:
                part.issues.add("ambiguous_ocr_record")
            unit = _part_unit(part, text, set())
            unit.review_only |= ambiguous
            units.append(unit)
            covered.extend(unit.ranges)
        units.extend(_unassigned(text, covered, lines, bool(units)))
        return sorted(units, key=lambda unit: unit.ranges[0][0])
    except (KeyError, TypeError, ValueError, IndexError):
        return unresolved("invalid_ocr_structure")
