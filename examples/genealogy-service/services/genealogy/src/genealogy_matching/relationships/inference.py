"""Bounded one-pass family inference over C-01 data and externally reviewed links."""

import json
import re
from collections import defaultdict
from itertools import chain, combinations
from time import monotonic

from ..names import normalize_text
from .context import RelationshipContext
from .engine import (
    _fact_evidence,
    _fact_span,
    _inside_quote,
    _participant,
    _proposals,
    _record_evidence,
    _ref,
    _text_evidence,
)
from .family import participant_key, validate_family
from .inference_models import (
    INFERENCE_VERSION,
    ExplanationFactor,
    FamilyConflict,
    InferenceConfig,
    InferenceResult,
    ScoredRelationship,
)
from .models import RelationshipEvidence, RelationshipSpec, digest
from .rules import guard_reasons


def _key(value):
    return normalize_text(value).key if value and len(value) <= 512 else None


def _interval(value, approximate):
    def year(text):
        return (
            int(text[:4]) if text and re.fullmatch(r"\d{4}(?:-\d{2}(?:-\d{2})?)?", text) else None
        )

    if value.precision == "range":
        lo, hi = year(value.earliest), year(value.latest)
    elif value.precision in {"exact", "approximate"}:
        lo = hi = year(value.value)
        if lo and value.precision == "approximate":
            lo, hi = lo - approximate, hi + approximate
    else:
        return None
    return (lo, hi) if lo and hi else None


def _unique_refs(refs):
    by_key = {digest(r.model_dump(mode="json")): r for r in refs}
    return tuple(by_key[k] for k in sorted(by_key))


