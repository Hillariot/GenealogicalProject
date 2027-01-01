"""Independent, conservative source checks for the 4.2 recovery path."""

import re
from collections import Counter
from dataclasses import replace

from genealogy_extraction import semantic_frames as frames
from genealogy_extraction import semantic_pairs as pairs
from genealogy_extraction.semantic_corrections42 import ROLE_VALUE, contradicted
from genealogy_extraction.semantic_family import clauses
from genealogy_extraction.semantic_grounding import DENIAL, UNCERTAINTY
from genealogy_extraction.semantic_life import place_anchor
from genealogy_extraction.semantic_v4 import folded, grounded_events, identity_key
from genealogy_extraction.semantic_v41 import DATES, NEGATIVES, catalog, claim_key, supported_date

PARENTS = {"parent", "biological_parent", "adoptive_parent"}
COUPLE = {"marriage_date", "divorce_date", "spouse", "divorce"}
OUTSIDER = re.compile(
    r"\b(?:крестн\w*|восприемни\w*|свидетел(?:ь|и|я|ем|ями|ей)|поручител\w*|гост[ьи]|"
    r"опекун\w*|отчим\w*|мачех\w*|вну[кч]\w*|племян\w*|сосед(?:а|ями|ка|и|ей|ом|ку)?|пасын\w*|падчер\w*)\b"
)
SIMPLE = re.compile(
    r"@0@(?:\s*[-—–:]\s*| )(?:(?:это|был|была|является|приходится|доводится|"
    r"назван[а]?|указан[а]?|записан[а]?) )?"
    r"(?P<qual>биологическ\w+ |кровн\w+ |приемн\w+ |родн\w+ )?"
    r"(?P<role>отец|отцом|мать|матерью|родитель|родителем|папой|мамой|"
    r"сын|сыном|дочь|дочерью|ребенок|ребенком|(?:официально )?(?:усыновил|удочерил)а?) @1@"
)
PAIR = re.compile(
    r"(?:@0@ и @1@ (?:состоят|состояли) в браке|"
    r"(?:супруги|родители|отец и мать)\s*[—–:-]?\s*@0@ и @1@|"
    r"@0@ и @1@ [—–-] (?:супруги|родители)|"
    r"(?:вдовец |вдова )?@0@ (?:повторно |вторично )?(?:женился на|вышла замуж за|заключил[а]? брак с|"
    r"вступил[а]? в брак с) @1@(?: %0%)?|брак @0@ и @1@ (?:заключен|зарегистрирован)(?: %0%)?)"
)
DIVORCE = re.compile(
    r"(?:брак @0@ и @1@ (?:был )?расторгнут|@0@ и @1@ (?:развелись|расторгли брак))(?: %0%)?"
)
LIST = re.compile(
    r"(?:у них (?:родились|было (?:двое|трое|четверо) детей)|их (?:сыновья|дочери)|"
    r"дети (?:этой пары|супругов))\s*[:—–-]?\s+(?P<items>.+)"
)
INLINE = re.compile(
    r"@0@ и @1@\s*[-—–:]?\s*(?P<role>биологические |приемные )?"
    r"(?:родители|стали родителями|имели детей)(?: детей| ребенка)?[ :—–-]+(?P<items>.+)"
)


