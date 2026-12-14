"""Explainable, additive evidence heuristic; never an identity probability."""

import hashlib
import re
from typing import Literal

from pydantic import ConfigDict, Field, model_validator

from .models import Fact, Model, SourceRef
from .names import (
    NORMALIZER_VERSION,
    NameComparison,
    NormalizedName,
    RussianNameNormalizer,
    normalize_text,
)
from .preparation import PreparedRecord

ALGORITHM_VERSION = "c-01.4-3"


class ScoreConfig(Model):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    version: str = "weights-1"
    full: float = Field(default=10, ge=0)
    surname: float = Field(default=14, ge=0)
    given_name: float = Field(default=10, ge=0)
    patronymic: float = Field(default=6, ge=0)
    birth: float = Field(default=14, ge=0)
    death: float = Field(default=6, ge=0)
    age: float = Field(default=10, ge=0)
    location: float = Field(default=15, ge=0)
    relative: float = Field(default=10, ge=0)
    social: float = Field(default=5, ge=0)
    source: float = Field(default=0, ge=0, le=0)
    date_penalty: float = Field(default=25, ge=0)
    age_penalty: float = Field(default=15, ge=0)
    chronology_penalty: float = Field(default=30, ge=0)
    approximate_years: int = Field(default=3, ge=0, le=100)
    age_tolerance: int = Field(default=2, ge=0, le=30)
    dictionary_credit: float = Field(default=0.9, ge=0, le=1)
    tentative_credit: float = Field(default=0.4, ge=0, le=1)
    # Explicit pairs only, no inferred geography or transitive alias closure.
    location_aliases: tuple[tuple[str, str], ...] = ()

    @model_validator(mode="after")
    def total_positive(self):
        if self.total <= 0:
            raise ValueError("At least one positive weight is required")
        for left, right in self.location_aliases:
            if not normalize_text(left).key or not normalize_text(right).key:
                raise ValueError("Location aliases must have informative values")
        return self

    @property
    def total(self):
        return sum(
            getattr(self, key)
            for key in (
                "full",
                "surname",
                "given_name",
                "patronymic",
                "birth",
                "death",
                "age",
                "location",
                "relative",
                "social",
                "source",
            )
        )

    @property
    def fingerprint(self):
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()


class Evidence(Model):
    mention_id: str
    fact_id: str | None = None
    revision: int | None = None
    source_refs: tuple[SourceRef, ...]
    input_version_ids: tuple[str, ...]
    extraction_version_id: str | None
    artifact_sha256: str | None
    input_status: str


class Explanation(Model):
    code: str
    description: str
    left_values: tuple[dict, ...] = ()
    right_values: tuple[dict, ...] = ()
    impact: float = 0
    kind: Literal["positive", "negative", "uncertain", "missing", "serious_conflict"]
    evidence: tuple[Evidence, ...] = ()
    is_assumption: bool = True


class CandidateMatch(Model):
    source_id: str
    candidate_id: str
    source_name: NormalizedName
    candidate_name: NormalizedName
    name_comparison: NameComparison
    score: float = Field(ge=0, le=100)
    explanations: tuple[Explanation, ...]
    algorithm_version: str = ALGORITHM_VERSION
    config_version: str
    config_sha256: str
    dictionary_version: str
    normalizer_sha256: str
    status: Literal["proposed"] = "proposed"

    positives: tuple[Explanation, ...]
    contradictions: tuple[Explanation, ...]
    insufficient: tuple[Explanation, ...]


def evidence(record: PreparedRecord, facts=()):
    mention = record.record.mention
    if not facts:
        return (
            Evidence(
                mention_id=mention.id,
                source_refs=mention.source_refs,
                input_version_ids=mention.input_version_ids,
                extraction_version_id=record.extraction_version_id,
                artifact_sha256=record.artifact_sha256,
                input_status=record.input_status,
            ),
        )
    return tuple(
        Evidence(
            mention_id=mention.id,
            fact_id=f.id,
            revision=f.revision,
            source_refs=f.source_refs,
            input_version_ids=tuple(v.id for v in record.inputs if v.id in f.depends_on_ids),
            extraction_version_id=record.extraction_version_id,
            artifact_sha256=record.artifact_sha256,
            input_status=record.input_status,
        )
        for f in facts
    )


def values(facts):
    return tuple(f.model_dump(mode="json") for f in facts)