class _Run:
    def __init__(self, context, config, started):
        self.context, self.config = context, config
        self.deadline = started + config.time_budget_seconds
        self.reasons = set()
        self.fingerprint = context.sha256
        self.facts = defaultdict(list)
        for fact in context.dataset.facts:
            self.facts[fact.subject_id].append(fact)
        self.inputs = {v.id: v for v in context.dataset.inputs}
        self.mentions = {m.id: m for m in context.dataset.mentions}
        self.participants, self.ref_cache, self.birth_cache = {}, {}, {}

    def expired(self):
        if monotonic() >= self.deadline:
            self.reasons.add("time_budget")
            return True
        return False

    def participant(self, mid):
        if mid not in self.participants:
            self.participants[mid] = _participant(self.context.dataset, mid)
        return self.participants[mid]

    def refs(self, fact):
        if fact.id in self.ref_cache:
            return self.ref_cache[fact.id]
        refs = []
        for source in fact.source_refs:
            for vid in sorted(set(fact.depends_on_ids) & self.inputs.keys()):
                v = self.inputs[vid]
                if (source.source_id, source.document_id) != (v.source_id, v.document_id):
                    continue
                if source.page_id not in {None, v.page_id} or not source.quote:
                    continue
                start, end = _fact_span(self.context.dataset, fact, v, source.quote)
                if start is None:
                    continue
                left = max(v.text.rfind(c, 0, start) for c in ".;!?\n") + 1
                right = min(
                    [i for c in ".;!?\n" if (i := v.text.find(c, end)) >= 0] or [len(v.text)]
                )
                if guard_reasons(v.text[left:right]) or _inside_quote(v.text[:left]):
                    continue
                refs.append(
                    _ref(
                        self.context.dataset,
                        v,
                        quote=source.quote,
                        start=start,
                        end=end,
                        mentions=(fact.subject_id,),
                        facts=(fact.id,),
                    )
                )
        result = _unique_refs(refs)
        self.ref_cache[fact.id] = result
        return result

    def birth(self, mid):
        if mid in self.birth_cache:
            return self.birth_cache[mid]
        values = []
        for fact in self.facts[mid]:
            if fact.predicate == "birth_date" and self.refs(fact):
                interval = _interval(fact.value, self.config.approximate_years)
                if interval:
                    values.append((interval, (fact,)))
        for age in self.facts[mid]:
            if age.predicate != "age" or not self.refs(age):
                continue
            av = _interval_age(age.value, self.config.approximate_years)
            if av is None:
                continue
            for document in self.facts[mid]:
                if document.predicate != "document_date" or not self.refs(document):
                    continue
                if not {(r.source_id, r.document_id) for r in age.source_refs} & {
                    (r.source_id, r.document_id) for r in document.source_refs
                }:
                    continue
                dv = _interval(document.value, self.config.approximate_years)
                if dv:
                    values.append(((dv[0] - av[1] - 1, dv[1] - av[0]), (age, document)))
        self.birth_cache[mid] = values
        return values

    def dates(self, mid, predicate):
        return [
            (iv, (f,))
            for f in self.facts[mid]
            if f.predicate == predicate
            and self.refs(f)
            and (iv := _interval(f.value, self.config.approximate_years))
        ]

    def factor(
        self,
        code,
        description,
        weight,
        *,
        facts=(),
        refs=(),
        values=None,
        status="proposed",
        dependencies=(),
    ):
        return ExplanationFactor(
            code=code,
            description=description,
            weight=weight,
            values=json.loads(
                json.dumps(
                    values
                    or {
                        "facts": [
                            {
                                "id": f.id,
                                "predicate": f.predicate,
                                "value": f.value.model_dump(),
                                "revision": f.revision,
                            }
                            for f in facts
                        ]
                    }
                )
            ),
            source_refs=_unique_refs((*refs, *(r for f in facts for r in self.refs(f)))),
            fact_status=status,
            dependency_ids=tuple(sorted(set(dependencies) | {f.id for f in facts})),
        )

    def temporal(self, a, b, spec):
        c, factors = self.config, []
        births_a, births_b = self.birth(a), self.birth(b)
        if spec.kind == "parent" and births_a and births_b:
            checks = [
                (cb[0] - pa[1] <= c.max_parent_age and cb[1] - pa[0] >= c.min_parent_age)
                for pa, _ in births_a
                for cb, _ in births_b
            ]
            facts = tuple({f.id: f for _, fs in births_a + births_b for f in fs}.values())
            factors.append(
                self.factor(
                    "TEMPORAL_COMPATIBILITY" if all(checks) else "TEMPORAL_CONFLICT",
                    "Возраст родителя совместим с настраиваемыми границами."
                    if all(checks)
                    else "Возраст родителя вне эвристики либо исходные даты расходятся; это не запрет.",
                    c.temporal_weight if all(checks) else -c.conflict_penalty,
                    facts=facts,
                    values={
                        "parent_birth": [v for v, _ in births_a],
                        "child_birth": [v for v, _ in births_b],
                        "age_limits": [c.min_parent_age, c.max_parent_age],
                        "all_compatible": all(checks),
                    },
                )
            )
        for mid, births in ((a, births_a), (b, births_b)):
            death = self.dates(mid, "death_date")
            if any(d[1] < born[0] for d, _ in death for born, _ in births):
                factors.append(
                    self.factor(
                        "LIFETIME_CONFLICT",
                        "Есть дата смерти до рождения участника.",
                        -c.conflict_penalty,
                        facts=tuple(f for _, fs in death + births for f in fs),
                    )
                )
        if spec.kind == "parent" and births_b:
            deaths = self.dates(a, "death_date")
            if any(d[1] + c.posthumous_years < born[0] for d, _ in deaths for born, _ in births_b):
                factors.append(
                    self.factor(
                        "PARENT_DEATH_CONFLICT",
                        "Смерть родителя предшествует рождению ребёнка с учётом допуска.",
                        -c.conflict_penalty,
                        facts=tuple(f for _, fs in deaths + births_b for f in fs),
                    )
                )
        if spec.kind == "adoptive_parent":
            # Birth-age heuristics for biological parents do not apply to adoption.
            # Both participants must nevertheless have overlapping possible lives.
            impossible = []
            for deceased, unborn in ((a, b), (b, a)):
                for death, death_facts in self.dates(deceased, "death_date"):
                    for birth, birth_facts in self.birth(unborn):
                        if death[1] < birth[0]:
                            impossible.extend((*death_facts, *birth_facts))
            if impossible:
                factors.append(
                    self.factor(
                        "ADOPTION_LIFETIME_CONFLICT",
                        "Возможные периоды жизни участников усыновления не пересекаются.",
                        -c.conflict_penalty,
                        facts=tuple({f.id: f for f in impossible}.values()),
                    )
                )
        if spec.kind == "spouse":
            event = _interval(spec.date, c.approximate_years)
            if event:
                facts, conflict = [], False
                for mid in (a, b):
                    for born, fs in self.birth(mid):
                        facts.extend(fs)
                        conflict |= born[0] > event[1]
                    for died, fs in self.dates(mid, "death_date"):
                        facts.extend(fs)
                        conflict |= died[1] < event[0]
                if facts:
                    factors.append(
                        self.factor(
                            "MARRIAGE_TIME_CONFLICT" if conflict else "MARRIAGE_TIME_COMPATIBILITY",
                            "Проверены рождение и смерть относительно отдельного брачного события.",
                            -c.conflict_penalty if conflict else c.temporal_weight,
                            facts=facts,
                            values={"event": event},
                        )
                    )
        return factors

    def contextual(self, a, b):
        factors, aliases = [], {}
        for left, right in self.config.place_aliases:
            aliases[_key(left)] = aliases[_key(right)] = min(
                _key(left) or left, _key(right) or right
            )
        for predicates, code, description in (
            (
                {"residence", "place", "birth_place"},
                "GEOGRAPHICAL_SUPPORT",
                "Совместимая география; миграция и разные места не отрицают родство.",
            ),
            (
                {"social_status", "estate"},
                "SOCIAL_CONTEXT",
                "Совпадает сословный или социальный контекст.",
            ),
            (
                {"household", "family_record"},
                "FAMILY_RECORD_CONTEXT",
                "Общая запись или домохозяйство — только вспомогательное основание.",
            ),
        ):
            matched = []
            for fa in self.facts[a]:
                if fa.predicate not in predicates or not self.refs(fa):
                    continue
                ka = _key(fa.value.value)
                for fb in self.facts[b]:
                    kb = _key(fb.value.value)
                    if (
                        fb.predicate in predicates
                        and ka
                        and kb
                        and self.refs(fb)
                        and aliases.get(ka, ka) == aliases.get(kb, kb)
                    ):
                        matched.extend((fa, fb))
            if matched:
                factors.append(
                    self.factor(
                        code,
                        description,
                        self.config.context_weight,
                        facts=matched,
                        values={"assertions": [f.value.model_dump() for f in matched]},
                    )
                )
        return factors


