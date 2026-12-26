"""Additive, source-verified recovery shared by Semantic entry points."""

import json
from collections import Counter

from genealogy_extraction.core import SemanticIdentityIssue
from genealogy_extraction.evidence_values import name_key
from genealogy_extraction.semantic import (
    claim_keys,
    normalized_key,
    project_window,
    window_grounding,
)
from genealogy_extraction.semantic_context import indexed_source
from genealogy_extraction.semantic_contract import PROMPT, SemanticResponse
from genealogy_extraction.semantic_wire import FIELDS, LIMITS, normalize, relation_key


def recovery_prompt(state, source):
    known = [row[1:] for row in state.candidates["people"]]
    prompt = (
        PROMPT + indexed_source(source) + "\nПовторный анализ только этого окна. "
        "Извлеки весь список участников и все подтверждённые отношения заново. "
        "Найди пропущенных участников. Используй ссылки #N:K из текста, не ID и не позиции строк. "
        "Сохранённые данные: " + json.dumps(known, ensure_ascii=False) + "\n"
        "Необработанные категории: "
        + json.dumps(Counter(item["path"].split(".")[0] for item in state.pending_issues))
    )
    return prompt


def preserves_projection(request, old, new, check_cancelled, lexicon):
    def projection(state):
        ground, proofs, issues, _ = window_grounding(request, state, check_cancelled, lexicon)
        people, facts = project_window(request, state, ground, proofs, issues)
        return (
            {m.id: (m, span) for m, span in people.values()},
            {f.id: (f, span) for f, span in facts},
        )

    before, after = projection(old), projection(new)
    return all(after[i].get(key) == value for i in (0, 1) for key, value in before[i].items())