def role_edges(source, rec):
    """Match complete clauses with occurrence IDs. Never infer spouses from co-parenthood."""
    pair = previous = prior_clause = divorced = None
    for clause in clauses(source, rec):
        former, divorced = divorced, None
        before, prior_clause = prior_clause, clause
        body = frames.INTRO.sub("", clause.body)
        people = clause.people
        start, end = clause.start, clause.end
        old, previous = previous, None
        clean = pairs.ADOPTION.sub("", body)
        if (
            pair
            and not people
            and re.fullmatch(
                r"(?:самой )?дат[аы] (?:их )?(?:брака|бракосочетания) (?:нет|не заполнена|не указана)",
                body,
            )
        ):
            continue
        if (
            DENIAL.search(clean)
            or UNCERTAINTY.search(clean)
            or OUTSIDER.search(body)
            or pairs.NOT_FINAL.search(body)
        ):
            pair = None
            continue
        if (
            pair
            and not people
            and (frames.CHANGE.fullmatch(body) or frames.DATE_OF_UNION.fullmatch(body))
        ):
            continue
        if pair and not people and (short := frames.SHORT_BIRTH.fullmatch(body)):
            if frames.named(pair[0], short["who"]) or short["who"] in {"ее муж", "его жена"}:
                continue
        if (
            before
            and len(people) == 2
            and re.fullmatch(
                r"(?:родители обоих детей\s*[—–:-]|родителями обоих детей (?:указаны|названы)|"
                r"обоим детям (?:в [а-я -]+ )?(?:прямо )?указаны) @0@ и @1@",
                body,
            )
        ):
            children = frames.child_group(before)
            if len(children) == 2 and not OUTSIDER.search(before.body):
                for child in children:
                    for adult in people:
                        yield "parent", adult.ref, child.ref, None, before.start, end
            pair = None
            continue
        if (
            former
            and len(people) == 1
            and (
                again := re.fullmatch(
                    r"после развода ([а-я-]+) (?:снова |повторно )?вступил[а]? в брак с @0@(?: %0%)?",
                    clause.body,
                )
            )
        ):
            adult = frames.named(former.people, again[1])
            if adult:
                pair = [adult, people[0]], former.start
                yield "spouse", adult.ref, people[0].ref, None, former.start, end
                if len(clause.dates) == 1:
                    yield (
                        "marriage_date",
                        adult.ref,
                        people[0].ref,
                        clause.dates[0][2],
                        former.start,
                        end,
                    )
            continue
        if len(people) == 1 and re.fullmatch(
            r"(?:[а-я -]+ )?@0@,? (?:родился|родилась|родивш\w+) %0%(?: в [а-я -]+)?", body
        ):
            previous = people[0]
            pair = None
            continue
        if len(people) == 2:
            a, b = people
            if direct := SIMPLE.fullmatch(body):
                role = direct["role"]
                if role.startswith(("сын", "доч", "ребен")):
                    a, b = b, a
                kind = (
                    "adoptive_parent"
                    if pairs.ADOPTION.search(body)
                    else "biological_parent"
                    if (direct["qual"] or "").startswith(("биолог", "кров"))
                    else "parent"
                )
                yield kind, a.ref, b.ref, None, start, end
                pair = None
                continue
            if DIVORCE.fullmatch(body):
                divorced = clause
                yield "divorce", a.ref, b.ref, None, start, end
                if len(clause.dates) == 1:
                    yield "divorce_date", a.ref, b.ref, clause.dates[0][2], start, end
                pair = None
                continue
            if frames.ROLE_PAIR.fullmatch(body) or re.fullmatch(
                r"(?:его|ее) родители\s*[:—–-]?\s*@0@ и @1@", body
            ):
                if old and re.match(r"(?:его|ее|отцом|матерью) ", body):
                    for adult in people:
                        yield "parent", adult.ref, old.ref, None, old.start, end
                pair = people, start
                continue
            if (
                frames.WEDDING.fullmatch(body)
                or frames.SPOUSES.fullmatch(body)
                or PAIR.fullmatch(body)
            ):
                pair = people, start
                if not re.search(r"родители|отец и мать", body):
                    yield "spouse", a.ref, b.ref, None, start, end
                    if len(clause.dates) == 1 and "родивш" not in body:
                        yield "marriage_date", a.ref, b.ref, clause.dates[0][2], start, end
                continue
        if len(people) == 3 and frames.PLURAL.fullmatch(body):
            for adult in people[1:]:
                yield "parent", adult.ref, people[0].ref, None, start, end
            pair = None
            continue
        inline = frames.PARENTS.fullmatch(body) or INLINE.fullmatch(body)
        if inline:
            pair = people[:2], start
        listing = inline or frames.LIST.fullmatch(body) or LIST.fullmatch(body)
        if not pair or not listing:
            pair = None
            continue
        adults, low = pair
        tail = re.sub(r" в (?:селе |городе |деревне )?[а-я-]+$", "", listing["items"])
        tail = re.sub(r"^(?:два сына|две дочери|двое детей|трое детей)\s*[:—-]\s*", "", tail)
        items = frames.children(tail)
        children = [people[int(item["child"])] for item in items]
        number = re.search(r"\b(двое|два|две|трое|четверо) (?:детей|сына|дочери)", body)
        if number and len(children) != {"трое": 3, "четверо": 4}.get(number[1], 2):
            pair = None
            continue
        if not items or children != people[2 if inline else 0 :]:
            pair = None
            continue
        qualifier = listing.groupdict().get("role")
        kind = {"биологические ": "biological_parent", "приемные ": "adoptive_parent"}.get(
            qualifier, "parent"
        )
        for child in children:
            for adult in adults:
                yield kind, adult.ref, child.ref, None, low, end