def _interval_age(value, approximate):
    if value.precision == "range":
        lo, hi = value.earliest, value.latest
    else:
        lo = hi = value.value
    if not lo or not hi or not lo.isdigit() or not hi.isdigit():
        return None
    lo, hi = int(lo), int(hi)
    if not 0 <= lo <= hi <= 150:
        return None
    if value.precision == "approximate":
        return max(0, lo - approximate), hi + approximate
    return (lo, hi) if value.precision != "unknown" else None


def _indirect(run):
    # Candidate blocks are explicit kinship IDs, not pairs sharing a name or village.
    for fact in sorted(run.context.dataset.facts, key=lambda f: f.id):
        if run.expired():
            return
        if fact.predicate != "relative" or not fact.related_mention_id or not run.refs(fact):
            continue
        for parent, child in (
            (fact.subject_id, fact.related_mention_id),
            (fact.related_mention_id, fact.subject_id),
        ):
            if parent == child:
                continue
            given = _key(run.mentions[parent].parts.given_name)
            patronymic = _key(run.mentions[child].parts.patronymic)
            compatible = bool(
                given and patronymic and patronymic in {given + "ович", given + "овна"}
            )
            if not compatible or not run.birth(parent) or not run.birth(child):
                continue
            a, b = run.participant(parent), run.participant(child)
            if "unresolved" in {a.kind, b.kind} or participant_key(a) == participant_key(b):
                continue
            spec = RelationshipSpec(kind="parent")
            temporal = run.temporal(parent, child, spec)
            if not any(f.code == "TEMPORAL_COMPATIBILITY" for f in temporal):
                continue
            factors = [
                run.factor(
                    "EXPLICIT_KINSHIP_CONTEXT",
                    "Источник указывает родство, но его вид требует проверки.",
                    run.config.indirect_weight,
                    facts=(fact,),
                    values={"value": fact.value.model_dump()},
                ),
                run.factor(
                    "PATRONYMIC_COMPATIBILITY",
                    "Отчество совместимо с именем возможного родителя; само по себе не доказывает связь.",
                    5,
                    refs=run.refs(fact),
                    values={"given_name": given, "patronymic": patronymic},
                ),
                run.factor(
                    "UNCONFIRMED_DEPENDENCY",
                    "Исходное указание родства ещё не подтверждено исследователем.",
                    -10,
                    facts=(fact,),
                ),
            ]
            refs = _unique_refs(r for f in [*factors, *temporal] for r in f.source_refs)
            yield (
                _evidence(run, a, b, spec, refs, "indirect:kinship-patronymic-time", (fact.id,)),
                factors,
                (fact.id,),
                "unknown",
                (),
            )
    # Proposed outputs never enter this parent index.
    by_parent, biological = defaultdict(dict), defaultdict(set)
    for link in sorted(run.context.confirmed_links, key=lambda link: link.id):
        if run.expired():
            return
        if link.relationship.kind != "parent":
            continue
        parent, child = run.participant(link.subject_id), run.participant(link.object_id)
        if "unresolved" in {parent.kind, child.kind} or participant_key(parent) == participant_key(
            child
        ):
            continue
        pk, ck = participant_key(parent), participant_key(child)
        by_parent[pk].setdefault(ck, []).append(link)
        if link.relationship.parentage == "biological":
            biological[ck].add(pk)
    parents_by_child, links_by_child = defaultdict(set), defaultdict(list)
    for parent, children in by_parent.items():
        for child, child_links in children.items():
            parents_by_child[child].add(parent)
            links_by_child[child].extend(child_links)
    pairs, capped = {}, False
    for parent, children in sorted(by_parent.items()):
        for a, b in combinations(sorted(children), 2):
            if run.expired():
                return
            pair = (a, b)
            if pair not in pairs and len(pairs) >= run.config.max_hypotheses:
                run.reasons.add("max_hypotheses")
                capped = True
                break
            pairs.setdefault(pair, []).append((parent, children[a], children[b]))
        if capped:
            break
    for (ak, bk), _shared in sorted(pairs.items()):
        # Even a truncated candidate block retains ALL reviewed origins for each pair.
        shared = [
            (parent, by_parent[parent][ak], by_parent[parent][bk])
            for parent in sorted(parents_by_child[ak] & parents_by_child[bk])
        ]
        links = {link.id: link for link in (*links_by_child[ak], *links_by_child[bk])}
        first = shared[0]
        a, b = run.participant(first[1][0].object_id), run.participant(first[2][0].object_id)
        if a.key > b.key:
            a, b = b, a
        refs = _unique_refs(r for link in links.values() for r in link.source_refs)
        common_bio = biological[ak] & biological[bk]
        basis = (
            "full"
            if len(common_bio) == 2 and len(biological[ak]) == len(biological[bk]) == 2
            else (
                "half"
                if len(common_bio) == 1 and len(biological[ak]) == len(biological[bk]) == 2
                else "shared_parent"
            )
        )
        factors = [
            run.factor(
                "SHARED_CONFIRMED_PARENT",
                "Есть общий подтверждённый родитель; тип сиблингов зависит от доказанности происхождения.",
                run.config.shared_parent_weight,
                refs=refs,
                status="researcher_confirmed",
                dependencies=links,
                values={"shared_parents": [p for p, _, _ in shared], "sibling_basis": basis},
            )
        ]
        yield (
            _evidence(
                run,
                a,
                b,
                RelationshipSpec(kind="sibling"),
                refs,
                "indirect:shared-confirmed-parent",
                tuple(links),
            ),
            factors,
            tuple(links),
            basis,
            tuple(p for p, _, _ in shared),
        )


