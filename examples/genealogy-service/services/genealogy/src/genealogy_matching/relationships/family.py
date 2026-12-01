"""Read-only graph diagnostics. Unusual or reviewed facts are never removed."""

from collections import defaultdict

from .inference_models import FamilyConflict


def participant_key(participant):
    return (
        "person:" + participant.person_id if participant.person_id else "mention:" + participant.key
    )


def validate_family(proposals, *, confirmed_links=(), participants=None):
    participants = participants or {}
    edges = []
    for p in proposals:
        edges.append((p.id, participant_key(p.subject), participant_key(p.object), p.relationship))
    for link in confirmed_links:
        a, b = participants.get(link.subject_id), participants.get(link.object_id)
        edges.append(
            (
                link.id,
                participant_key(a) if a else link.subject_id,
                participant_key(b) if b else link.object_id,
                link.relationship,
            )
        )
    issues = []

    def add(code, description, ids, severity="warning"):
        issues.append(
            FamilyConflict(
                code=code,
                description=description,
                proposal_ids=tuple(sorted(set(ids))),
                severity=severity,
            )
        )

    grouped, directed = defaultdict(list), defaultdict(list)
    pair_kinds = defaultdict(lambda: defaultdict(list))
    parents = defaultdict(set)
    graph, reverse = defaultdict(set), defaultdict(set)
    for eid, a, b, spec in edges:
        if a == b:
            add(
                "SELF_RELATIONSHIP",
                "Связь участника с самим собой требует проверки.",
                [eid],
                "conflict",
            )
        pair = tuple(sorted((a, b))) if spec.kind in {"spouse", "sibling"} else (a, b)
        grouped[(spec.kind, pair, spec.event_id, spec.parentage, spec.adoption_basis)].append(eid)
        pair_kinds[tuple(sorted((a, b)))][spec.kind].append(eid)
        if spec.kind in {"parent", "adoptive_parent"}:
            directed[(a, b)].append(eid)
            graph[a].add(b)
            reverse[b].add(a)
            if spec.kind == "parent" and spec.parentage == "biological":
                parents[b].add(a)
    for (kind, _, _, _, _), ids in grouped.items():
        if len(ids) > 1:
            add(
                "DUPLICATE_EVENT" if kind == "spouse" else "DUPLICATE_RELATIONSHIP",
                "Повторное описание одной связи; источники и решения сохранены.",
                ids,
            )
    for (a, b), ids in directed.items():
        if a < b and (b, a) in directed:
            add(
                "PARENT_DIRECTION_CONFLICT",
                "Обнаружены противоположные направления родительства.",
                ids + directed[(b, a)],
                "conflict",
            )
    for kinds in pair_kinds.values():
        if "sibling" in kinds and "parent" in kinds:
            add(
                "PARENT_SIBLING_CONFLICT",
                "У одной пары указаны родительство и сиблинговое родство; требуется проверка.",
                kinds["parent"] + kinds["sibling"],
                "conflict",
            )
        if "parent" in kinds and "adoptive_parent" in kinds:
            add(
                "PARENTAGE_TYPES_DIFFER",
                "Обычное родительство и усыновление сохранены отдельно.",
                kinds["parent"] + kinds["adoptive_parent"],
            )
        if "spouse" in kinds and any(k in kinds for k in ("parent", "adoptive_parent")):
            add(
                "RELATIONSHIP_TYPES_CONFLICT",
                "У пары указаны супружество и родительство.",
                [eid for ids in kinds.values() for eid in ids],
                "conflict",
            )
    for child, values in parents.items():
        if len(values) > 2:
            add(
                "ALTERNATIVE_PARENTS",
                "Указано более двух биологических родителей; нужны решения исследователя.",
                [eid for eid, a, b, spec in edges if b == child and spec.kind == "parent"],
                "conflict",
            )
    # Iterative Kosaraju avoids recursion limits on long or disputed pedigrees.
    visited, order = set(), []
    nodes = set(graph) | set(reverse)
    for start in sorted(nodes):
        stack = [(start, False)]
        while stack:
            node, done = stack.pop()
            if done:
                order.append(node)
            elif node not in visited:
                visited.add(node)
                stack.append((node, True))
                stack.extend(
                    (n, False) for n in sorted(graph[node], reverse=True) if n not in visited
                )
    visited = set()
    for start in reversed(order):
        if start in visited:
            continue
        component, stack = set(), [start]
        while stack:
            node = stack.pop()
            if node not in visited:
                visited.add(node)
                component.add(node)
                stack.extend(reverse[node] - visited)
        if len(component) > 1 or start in graph[start]:
            add(
                "PARENT_CYCLE",
                "Цикл родительства: спорные данные сохранены без автоматического подтверждения.",
                [
                    eid
                    for eid, a, b, s in edges
                    if a in component and b in component and s.kind in {"parent", "adoptive_parent"}
                ],
                "conflict",
            )
    unique = {(i.code, i.proposal_ids): i for i in issues}
    return tuple(unique[k] for k in sorted(unique))