def merge_recovery(request, state, source, answer, check_cancelled, lexicon):
    combined, fresh_legacy, fresh_issues = normalize(
        answer.model_dump(), source, state.candidates, owned_start=state.start - state.source_start
    )
    original = SemanticResponse.model_validate(state.candidates, strict=True)
    empty = SemanticResponse(people=[], parents=[], marriages=[], surname_changes=[])

    def verify(response):
        candidate = state.model_copy(
            update={
                "candidates": response.model_dump(mode="json"),
                "phase": "extracted",
                "checked": [],
                "corrected": [],
            }
        )
        ground, proofs, issues, _ = window_grounding(request, candidate, check_cancelled, lexicon)
        supported = {
            (p.subject, p.predicate, p.related, normalized_key(p.predicate, p.value))
            for p in proofs
        }
        return candidate, ground, supported, issues

    def claim_set(response):
        return {
            (subject, predicate, related, normalized_key(predicate, value))
            for subject, predicate, related, value in claim_keys(response)
        }

    def additions(response, field):
        before = {relation_key(field, row) for row in getattr(original, field)}
        return [row for row in getattr(response, field) if relation_key(field, row) not in before]

    _, ground, supported, _ = verify(combined)
    old_ids = {row[0] for row in original.people}
    new_people = [row for row in combined.people if row[0] not in old_ids]
    verified_people = []
    rejected = 0
    for code, name, born, place in new_people:
        if code not in ground.anchors:
            continue
        if born and (code, "birth_date", None, born) not in supported:
            born = None
            rejected += 1
        if (
            place
            and (code, "birth_place", None, normalized_key("birth_place", place)) not in supported
        ):
            place = None
            rejected += 1
        verified_people.append([code, name, born, place])
    proposed_people = {row[0]: row for row in combined.people}
    existing_people = []
    added_attributes = []
    for code, name, born, place in original.people:
        proposed = proposed_people[code]
        added_born, added_place = None, None
        if born is None and (code, "birth_date", None, proposed[2]) in supported:
            added_born = proposed[2]
        if (
            place is None
            and proposed[3]
            and (code, "birth_place", None, normalized_key("birth_place", proposed[3])) in supported
        ):
            added_place = proposed[3]
        if added_born or added_place:
            added_attributes.append([code, name, added_born, added_place])
        existing_people.append([code, name, born or added_born, place or added_place])
    allowed = old_ids | {row[0] for row in verified_people}
    accepted = {}
    for field in FIELDS:
        proposed = additions(combined, field)
        accepted[field] = [
            row
            for row in proposed
            if set(row[: 1 if field == "surname_changes" else 2]) <= allowed
            and claim_set(empty.model_copy(update={field: [row]})) <= supported
        ]
        rejected += len(proposed) - len(accepted[field])

    # The source verifier can independently discover relations once the
    # missing participants have been anchored. Only materialize its existing
    # proofs involving a newly verified person, never a speculative edge.
    new_ids = allowed - old_ids
    for code, predicate, related, value in sorted(ground.recovered, key=repr):
        if (
            not {code, related} & new_ids
            or (related is not None and related not in allowed)
            or code not in allowed
        ):
            continue
        if (code, predicate, related, normalized_key(predicate, value)) not in supported:
            continue
        if predicate == "parent":
            field, row = "parents", [code, related]
        elif predicate == "spouse":
            date = next(
                (v for a, p, b, v in supported if (a, p, b) == (code, "marriage_date", related)),
                None,
            )
            field, row = "marriages", [code, related, date]
        elif predicate == "married_surname":
            field, row = "surname_changes", [code, value]
        else:
            continue
        rows = getattr(original, field) + accepted[field]
        if len(rows) < LIMITS[field] and relation_key(field, row) not in {
            relation_key(field, existing) for existing in rows
        }:
            accepted[field].append(row)
    combined = SemanticResponse.model_validate(
        dict(
            state.candidates,
            anchors={k: v for k, v in combined.anchors.items() if int(k) in allowed},
            people=existing_people + verified_people,
            **{field: getattr(original, field) + accepted[field] for field in FIELDS},
        ),
        strict=True,
    )
    candidate, ground, supported, issues = verify(combined)
    # Recheck after removing unsupported candidates: contextual interpretation
    # can change. Never publish a correction that loses earlier evidence.
    if (
        not claim_set(
            empty.model_copy(update={"people": verified_people + added_attributes, **accepted})
        )
        <= supported
        or not {row[0] for row in verified_people} <= ground.anchors.keys()
    ):
        return "retry_ungrounded", {}

    # Old invalid references contain paths only, not a trusted relation.
    # Resolve at most one rejected row per distinct newly grounded assertion
    # of its type; a parent cannot discharge a missing marriage.
    counts = {field: len(rows) for field, rows in accepted.items()}
    # A marriage with and without its date is still one relationship.
    counts["marriages"] = len({tuple(sorted(row[:2])) for row in accepted["marriages"]})
    counts["people"] = len(verified_people) + len(added_attributes)
    # Conflicting attributes require a complete, unambiguous restatement of
    # the saved table. A different new participant is insufficient.
    named_rows = [
        row
        for row in answer.people
        if isinstance(row, list) and len(row) == 3 and isinstance(row[0], str)
    ]
    complete_table = (
        answer.repairs is None
        and all(
            sum(
                name_key(row[0]) == name_key(old[1])
                and all(
                    value is None or value == new
                    for value, new in zip(old[2:], row[1:], strict=True)
                )
                for row in named_rows
            )
            == 1
            for old in original.people
        )
        and not fresh_issues
    )
    resolved = set()
    for item in state.pending_issues:
        path = item["path"]
        field = path.split(".")[0]
        row_path = ".".join(path.split(".")[:2])
        if item["code"] == "prior_conflict" or field == "$":
            if complete_table:
                resolved.add(row_path)
            continue
        if row_path not in resolved and counts[field]:
            resolved.add(row_path)
            counts[field] -= 1
    remaining = [
        path for path in state.schema_errors if ".".join(path.split(".")[:2]) not in resolved
    ]
    identity_errors = [
        item for item in state.identity_errors if ".".join(item.path.split(".")[:2]) not in resolved
    ]
    # New failures remain actionable even if other rows were recovered.
    remaining = list(dict.fromkeys([*remaining, *fresh_legacy]))
    identity_errors = list(
        dict.fromkeys((item.code, item.path) for item in [*identity_errors, *fresh_issues])
    )
    candidate = candidate.model_copy(
        update={
            "schema_errors": remaining,
            "identity_errors": [
                SemanticIdentityIssue(code=code, path=path) for code, path in identity_errors
            ],
        }
    )
    if not verified_people and not added_attributes and not any(accepted.values()) and not resolved:
        if any(issue.code == "prior_conflict" for issue in fresh_issues):
            return "retry_prior_conflict", {}
        if rejected or new_people:
            return "retry_ungrounded", {}
        return ("retry_schema_invalid" if fresh_legacy or fresh_issues else "retry_no_repair"), {}
    repair_counts = {
        key: value
        for key, value in (
            ("retry_schema_rows_rejected", len(fresh_legacy) + len(fresh_issues)),
            ("retry_ungrounded_rows_rejected", rejected),
        )
        if value
    }
    if state.checked:
        _, _, old_issues, _ = window_grounding(request, state, check_cancelled, lexicon)
        checked, corrected = [], []
        for index in state.checked:
            matches = [i for i, issue in enumerate(issues) if issue == old_issues[index]]
            if len(matches) == 1:
                checked.extend(matches)
                if index in state.corrected:
                    corrected.extend(matches)
        candidate = candidate.model_copy(
            update={"checked": sorted(set(checked)), "corrected": sorted(set(corrected))}
        )
    return candidate, repair_counts