def period(f: Fact, cfg: ScoreConfig):
    """Numeric calendar-local bounds only; no calendar conversion."""
    v = f.value
    if v.precision == "unknown":
        return None
    lo, hi = (v.earliest, v.latest) if v.precision == "range" else (v.value, v.value)
    if not all(x and re.fullmatch(r"\d{4}(?:-\d{2}(?:-\d{2})?)?", x) for x in (lo, hi)):
        return None

    def bound(text, upper):
        parts = list(map(int, text.split("-")))
        return (
            tuple((parts + ([12, 31] if upper else [1, 1]))[:3])
            if len(parts) == 1
            else (parts[0], parts[1], parts[2] if len(parts) == 3 else (31 if upper else 1))
        )

    a, b = bound(lo, False), bound(hi, True)
    if v.precision == "approximate":
        a, b = (a[0] - cfg.approximate_years, 1, 1), (b[0] + cfg.approximate_years, 12, 31)
    return a, b


def overlaps(a, b):
    return max(a[0], b[0]) <= min(a[1], b[1])


def _age_periods(record, cfg):
    result = []
    for age in record.record.ages:
        v = age.value
        lo, hi = (v.earliest, v.latest) if v.precision == "range" else (v.value, v.value)
        if not all(x and re.fullmatch(r"\d{1,3}", x) for x in (lo, hi)):
            continue
        if int(lo) > int(hi) or int(hi) > 130:
            continue
        # Pair only dates in the same document; do not combine unrelated observations.
        for doc in record.record.assertions("document_date"):
            if not {r.document_id for r in age.source_refs} & {
                r.document_id for r in doc.source_refs
            }:
                continue
            p = period(doc, cfg)
            if p:
                result.append(
                    (
                        (
                            p[0][0] - int(hi) - 1 - cfg.age_tolerance,
                            p[1][0] - int(lo) + cfg.age_tolerance,
                        ),
                        (age, doc),
                    )
                )
    return result