def enrich(source, rec):
    existing = {claim_key(row, 7) for row in (*rec.claims, *rec.proposals, *rec.alternatives)}
    for row in role_edges(source, rec):
        key = claim_key(row, 7)
        # A labelled full date for this very pair can refine a year in the
        # marriage clause. Do not introduce the year as a competing event.
        if (
            key[0] in DATES
            and key[3]
            and any(
                old[:3] == key[:3] and old[3] and old[3].startswith(key[3] + "-")
                for old in existing
            )
        ):
            continue
        if key not in existing and (row[0] not in DATES or row[3]):
            rec.proposals.append(row)
            existing.add(key)


POSSESSIVE_ROLE = re.compile(
    r"^(его|ее) (?P<role>(?:биологическ\w+ |приемн\w+ |родн\w+ )?(?:дети|сыновья|дочери|сын|дочь|родители|отец|мать))\b"
)


NEURAL_POSSESSIVE_ROLE = re.compile(
    r"^(его|ее) (?P<role>(?:(?:перв|втор|трет|старш|младш|единственн)\w+ )?"
    r"(?:биологическ\w+ |приемн\w+ |родн\w+ )?"
    r"(?:дети|сыновья|дочери|сын|сыном|дочь|дочерью|ребенок|ребенком|"
    r"родители|родителями|отец|отцом|мать|матерью))\b"
)


def valid_possessive_scope(source, rec, row):
    """The common gate also covers claims produced by older record grammars."""
    from genealogy_extraction.semantic_discovery42 import possessive_owner

    _, adult, child, _, start, end = row
    people = {m.ref: m for m in rec.mentions}
    for c in clauses(source, rec):
        if c.start >= end or c.end <= start:
            continue
        label = (NEURAL_POSSESSIVE_ROLE if rec.revision >= 8 else POSSESSIVE_ROLE).match(c.body)
        if not label:
            continue
        parent_role = label["role"].split()[-1] in {
            "родители",
            "родителями",
            "отец",
            "отцом",
            "мать",
            "матерью",
        }
        owner, listed = (child, adult) if parent_role else (adult, child)
        present = {m.ref for m in c.people}
        if rec.revision >= 8 and owner in present and listed not in present:
            # The named participant is the stated role, not the antecedent
            # of its possessive pronoun. Reversed IDs cannot be repaired by
            # a model vote, even when both names appear in a wider quote.
            return False
        if listed not in present:
            continue
        known = people.get(owner)
        # Do not silently use a neighbouring member of the wrong gender.
        if not known or known.end > c.start or not possessive_owner(known.name, label[1]):
            return False
    return True


# These are explicit *negative* controls only. They are not a catalogue of
# allowed relationship phrases: the separately queried Reviewer decides the
# meaning of an attested, locatable proposition.
NON_FAMILY_ROLE = re.compile(
    r"\b(?:сосед\w*|сослужив\w*|коллег\w*|друз\w*|друг(?:а|ом|у)?|знаком\w*|"
    r"работал[аи]?|служил[аи]?|учил[аи]сь|однокласс\w*|однокурс\w*|"
    r"учител\w*|ученик\w*|приглаш\w*|свидетел\w*|присутств\w*|"
    r"брат\w*|сестр\w*|дед\w*|бабуш\w*|дяд\w*|тет\w*|вну[кч]\w*|племян\w*|"
    r"познакомил\w*|встретил\w*|посетил\w*|проживал\w*|подписал\w*|"
    r"пришел|пришла|пришли|играл[аи]?|партнер\w*)\b"
)