def _evidence(run, a, b, spec, refs, rule, dependencies):
    eid = "indirect_" + digest([run.fingerprint, a.key, b.key, rule, sorted(dependencies)])[:32]
    return RelationshipEvidence(
        id=eid,
        evidence_type="indirect",
        context_sha256=run.fingerprint,
        subject=a,
        object=b,
        relationship=spec,
        source_refs=refs,
        rule=rule,
        algorithm_version=INFERENCE_VERSION,
        uncertain=True,
        explanations=("Косвенная гипотеза; автоматическое подтверждение запрещено.",),
    )


def _independence(refs, groups):
    # Copies are unioned transitively by lineage, text, document, and fact IDs.
    owners, parent = {}, list(range(len(refs)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, ref in enumerate(refs):
        keys = [
            ("source", groups.get(ref.source_id, ref.source_id)),
            ("text", ref.text_sha256),
            ("doc", ref.document_id),
        ]
        keys.extend(("fact", f) for f in ref.fact_ids)
        for key in keys:
            if key in owners:
                parent[find(i)] = find(owners[key])
            else:
                owners[key] = i
    return len({find(i) for i in range(len(refs))})


def infer_relationships(
    context: RelationshipContext, config: InferenceConfig | None = None
) -> InferenceResult:
    """Reproducible suggestions. Limits are cooperative, including the direct parser."""
    started = monotonic()
    config = InferenceConfig.model_validate((config or InferenceConfig()).model_dump())
    context = RelationshipContext.model_validate(context.model_dump())
    run = _Run(context, config, started)
    if len(context.dataset.mentions) > config.max_participants:
        run.reasons.add("max_participants")
    if len(context.model_dump_json().encode("utf-8")) > config.max_context_bytes:
        run.reasons.add("max_context_bytes")
    evidence, candidates, indirect_info, seen = [], [], {}, set()
    if not run.reasons:
        for item in chain(
            _text_evidence(context, run.fingerprint),
            _fact_evidence(context, run.fingerprint),
            _record_evidence(context, run.fingerprint),
        ):
            if run.expired():
                break
            if len(evidence) >= config.max_evidence:
                run.reasons.add("max_evidence")
                break
            if item.id not in seen:
                evidence.append(item)
                seen.add(item.id)
        candidates = list(_proposals(evidence, context, run.fingerprint))
        if not run.expired():
            for item, factors, deps, basis, parents in _indirect(run):
                if len(evidence) >= config.max_evidence:
                    run.reasons.add("max_evidence")
                    break
                if len(candidates) >= config.max_hypotheses:
                    run.reasons.add("max_hypotheses")
                    break
                if item.id in indirect_info:
                    continue
                evidence.append(item)
                proposal = _proposals((item,), context, run.fingerprint)[0]
                candidates.append(proposal)
                indirect_info[item.id] = (factors, deps, basis, parents)
    if len(candidates) > config.max_hypotheses:
        run.reasons.add("max_hypotheses")
        candidates = candidates[: config.max_hypotheses]
    grouped = defaultdict(list)
    for p in candidates:
        a, b = participant_key(p.subject), participant_key(p.object)
        if p.relationship.kind in {"spouse", "sibling"}:
            a, b = sorted((a, b))
        semantics = p.relationship.model_dump(mode="json")
        if p.relationship.kind == "spouse":
            origins = dict(context.source_groups)
            ref = p.source_refs[0]
            # Same source record + exact quote/coordinates; never collapse successive events.
            semantics["event_id"] = digest(
                [
                    origins.get(ref.source_id, ref.source_id),
                    ref.document_id if ref.source_id not in origins else None,
                    ref.start,
                    ref.end,
                    ref.quote,
                ]
            )
        grouped[(a, b, digest(semantics))].append(p)
    candidates = []
    for _, group in sorted(grouped.items()):
        first = group[0]
        refs = _unique_refs(r for p in group for r in p.source_refs)
        candidates.append(
            first.model_copy(
                update={
                    "source_refs": refs,
                    "evidence_ids": tuple(sorted({eid for p in group for eid in p.evidence_ids})),
                    "input_version_ids": tuple(sorted({r.input_version_id for r in refs})),
                }
            )
        )
    conflicts = (
        validate_family(
            (
                *candidates,
                *(
                    e
                    for e in evidence
                    if not e.can_propose
                    and e.subject.kind != "unresolved"
                    and e.object.kind != "unresolved"
                    and participant_key(e.subject) == participant_key(e.object)
                ),
            ),
            confirmed_links=context.confirmed_links,
            participants={m: run.participant(m) for m in run.mentions},
        )
        if not ({"max_participants", "max_context_bytes", "time_budget"} & run.reasons)
        else ()
    )
    roles = defaultdict(lambda: defaultdict(set))
    for item in evidence:
        if item.can_propose and item.rule in {"fact:father", "fact:mother"}:
            roles[(participant_key(item.object), item.rule)][participant_key(item.subject)].add(
                item.id
            )
    extra_conflicts = []
    for (_, _role), alternatives in sorted(roles.items()):
        if len(alternatives) > 1:
            ids = {eid for ids in alternatives.values() for eid in ids}
            extra_conflicts.append(
                FamilyConflict(
                    code="ALTERNATIVE_PARENTS",
                    description="Указаны альтернативные родители одной явной роли; источники сохранены.",
                    proposal_ids=tuple(
                        sorted(p.id for p in candidates if set(p.evidence_ids) & ids)
                    ),
                    severity="conflict",
                )
            )
    conflicts = tuple(
        sorted((*conflicts, *extra_conflicts), key=lambda c: (c.code, c.proposal_ids))
    )
    items, scored = {e.id: e for e in evidence}, []
    config_sha = digest(config.model_dump(mode="json"))
    for proposal in candidates:
        if run.expired():
            break
        factors, deps, basis, parents = [], set(), "unknown", ()
        direct = [
            items[eid] for eid in proposal.evidence_ids if items[eid].evidence_type == "direct"
        ]
        if direct:
            factors.append(
                run.factor(
                    "DIRECT_" + proposal.relationship.kind.upper() + "_STATEMENT",
                    "Явное указание с разрешёнными участниками; упоминания не объединяются по имени.",
                    config.direct_weight,
                    refs=proposal.source_refs,
                )
            )
        for eid in proposal.evidence_ids:
            if eid in indirect_info:
                fs, ds, basis, parents = indirect_info[eid]
                factors.extend(fs)
                deps.update(ds)
        a, b, spec = proposal.subject.mention_id, proposal.object.mention_id, proposal.relationship
        factors.extend(run.temporal(a, b, spec))
        factors.extend(run.contextual(a, b))
        surname_a, surname_b = (
            _key(run.mentions[a].parts.surname),
            _key(run.mentions[b].parts.surname),
        )
        if surname_a and surname_a == surname_b:
            factors.append(
                run.factor(
                    "SURNAME_SUPPORT",
                    "Совпадение фамилии поддерживает уже имеющееся основание; само родство не доказывает.",
                    config.surname_weight,
                    refs=proposal.source_refs,
                    values={
                        "subject_surname": run.mentions[a].parts.surname,
                        "object_surname": run.mentions[b].parts.surname,
                    },
                )
            )
        if proposal.subject.kind == proposal.object.kind == "confirmed_identity":
            factors.append(
                run.factor(
                    "CONFIRMED_IDENTITIES",
                    "Идентичности обоих участников подтверждены внешним решением.",
                    5,
                    refs=proposal.source_refs,
                    status="researcher_confirmed",
                    dependencies=(proposal.subject.identity_id, proposal.object.identity_id),
                    values={
                        "subject_identity": proposal.subject.identity_id,
                        "object_identity": proposal.object.identity_id,
                    },
                )
            )
        else:
            factors.append(
                run.factor(
                    "IDENTITY_UNCERTAIN",
                    "Связь относится к упоминаниям; личности ещё не установлены.",
                    -5,
                    refs=proposal.source_refs,
                )
            )
        count = _independence(
            tuple(r for e in direct for r in e.source_refs), dict(context.source_groups)
        )
        if count > 1:
            factors.append(
                run.factor(
                    "INDEPENDENT_SOURCES",
                    "Согласующиеся независимые источники после объединения копий.",
                    min(10, (count - 1) * 5),
                    refs=proposal.source_refs,
                    values={"independent_origins": count},
                )
            )
        used_facts = {
            fid for factor in factors for ref in factor.source_refs for fid in ref.fact_ids
        }
        contradictory_facts = tuple(
            f for mid in (a, b) for f in run.facts[mid] if f.id in used_facts and f.contradicts_ids
        )
        if contradictory_facts or any(items[eid].contradictory for eid in proposal.evidence_ids):
            factors.append(
                run.factor(
                    "SOURCE_CONTRADICTION",
                    "Исходные утверждения отмечены как противоречивые.",
                    -config.conflict_penalty,
                    refs=proposal.source_refs,
                    facts=contradictory_facts,
                )
            )
        opposing = [
            e
            for e in evidence
            if e.negated
            and e.subject.kind != "unresolved"
            and e.object.kind != "unresolved"
            and (
                (participant_key(e.subject), participant_key(e.object))
                == (participant_key(proposal.subject), participant_key(proposal.object))
                or (
                    spec.kind in {"spouse", "sibling"}
                    and (participant_key(e.object), participant_key(e.subject))
                    == (participant_key(proposal.subject), participant_key(proposal.object))
                )
            )
            and e.relationship.kind == spec.kind
        ]
        if opposing:
            factors.append(
                run.factor(
                    "SOURCE_DENIAL",
                    "Есть прямое отрицание этой связи; оно сохранено в unresolved.",
                    -config.conflict_penalty,
                    refs=tuple(r for e in opposing for r in e.source_refs),
                    dependencies=tuple(e.id for e in opposing),
                )
            )
        if spec.adoption_basis == "foster_term":
            factors.append(
                run.factor(
                    "ADOPTION_UNCERTAIN",
                    "Термин «приёмный» не доказывает юридическое усыновление.",
                    -config.conflict_penalty,
                    refs=proposal.source_refs,
                )
            )
        elif spec.adoption_basis == "explicit_adoption":
            factors.append(
                run.factor(
                    "ADOPTION_EXPLICIT",
                    "Усыновление явно указано отдельным источником.",
                    5,
                    refs=proposal.source_refs,
                )
            )
        for conflict in conflicts:
            if proposal.id in conflict.proposal_ids and conflict.severity == "conflict":
                factors.append(
                    run.factor(
                        conflict.code,
                        conflict.description,
                        -config.conflict_penalty,
                        refs=proposal.source_refs,
                        dependencies=conflict.proposal_ids,
                    )
                )
        # Alternative descriptions of the same foundation do not add base weights.
        base_codes = {"EXPLICIT_KINSHIP_CONTEXT", "SHARED_CONFIRMED_PARENT"}
        if direct:
            factors = [f for f in factors if f.code not in base_codes]
        if any(
            set(conflict.proposal_ids) & deps and conflict.severity == "conflict"
            for conflict in conflicts
        ):
            factors.append(
                run.factor(
                    "SOURCE_FAMILY_CONFLICT",
                    "Основания вывода входят в спорную семейную структуру.",
                    -config.conflict_penalty,
                    refs=proposal.source_refs,
                    dependencies=tuple(deps),
                )
            )
        factors = _merge_factors(factors)
        score = round(max(0, min(100, sum(f.weight for f in factors))), 2)
        missing = []
        if not run.birth(a) or not run.birth(b):
            missing.append("Недостаточно сведений о рождении или возрасте обоих участников.")
        if spec.kind == "parent" and spec.parentage == "unknown":
            missing.append("Биологическое происхождение не доказано.")
        if spec.kind == "spouse" and spec.date.precision == "unknown":
            missing.append("Дата отдельного брачного события неизвестна.")
        if spec.kind == "sibling" and basis in {"unknown", "shared_parent"}:
            missing.append("Недостаточно сведений для полнородности или неполнородности.")
        scored.append(
            ScoredRelationship(
                **{
                    **proposal.model_dump(),
                    "confidence_percent": score,
                    "algorithm_version": INFERENCE_VERSION,
                    "positives": tuple(f.code for f in factors if f.weight > 0)
                    or ("INSUFFICIENT_EVIDENCE",),
                    "negatives": tuple(f.code for f in factors if f.weight < 0),
                    "explanations": tuple(f.description for f in factors),
                },
                factors=tuple(factors),
                missing_information=tuple(missing),
                dependency_ids=tuple(sorted(deps | {d for f in factors for d in f.dependency_ids})),
                evidence_types=tuple(
                    sorted({items[eid].evidence_type for eid in proposal.evidence_ids})
                ),
                config_sha256=config_sha,
                low_threshold=config.low_threshold,
                publication_threshold=config.publication_threshold,
                confidence_level="high"
                if score >= config.high_threshold
                else "medium"
                if score >= config.medium_threshold
                else "low"
                if score >= config.low_threshold
                else "very_low",
                sibling_basis=basis,
                shared_parent_ids=parents,
            )
        )
    return InferenceResult(
        context_sha256=run.fingerprint,
        config=config,
        config_sha256=config_sha,
        evidence=tuple(sorted(evidence, key=lambda e: e.id)),
        proposals=tuple(sorted(scored, key=lambda p: p.id)),
        unresolved=tuple(e for e in sorted(evidence, key=lambda e: e.id) if not e.can_propose),
        conflicts=conflicts,
        truncated=bool(run.reasons),
        truncation_reasons=tuple(sorted(run.reasons)),
        limitations=(
            "Эвристические баллы не являются статистической вероятностью.",
            "Временной бюджет кооперативный: один шаг валидации или прямого парсера не прерывается.",
            "Идентификаторы решений исследователя не доказывают его личность.",
            *context.dataset.limitations,
        ),
    )


def verify_inference_provenance(evidence, context, config=None):
    replay = infer_relationships(context, config)
    if evidence not in replay.evidence:
        raise ValueError("Evidence differs from reproducible inference context")
    return True


def _merge_factors(factors):
    grouped = defaultdict(list)
    for factor in factors:
        grouped[factor.code].append(factor)
    merged = []
    for _code, values in sorted(grouped.items()):
        first = values[0]
        raw = {digest(f.values): f.values for f in values}
        merged.append(
            first.model_copy(
                update={
                    "source_refs": _unique_refs(r for f in values for r in f.source_refs),
                    "dependency_ids": tuple(sorted({d for f in values for d in f.dependency_ids})),
                    "values": next(iter(raw.values()))
                    if len(raw) == 1
                    else {"alternatives": [raw[k] for k in sorted(raw)]},
                    "weight": min(f.weight for f in values)
                    if any(f.weight < 0 for f in values)
                    else max(f.weight for f in values),
                }
            )
        )
    return merged