def compare_records(
    left: PreparedRecord,
    right: PreparedRecord,
    *,
    config: ScoreConfig | None = None,
    normalizer: RussianNameNormalizer | None = None,
) -> CandidateMatch:
    cfg, norm = config or ScoreConfig(), normalizer or RussianNameNormalizer()
    if (
        left.dictionary_version != norm.dictionary.version
        or right.dictionary_version != norm.dictionary.version
    ):
        raise ValueError("Prepare records with the same normalizer dictionary")
    lm, rm = left.record.mention, right.record.mention
    comparison = norm.compare(
        left.name.original, right.name.original, left_parts=lm.parts, right_parts=rm.parts
    )
    explanations = []

    def emit(code, text, kind, impact=0, lf=(), rf=(), lv=(), rv=()):
        explanations.append(
            Explanation(
                code=code,
                description=text,
                kind=kind,
                impact=round(impact * 100 / cfg.total, 6),
                left_values=values(lf) if lf else lv,
                right_values=values(rf) if rf else rv,
                evidence=(*evidence(left, lf), *evidence(right, rf)),
            )
        )

    for component in ("full", "surname", "given_name", "patronymic"):
        c = getattr(comparison, component)
        credit = c.score or 0
        if c.kind in {"dictionary", "abbreviation"}:
            credit = cfg.dictionary_credit
        elif c.kind == "tentative":
            credit = cfg.tentative_credit
        kind = (
            "missing"
            if c.kind == "insufficient"
            else "negative"
            if c.kind == "different"
            else "positive"
        )
        emit(
            "NAME_" + component.upper() + "_" + c.kind.upper(),
            "Сравнение "
            + {
                "full": "полного ФИО",
                "surname": "фамилии",
                "given_name": "имени",
                "patronymic": "отчества",
            }[component]
            + ": "
            + {
                "exact": "совпало исходное написание",
                "orthographic": "совпало нормализованное написание",
                "dictionary": "известные словарные варианты",
                "abbreviation": "сокращённый вариант",
                "tentative": "неоднозначный вариант",
                "fuzzy": "нечёткое строковое сходство",
                "different": "различающиеся значения",
                "insufficient": "недостаточно данных",
            }[c.kind]
            + ".",
            kind,
            getattr(cfg, component) * credit if kind == "positive" else 0,
            lv=({"original": c.left.original, "key": c.left.key},),
            rv=({"original": c.right.original, "key": c.right.key},),
        )
    # Alternative names support the full-name slot only; never add repeated name points.
    for a, b, refs, variant_kind in (
        *((v.original, right.name.original, v.source_refs, v.kind) for v in lm.alternative_names),
        *((left.name.original, v.original, v.source_refs, v.kind) for v in rm.alternative_names),
    ):
        c = norm.compare(a, b).full
        if c.kind in {"exact", "orthographic", "fuzzy"}:
            credit = (c.score or 0) * (cfg.tentative_credit if variant_kind == "tentative" else 1)
            bonus = max(0, cfg.full * credit - explanations[0].impact * cfg.total / 100)
            if bonus:
                emit(
                    "NAME_VARIANT_MATCH",
                    "Совместимое альтернативное имя из источника.",
                    "positive",
                    bonus,
                    lv=({"name": a, "refs": [r.model_dump() for r in refs]},),
                    rv=({"name": b},),
                )
                break

    for predicate, weight in (("birth_date", cfg.birth), ("death_date", cfg.death)):
        lf, rf = left.record.assertions(predicate), right.record.assertions(predicate)
        good = False
        comparable = 0
        for a in lf:
            for b in rf:
                ap, bp = period(a, cfg), period(b, cfg)
                if not ap or not bp:
                    continue
                # Different/unknown calendars cannot establish day-level contradictions.
                if a.calendar != b.calendar or a.calendar == "unknown":
                    ap = ((ap[0][0], 1, 1), (ap[1][0], 12, 31))
                    bp = ((bp[0][0], 1, 1), (bp[1][0], 12, 31))
                comparable += 1
                if overlaps(ap, bp):
                    if not good:
                        emit(
                            predicate.upper() + "_PERIOD_COMPATIBLE",
                            "Периоды дат совместимы.",
                            "positive",
                            weight,
                            (a,),
                            (b,),
                        )
                    good = True
                else:
                    serious = a.value.precision == b.value.precision == "exact"
                    emit(
                        predicate.upper() + "_CONFLICT",
                        "Даты противоречат друг другу; обе версии сохранены.",
                        "serious_conflict" if serious else "negative",
                        0,
                        (a,),
                        (b,),
                    )
        conflicts = [e for e in explanations if e.code == predicate.upper() + "_CONFLICT"]
        if conflicts:
            # One penalty per family, never per duplicate assertion.
            index = explanations.index(conflicts[0])
            explanations[index] = conflicts[0].model_copy(
                update={"impact": -cfg.date_penalty * 100 / cfg.total}
            )
        if not comparable:
            emit(
                predicate.upper() + "_MISSING",
                "Нет сопоставимых числовых дат.",
                "missing",
                lf=lf,
                rf=rf,
            )

    la, ra = _age_periods(left, cfg), _age_periods(right, cfg)
    # Birth assertions can support/check age-derived intervals on the other side.
    lb = [
        ((p[0][0], p[1][0]), (f,))
        for f in left.record.assertions("birth_date")
        if (p := period(f, cfg))
    ]
    rb = [
        ((p[0][0], p[1][0]), (f,))
        for f in right.record.assertions("birth_date")
        if (p := period(f, cfg))
    ]
    age_pairs = [(a, b) for aa, bb in ((la, ra), (la, rb), (lb, ra)) for a in aa for b in bb]
    if age_pairs:
        consistent = [(a, b) for a, b in age_pairs if overlaps(a[0], b[0])]
        a, b = (consistent or age_pairs)[0]
        emit(
            "AGE_CONSISTENT" if consistent else "AGE_CONFLICT",
            "Возрастные интервалы рождения совместимы."
            if consistent
            else "Возраст не согласуется с датами.",
            "positive" if consistent else "serious_conflict",
            cfg.age if consistent else -cfg.age_penalty,
            a[1],
            b[1],
        )
        if consistent and len(consistent) != len(age_pairs):
            a, b = next((a, b) for a, b in age_pairs if not overlaps(a[0], b[0]))
            emit(
                "AGE_ALTERNATIVE_CONFLICT",
                "Часть альтернативных возрастных сведений противоречит.",
                "negative",
                -cfg.age_penalty,
                a[1],
                b[1],
            )
    else:
        emit(
            "AGE_MISSING", "Недостаточно связанных сведений о возрасте и дате документа.", "missing"
        )
    # Chronology across documents: a life cannot end before it starts.
    for first, second in ((left, right), (right, left)):
        for birth in first.record.assertions("birth_date"):
            for death in second.record.assertions("death_date"):
                bp, dp = period(birth, cfg), period(death, cfg)
                if bp and dp and bp[0][0] > dp[1][0]:
                    lf, rf = ((birth,), (death,)) if first is left else ((death,), (birth,))
                    emit(
                        "LIFETIME_CONFLICT",
                        "Смерть предшествует возможному рождению.",
                        "serious_conflict",
                        0,
                        lf,
                        rf,
                    )
    life = [i for i, e in enumerate(explanations) if e.code == "LIFETIME_CONFLICT"]
    if life:
        i = life[0]
        explanations[i] = explanations[i].model_copy(
            update={"impact": -cfg.chronology_penalty * 100 / cfg.total}
        )

    groups = (
        (
            "LOCATION",
            {"birth_place", "residence", "residence_place", "death_place", "location"},
            cfg.location,
        ),
        (
            "RELATIVE",
            {"father", "mother", "parent", "spouse", "child", "sibling", "relative"},
            cfg.relative,
        ),
        (
            "SOCIAL",
            {"estate", "occupation", "social_status", "social_position", "status"},
            cfg.social,
        ),
    )
    for label, predicates, weight in groups:
        lf = tuple(f for f in left.record.facts if f.predicate in predicates)
        rf = tuple(f for f in right.record.facts if f.predicate in predicates)
        pairs = []
        for a in lf:
            for b in rf:
                if a.predicate != b.predicate or not a.value.value or not b.value.value:
                    continue
                ak, bk = (
                    (normalize_text(a.value.value).key if len(a.value.value) <= 512 else None),
                    (normalize_text(b.value.value).key if len(b.value.value) <= 512 else None),
                )
                equal = bool(ak and ak == bk)
                if label == "LOCATION" and any(
                    {ak, bk} == {normalize_text(x).key, normalize_text(y).key}
                    for x, y in cfg.location_aliases
                ):
                    equal = True
                if equal:
                    pairs.append((a, b))
        if pairs:
            a, b = pairs[0]
            # Related IDs/hypotheses are never followed; literal names alone are weak.
            emit(
                label + "_MATCH",
                "Совместимые сведения из источников: " + label + ".",
                "positive",
                weight * (0.5 if label == "RELATIVE" else 1),
                (a,),
                (b,),
            )
        elif lf and rf:
            emit(
                label + "_DIFFERENT",
                "Значения различаются; это не доказывает различие людей.",
                "uncertain",
                lf=lf,
                rf=rf,
            )
        else:
            emit(
                label + "_MISSING", "Недостаточно сведений: " + label + ".", "missing", lf=lf, rf=rf
            )
    # Different mention IDs alone do not prove different parents. Compare only
    # unambiguous, exact, multi-token source names, preserving every assertion.
    for role in ("father", "mother"):
        left_parents, right_parents = [], []
        for rec, bucket in ((left, left_parents), (right, right_parents)):
            facts = rec.record.assertions(role)
            if facts and all(
                f.value.precision == "exact"
                and not f.contradicts_ids
                and f.value.value
                and len(f.value.value) <= 512
                and re.fullmatch(
                    r"[а-яѵ]+(?:[- ][а-яѵ]+)+", normalize_text(f.value.value).key or ""
                )
                and len((normalize_text(f.value.value).key or "").split()) >= 2
                and all(len(t) >= 2 for t in (normalize_text(f.value.value).key or "").split())
                for f in facts
            ):
                keys = {normalize_text(f.value.value).key for f in facts}
                if len(keys) == 1:
                    bucket.extend(facts)
        if (
            left_parents
            and right_parents
            and norm.compare(left_parents[0].value.value, right_parents[0].value.value).full.kind
            == "different"
        ):
            emit(
                role.upper() + "_CONFLICT",
                "Различаются однозначно записанные имена родителя одной роли.",
                "serious_conflict",
                -cfg.date_penalty,
                tuple(left_parents),
                tuple(right_parents),
            )
    # Same-source copies cannot provide extra support. Even different sources are not
    # claimed independent; this only measures provenance availability, capped once.
    supported = any(
        e.kind == "positive"
        and e.impact > 0
        and e.code.startswith(("BIRTH_", "DEATH_", "AGE_", "LOCATION_", "RELATIVE_", "SOCIAL_"))
        for e in explanations
    )
    # Explicit surname history can rank a candidate; never create identity or infer
    # a new surname from the spouse. Require separate biographical corroboration.
    if (
        supported
        and not any(e.kind == "serious_conflict" for e in explanations)
        and comparison.given_name.kind in {"exact", "orthographic", "tentative"}
        and comparison.patronymic.kind not in {"different", "fuzzy"}
        and comparison.surname.kind not in {"exact", "orthographic", "tentative"}
    ):
        for previous, other, on_left in ((left, right, True), (right, left, False)):
            variants = [
                f
                for f in previous.record.facts
                if f.predicate in {"maiden_surname", "married_surname"}
                and f.value.precision == "exact"
                and not f.contradicts_ids
                and f.value.original
                and len(f.value.original) <= 120
                and norm._compare(f.value.original, other.surname.original, "surname").kind
                in {"exact", "orthographic", "tentative"}
            ]
            if variants:
                emit(
                    "NAME_ATTESTED_SURNAME_HISTORY",
                    "Смена фамилии указана в источнике; это кандидат, не подтверждение личности.",
                    "positive",
                    cfg.surname * cfg.tentative_credit,
                    lf=tuple(variants) if on_left else (),
                    rf=tuple(variants) if not on_left else (),
                )
                break
    docs_l = {r.document_id for r in lm.source_refs}
    docs_r = {r.document_id for r in rm.source_refs}
    texts_l = {v.sha256 for v in left.inputs}
    texts_r = {v.sha256 for v in right.inputs}
    if supported and docs_l.isdisjoint(docs_r) and texts_l.isdisjoint(texts_r):
        emit(
            "SOURCE_SUPPORT",
            "Сопоставимые признаки имеют ссылки на разные документы; независимость не установлена.",
            "positive",
            cfg.source,
        )
    else:
        emit(
            "SOURCE_NOT_INDEPENDENT",
            "Дополнительная независимая поддержка источников не установлена.",
            "uncertain",
        )
    for side, rec in (("left", left), ("right", right)):
        for fact in rec.record.facts:
            if fact.contradicts_ids:
                emit(
                    "INPUT_CONTRADICTION",
                    "Во входе явно указаны противоречащие утверждения.",
                    "uncertain",
                    lf=(fact,) if side == "left" else (),
                    rf=(fact,) if side == "right" else (),
                )
        if rec.input_status == "stale":
            emit("STALE_INPUT", "Использована устаревшая версия входных данных.", "uncertain")
    if not supported:
        emit("INSUFFICIENT_EVIDENCE", "Недостаточно отличительных сведений сверх ФИО.", "uncertain")
    raw_score = sum(e.impact for e in explanations)
    # Configurable weights cannot turn names alone or a contradicted identity into
    # a high score. Keep the reduction in the same auditable additive explanation.
    cap = 25 if any(e.kind == "serious_conflict" for e in explanations) else 100
    if not supported:
        cap = min(cap, 40)
    if raw_score > cap:
        emit(
            "CONFLICT_SCORE_CAP" if cap == 25 else "NAME_ONLY_SCORE_CAP",
            "Оценка ограничена существенным противоречием или отсутствием биографической поддержки.",
            "uncertain",
            (cap - raw_score) * cfg.total / 100,
        )
    score = round(max(0, min(100, sum(e.impact for e in explanations))), 6)
    return CandidateMatch(
        source_id=lm.id,
        candidate_id=rm.id,
        source_name=left.name,
        candidate_name=right.name,
        name_comparison=comparison,
        score=score,
        explanations=tuple(explanations),
        positives=tuple(e for e in explanations if e.kind == "positive"),
        contradictions=tuple(e for e in explanations if e.kind in {"negative", "serious_conflict"}),
        insufficient=tuple(e for e in explanations if e.kind in {"missing", "uncertain"}),
        config_version=cfg.version,
        config_sha256=cfg.fingerprint,
        dictionary_version=norm.dictionary.version,
        normalizer_sha256=hashlib.sha256(
            (
                NORMALIZER_VERSION + norm.dictionary.model_dump_json() + str(norm.fuzzy_threshold)
            ).encode()
        ).hexdigest(),
    )