# These describe a different or unspecified relationship, not an asserted
# parenthood or a completed union. They are intentionally negative controls,
# never a requirement that a positive relation match a fixed expression.
OTHER_ASSOCIATION = re.compile(
    r"\b(?:однофамил\w*|тезк\w*|сотоварищ\w*|соплеменн\w*|"
    r"родственник\w*|родственниц\w*|член\w* (?:одной|этой|той же|общей) семьи|"
    r"в гостях|(?:жил[аи]?|жили|проживал[аи]?|проживали) "
    r"(?:вместе|одной семьей|в (?:одной семье|одном доме|одном домохозяйстве)))\b"
)
SIMULATED_ROLE = re.compile(
    r"\b(?:притвор\w*|прикидыва\w*|изобража\w*|изобрази\w*|"
    r"выда(?:вал[аи]?|вали|ет|ют|л[аи]?|ли) себя за|"
    r"(?:играл[аи]?|играли|сыграл[аи]?|сыграли|исполнял[аи]?|исполняли) роль)\b"
)
UNCOMPLETED_UNION = re.compile(
    r"\b(?:помолв\w*|обруч\w*|сговорен\w*|"
    r"жених(?:а|у|ом|и|ов|ам|ами|ах|е)?|"
    r"невест(?:а|ы|е|у|ой|ою|ам|ами|ах)?|"
    r"сожител\w*|сожительств\w*)\b"
)


# A separate assertion can coexist with a non-specific status. For example,
# someone may be both a relative and a spouse, or marry after an engagement.
# This exception to a *negative* control requires an independently explicit
# completed event, not merely a nearby word meaning "family" or "wedding".
SEPARATE_UNION = re.compile(
    r"\b(?:расписались|поженились|обвенчались|"
    r"заключил[аи]? брак|вступил[аи]? в брак)\b"
)


def unsupported_neural_status(kind, body, quote):
    """Reject alternate roles unless a distinct asserted event also occurs."""
    if SIMULATED_ROLE.search(body):
        return True
    negative = [OTHER_ASSOCIATION]
    if kind in COUPLE:
        negative.append(UNCOMPLETED_UNION)
    if not any(pattern.search(body) for pattern in negative):
        return False

    # A relationship status alone must not authorize a date even if a distinct
    # event occurs elsewhere in the clause; the positive event and date need
    # their own unambiguous binding.
    if kind in DATES:
        return True
    parts = re.split(r"\s*[,;]\s*", body)
    for part in parts:
        if any(pattern.search(part) for pattern in negative):
            continue
        if kind in PARENTS and SIMPLE.fullmatch(part) and pairs.PARENT.search(quote):
            return False
        if kind == "spouse" and SEPARATE_UNION.search(part) and SEPARATE_UNION.search(quote):
            return False
        if kind == "divorce" and pairs.DIVORCE.search(part) and pairs.DIVORCE.search(quote):
            return False
    return True


# This is a structural exception to the two-occurrence gate, not a fact
# extractor. A complete named role list can partition participants without
# treating adjacent names as relationships. Only a proposed pair is checked.
_GROUP_PARENT_LISTS = (
    (1, re.compile(r"(?:дети|сыновья|дочери) @0@\s*[:—–-]\s*(?P<items>.+)")),
    (
        1,
        re.compile(
            r"у @0@ (?:было (?P<count>двое|трое|четверо) детей|родились дети)"
            r"\s*[:—–-]\s*(?P<items>.+)"
        ),
    ),
    (
        2,
        re.compile(
            r"@0@ и @1@ (?:были родителями|названы родителями|указаны родителями|"
            r"являются родителями|стали родителями) "
            r"(?:(?P<count>двух|трех|четырех) |следующих )?детей"
            r"\s*[:—–-]\s*(?P<items>.+)"
        ),
    ),
)
_GROUP_COUNTS = {"двое": 2, "двух": 2, "трое": 3, "трех": 3, "четверо": 4, "четырех": 4}


def explicit_group_pair(source, clause, row, refs):
    """Check a model-proposed ordinary parent edge in a fully attested role list."""
    from genealogy_extraction.semantic_bindings42 import distinct

    kind, adult, child, value, start, end = row
    if kind != "parent" or value is not None or len(clause.people) < 3:
        return False
    if (
        set(refs) != {m.ref for m in clause.people}
        or not distinct(clause.people)
        or any(source[m.start : m.end] != m.name for m in clause.people)
        # No missing role marker, list member, or non-punctuation suffix.
        or source[clause.start : start].strip()
        or source[end : clause.end].strip(" \t\r\n.!")
    ):
        return False
    for adults, pattern in _GROUP_PARENT_LISTS:
        if not (match := pattern.fullmatch(clause.body)):
            continue
        members = frames.children(match["items"])
        # The list must consume all remaining occurrence addresses exactly
        # once, in source order. Never infer a sibling, spouse or extra edge.
        indices = [int(item["child"]) for item in members]
        if indices != list(range(adults, len(clause.people))):
            return False
        declared = match.groupdict().get("count")
        if declared and len(indices) != _GROUP_COUNTS[declared]:
            return False
        return adult in {m.ref for m in clause.people[:adults]} and child in {
            clause.people[i].ref for i in indices
        }
    return False


def neural_relation_scope(source, rec, row, refs):
    """No positive event grammar. Keep a bounded, explicit source proposition.

    This is not a semantic classifier. It excludes structurally unsupported,
    cross-record, clipped, contradictory and clearly non-family propositions.
    A model confirmation is still required by the independent review gate.
    """
    kind, a, b, _, start, end = row
    if not b or a == b or a not in refs or b not in refs:
        return False
    if end - start > 1000 or re.search(r"\n[ \t]*\n", source[start:end]):
        return False
    quote = folded(source[start:end])
    if "?" in quote or re.match(r"\s*\?", source[end : rec.end]):
        return False
    # An occurrence must match the source byte-for-character, not merely a
    # spelling guessed by the model. Both IDs are independent source anchors.
    if any(source[m.start : m.end] != m.name for m in (refs[a], refs[b])):
        return False
    owners = [c for c in clauses(source, rec) if c.start < end and start < c.end]
    if not 1 <= len(owners) <= 3:
        return False
    group = len(refs) > 2 and len(owners) == 1 and explicit_group_pair(source, owners[0], row, refs)
    if len(refs) != 2 and not group:
        return False
    masked = list(source[start:end])
    for m in refs.values():
        masked[m.start - start : m.end - start] = " " * (m.end - m.start)
    if not re.search(r"\b[а-яa-z]{3,}\b", folded("".join(masked))):
        return False  # names and punctuation alone are not a proposition
    # A third named participant outside the chosen quote but inside its
    # grammatical clause can change which person a relationship concerns.
    if not group and {m.ref for c in owners for m in c.people} - {a, b}:
        return False
    if len(owners) > 1 and not re.search(
        r"\b(?:его|ее|их|он|она|они|ему|ей|эт[аои]\w*|указанн\w*)\b", quote
    ):
        return False  # separate statements without a source-local reference
    for c in owners:
        body = c.body
        if (
            "?" in source[c.start : c.end]
            or DENIAL.search(body)
            or UNCERTAINTY.search(
                pairs.ADOPTION.sub("", body) if kind == "adoptive_parent" else body
            )
            or pairs.MISSING.search(body)
            or OUTSIDER.search(body)
            or NON_FAMILY_ROLE.search(body)
            or pairs.NOT_FINAL.search(body)
        ):
            return False
    # Specialised types require their literal distinguishing attribute, not
    # an inferred biological/adoptive relation from a generic parent assertion.
    for prior in (*rec.claims, *rec.proposals, *rec.review_bindings, *role_edges(source, rec)):
        if set(prior[1:3]) != {a, b} or not (start < prior[5] and prior[4] < end):
            continue
        # A known explicit local role can disprove a neural suggestion, but
        # absence of a parsed role never prevents independent semantic review.
        if (kind in PARENTS and prior[0] in COUPLE) or (kind in COUPLE and prior[0] in PARENTS):
            return False
        if kind in PARENTS and prior[0] in PARENTS and prior[1:3] != (a, b):
            return False
    if kind == "adoptive_parent" and not pairs.ADOPTION.search(quote):
        return False
    if kind == "biological_parent" and not re.search(r"\b(?:биологическ|кровн|родн)\w*\b", quote):
        return False
    if kind == "parent" and (
        pairs.ADOPTION.search(quote) or re.search(r"\b(?:биологическ|кровн)\w*\b", quote)
    ):
        return False
    if kind in COUPLE and pairs.ADOPTION.search(quote):
        return False
    return True


def valid_scope(source, rec, row):
    """Common vetoes, also applied on reconstruction and to neural confirmations."""
    kind, a, b, value, s, e = row
    if kind in NEGATIVES:
        return True
    refs = {m.ref: m for m in rec.mentions if s <= m.start < m.end <= e}
    if a not in refs or b and b not in refs:
        return False
    if kind == "married_surname" and (not value or ROLE_VALUE.fullmatch(folded(value))):
        return False
    known = tuple(row) in (*rec.claims, *rec.proposals, *rec.alternatives, *rec.review_bindings)
    open_neural = rec.revision >= 8 and kind in PARENTS | COUPLE and not known
    if (
        rec.revision >= 8
        and kind in PARENTS | COUPLE
        and ("?" in source[s:e] or re.match(r"\s*\?", source[e : rec.end]))
    ):
        return False
    if open_neural and not neural_relation_scope(source, rec, row, refs):
        return False
    if (
        not open_neural
        and rec.supplemental.intersection((a, b))
        and tuple(row) not in rec.review_bindings
    ):
        # No partial relation across a record or a third person's assertion.
        if kind in PARENTS | COUPLE:
            owners = [c for c in clauses(source, rec) if c.start < e and s < c.end]
            if len(owners) != 1 or {m.ref for m in owners[0].people} != {a, b}:
                return False
            body = owners[0].body
            if kind == "spouse" and not re.fullmatch(
                r"@0@ (?:женился на|вышла замуж за|вступил[аи]? в брак с|состоял[аи]? в браке с|"
                r"(?:был[а]? )?(?:мужем|женой|супругом|супругой)) @1@|"
                r"@0@ и @1@ (?:поженились|обвенчались|заключили брак)",
                body,
            ):
                return False
            if kind in PARENTS:
                from genealogy_extraction.semantic_discovery42 import given

                if not re.fullmatch(r"@0@ .+ @1@", body):
                    return False
                first, last = sorted((refs[a], refs[b]), key=lambda m: m.start)
                if first.ref in rec.supplemental and not given(first.name.split()[0], "nomn"):
                    return False
                case = "accs" if re.search(r"усыновил|удочерил", body) else "gent"
                if last.ref in rec.supplemental and not given(last.name.split()[0], case):
                    return False
                if kind == "parent" and re.search(
                    r"биологическ|родн|кровн|приемн|усынов|удочер", body
                ):
                    return False
    if kind in PARENTS and (
        not pairs.agrees_with_roles(rec, row) or not valid_possessive_scope(source, rec, row)
    ):
        return False
    if kind in PARENTS | COUPLE | {"married_surname", "maiden_surname"} and contradicted(
        source, rec, row
    ):
        return False
    if kind in DATES and not supported_date(source, rec, s, e, value, kind, a):
        return False
    if kind in COUPLE and not known and not open_neural:
        # A reference to somebody else's wedding does not bind the two named people.
        if not any(
            {m.ref for m in c.people} == {a, b}
            and (
                DIVORCE.fullmatch(c.body)
                if kind.startswith("divorce")
                else re.search(
                    r"\b(?:обвенчались|поженились|венчались|вступил[аи]? в брак|"
                    r"зарегистрировал[аи]? брак|заключил[аи]? брак|женился|вышла замуж|"
                    r"супруг(?:и|ом|ой)|мужем|женой|состоял[аи]? в браке)\b",
                    c.body,
                )
            )
            for c in clauses(source, rec)
            if s < c.end and c.start < e
        ):
            return False
    if kind in PARENTS and not known:
        # A model-only relation needs a directed link, not just a role somewhere
        # in a quote. Reject reversed adoption and child-first expressions too.
        left, right = sorted((refs[a], refs[b]), key=lambda m: m.start)
        link = " ".join(folded(source[left.end : right.start]).split()).strip(" ,—–-:")
        role = re.fullmatch(
            r"(?:(?:по документам|согласно записи|официально) )?"
            r"(?:(?:был[а]? )?(?:назван[а]?|записан[а]?|указан[а]?|являлся|являлась|"
            r"является|приходится|доводится|был|была) )?"
            r"(?:родн\w* |биологическ\w* |приемн\w* )?"
            r"(?P<who>отец|отцом|мать|матерью|родителем|папой|мамой|сын|сыном|дочь|дочерью|"
            r"ребенком|усыновил[а]?|удочерил[а]?)",
            link,
        )
        # A recognized explicit direction may veto a reversed edge, but the
        # 4.3 neural candidate is not required to match this fixed grammar.
        if (not role and not open_neural) or (
            role and (role["who"].startswith(("сын", "доч", "ребен")) != (left.ref == b))
        ):
            return False
    if kind in PARENTS | COUPLE:
        quote = folded(source[s:e])
        if kind == "adoptive_parent":
            quote = pairs.ADOPTION.sub("", quote)
        if pairs.reversed_parent(source, rec, row) or identity_key(refs[a].name) == identity_key(
            refs[b].name
        ):
            return False
        # A clipped quote may hide a negation, a witness or a prospective event.
        for c in clauses(source, rec):
            if c.start >= e or c.end <= s:
                continue
            check = pairs.ADOPTION.sub("", c.body) if kind == "adoptive_parent" else c.body
            if not any(m.ref in (a, b) for m in c.people) and not re.search(
                r"брак|развод|расторг|пожен|дети|родител", check
            ):
                continue
            if re.fullmatch(
                r"(?:самой )?дат[аы] (?:их )?(?:брака|бракосочетания) (?:нет|не заполнена|не указана)",
                check,
            ):
                continue
            # A contrast about where a list appears does not negate parenthood.
            if not c.people and re.fullmatch(
                r"их (?:родные |общие )?дети (?:перечислены|указаны|записаны) [а-я -]+, а не в [а-я -]+",
                check,
            ):
                continue
            if DENIAL.search(check) or UNCERTAINTY.search(check) or OUTSIDER.search(check):
                return False
            if rec.revision >= 8 and unsupported_neural_status(kind, check, quote):
                return False
            if kind in COUPLE and (pairs.NOT_FINAL.search(check) or pairs.ATTENDEES.search(check)):
                return False
            if kind in {"parent", "biological_parent"} and pairs.OTHER_ROLE.search(check):
                return False
        if (
            rec.revision < 8
            and kind in {"parent", "biological_parent"}
            and not pairs.PARENT.search(quote)
            and "родил" not in quote
        ):
            return False
    return True


def consistency_index(source, records, ids):
    # Include incompatible siblings even when their network request failed.
    projected = [
        replace(r, claims=[row for row in catalog(r, r.start, r.end) if row[0] not in NEGATIVES])
        for r in records
    ]
    return {
        (p.predicate, p.subject, p.related, p.start, p.end)
        for p in grounded_events(source, projected, ids, Counter())
    }


def classify(page, rec, items):
    """Require a second source binding and full-document consistency for fallback."""
    source = page.text
    roles = list(role_edges(source, rec))
    mentions = {m.ref: m for m in rec.mentions}
    ids = page.mapping
    safe = page.consistent_claims
    result = {}
    for fid, row in items.items():
        kind, a, b, value, s, e = row
        x, y = ids[a], ids.get(b)
        if kind in PARENTS:
            x, y = y, x
        elif kind in {"spouse", "marriage_date"}:
            x, y = sorted((x, y))
        if not valid_scope(source, rec, row) or (
            kind not in NEGATIVES
            and not (rec.revision >= 8 and kind in PARENTS | COUPLE)
            and (kind, x, y, s, e) not in safe
        ):
            result[fid] = "conflict"
            continue
        result[fid] = "ambiguous"
        if any(
            len(identity_key(mentions[ref].name)) < 2
            or "." in mentions[ref].name
            or source[mentions[ref].start : mentions[ref].end] != mentions[ref].name
            for ref in (a, b)
            if ref
        ):
            continue
        if kind in PARENTS | COUPLE:
            certain = any(
                claim_key(r, 7) == claim_key(row, 7) and s <= r[4] and r[5] <= e for r in roles
            )
        elif kind in {"birth_date", "death_date"}:
            certain = any(
                ev.person == a
                and ev.kind + "_date" == kind
                and s <= ev.cue < e
                and any(s <= i < j <= e and date == value for i, j, date in ev.dates)
                for ev in rec.life
            )
        elif kind in {"birth_place", "death_place"}:
            certain = place_anchor(source, rec, kind, a, value, s, e) is not None
        else:
            certain = kind == "married_surname" and pairs.surname_supported(source, rec, row)
        if certain:
            result[fid] = "proven"
    return result
