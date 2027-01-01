"""Bound event arguments to original clauses before asking a specialty reader.

Direct lists have determinate roles. Anaphoric and indirect attributions require
both a matching model row and a source witness, rebuilt independently on replay.
"""

import re

from genealogy_extraction import semantic_grounding as grammar
from genealogy_extraction.semantic_family import clauses, partner
from genealogy_extraction.semantic_v4 import ISO, NEG, folded, identity_key

HEADING = re.compile(
    r"(?i)^[ \t]*(?:венчание|регистрация|книга|карточка|семья|ведомость|справка|метрическая|"
    r"подворный|запись|выписка|извещение|уточнение|перемена|заметка|"
    r"[а-яё -]*(?:лист|брак|книга|ведомость|семья|карточка|справка|записи|волости|семьи))\b"
)
# Only split a semicolon introducing an independent assertion. In particular,
# preserve semicolon-separated children as a single enumerated list.
NEW_ASSERTION = re.compile(r";\s+(?=(?:их|у них|в браке) (?:сын|дочь|дети|родил))", re.I)


def clause_ranges(text, spans):
    for start, end in spans:
        line, sep, body = text[start:end].lstrip().partition("\n")
        if (
            sep
            and body.strip()
            and len(line) <= 120
            and HEADING.match(line)
            and not re.search(
                r"[:?!]|родил|умер|скончал|расторг|заключ|вступил|зарегистрир|"
                r"родител|супруг|венчал|женил|замуж",
                line,
                re.I,
            )
            and not (grammar.DENIAL.search(line) or grammar.UNCERTAINTY.search(line))
        ):
            # An undelimited title year is not a date of the following event.
            cut = end - len(body)
            yield start, cut
            start = cut
        for match in NEW_ASSERTION.finditer(text, start, end):
            if grammar.UNCERTAINTY.search(text[start : match.start()]) or grammar.DENIAL.search(
                text[start : match.start()]
            ):
                continue
            yield start, match.start()
            start = match.end()
        yield start, end


ROLE_PAIR = re.compile(
    r"(?:(?:его|ее) )?(?:отец|отцом)(?: записан| указан| назван)?\s*[—–:-]?\s*@0@"
    r", (?:а )?(?:мать|матерью)(?: записана| указана| названа)?\s*[—–:-]?\s*@1@"
    r"(?:, (?:до замужества|урожденная) [а-я-]+)?"
)
PARENTS = re.compile(
    r"@0@ и (?P<spouse>(?:его|ее) супруг[а]? )?@1@ "
    r"(?:названы родителями|указаны родителями|записаны как отец и мать|"
    r"являются родителями|стали родителями)(?: следующих детей| детей)?[ :—–-]+(?P<items>.+)"
)
LIST = re.compile(
    r"(?:(?P<birth>(?:у (?:них|супругов|этой (?:супружеской )?пары)|"
    r"в (?:(?:этой )?семье|(?:этом )?браке)) родил(?:ись|ся|ась))|"
    r"(?:их |у супругов )(?:родные |общие )?дети(?: супругов)?"
    r"(?: записаны(?: следующим образом)?)?|в графах родных детей записаны|"
    r"(?:родные |общие )?дети супругов|их (?:общий |общая )?(?:сын|дочь))"
    r"[ :—–-]+(?P<items>.+)"
)
ITEM = re.compile(
    r"(?:(?:сын|дочь|ребенок) )?@(?P<child>\d+)@"
    r"(?:[, ]+(?:[—–-] )?|\s*\()?"
    r"(?:(?P<born>родивш\w+|родился|родилась|дата рождения)(?: [—–-])? )?"
    r"(?:%(?P<date>\d+)%\)?)?"
)
SEPARATOR = re.compile(r"(?:[,;] (?:(?:и|а) (?:затем )?)?| и )(?=(?:сын |дочь |ребенок )?@)")
BIRTH_LABEL = re.compile(
    r"(?:все |указанные |приведенные |перечисленные |эти )*даты"
    r"(?: в [а-я -]+?)? (?:являются датами рождения|[—–-] даты рождения)(?: детей)?$"
)
WEDDING = re.compile(
    r"(?:@0@(?:, родивш\w+ %0%,)?(?: из [а-я-]+(?: [а-я-]+)?)? и @1@ "
    r"(?:венчались|обвенчались|поженились|зарегистрировали брак|заключили брак|вступили в брак)|"
    r"@0@(?: в %0%)? зарегистрировал[аи]? брак с @1@|"
    r"@0@ женился %0% на @1@|@0@ вышла замуж за @1@|@0@ вступил[а]? в брак с @1@)"
    r"(?: %(?P<date>\d+)%)?"
)
SPOUSES = re.compile(
    r"(?:супругами (?:указаны|названы|записаны) @0@ и @1@|"
    r"@0@ (?:назван|указан|записан) (?:супругом|мужем) @1@|"
    r"@0@ (?:названа|указана|записана) (?:супругой|женой) @1@)"
)
# Introductory phrases are bounded by the first grammatical participant.
INTRO = re.compile(
    r"^(?:в (?:[а-я-]+ ){0,3}(?:карточке|записи|ведомости|книге|выписке|акте|журнале|документе) "
    r"(?:(?:прямо )?(?:сказано|указано|записано|отмечено), что )?|"
    r"после (?:расторжения (?:первого |предыдущего )?брака|развода) )"
)
DATE_OF_UNION = re.compile(
    r"(?:полная )?дата (?:их )?(?:бракосочетания|брака|регистрации) [—–-] %0%"
)
CHANGE = re.compile(
    r"(?:после (?:регистрации|венчания|брака|замужества)|в последующих бумагах) "
    r"(?:(?P<who>@0@|[а-я-]+) )?(?:приняла|носила|взяла) фамилию [а-я-]+"
)
SHORT_BIRTH = re.compile(r"(?P<who>[а-я-]+|ее муж|его жена) родил(?:ся|ась) %0%(?: в [а-я -]+)?")


def clean(body):
    return not (
        grammar.DENIAL.search(body)
        or grammar.UNCERTAINTY.search(body)
        or NEG.search(body)
        or re.search(r"\b(?:опекун|отчим|мачех|пасын|падчер|сводн|чуж|воспитан|бывш)\w*", body)
    )


def named(pair, word):
    forms = grammar.record_name_forms(word)
    hits = [
        m
        for m in pair
        if identity_key(m.name)[0] in forms
        or word in grammar.record_name_forms(identity_key(m.name)[0])
    ]
    return hits[0] if len(hits) == 1 else None


def location(text, start, end):
    raw = text[start:end].strip().rstrip(".!")
    if place := grammar.PLACE.fullmatch(raw):
        return grammar.PLACE_TYPE.sub("", place["place"]).strip()
    return None


def children(tail):
    items = [ITEM.fullmatch(s) for s in SEPARATOR.split(tail)]
    if not all(items) or any(
        (m["born"] and not m["date"]) or m[0].count("(") != m[0].count(")") for m in items
    ):
        return []
    return items


# Separate the role from the reporting verb. Only the two named arguments
# of this assertion may participate, even when the record lists other people.
ATTRIBUTION = r"(?:назван[а]?|указан[а]?|записан[а]?|значится|числится|признан[а]?)"
ROLE = r"(?P<role>отцом|матерью|родителем|сыном|дочерью|ребенком)"
DIRECTED = re.compile(rf"@0@ {ATTRIBUTION} {ROLE} @1@")
INVERTED = re.compile(rf"{ROLE} @0@ {ATTRIBUTION} @1@")
PLURAL = re.compile(r"родителями @0@ (?:указаны|названы|значатся|записаны) @1@ и @2@")


def attributed_roles(body, people, add):
    if PLURAL.fullmatch(body):
        for parent in people[1:]:
            add("parent", parent, people[0], model=True)
        return True
    match = DIRECTED.fullmatch(body) or INVERTED.fullmatch(body)
    if not match:
        return False
    parent_first = match["role"] in {"отцом", "матерью", "родителем"}
    if match.re is INVERTED:
        parent_first = not parent_first
    adult, child = people if parent_first else reversed(people)
    add("parent", adult, child, model=True)
    return True


def child_group(c):
    """Only participants with a grammatical child role or a direct birth event."""
    if not c.people or not clean(c.body):
        return []
    parts = re.split(r"[,;] (?=(?:сын |дочь )?@)", c.body)
    if len(parts) != len(c.people):
        return []
    if not all(
        re.fullmatch(
            rf"(?:их |(?:на|в) [а-я -]+ (?:стоит|назван[а]?|записан[а]?) )?"
            rf"(?:сын |дочь )?@{i}@,? (?:родился|родилась|родивш\w+) %\d+%",
            part,
        )
        for i, part in enumerate(parts)
    ):
        return []
    return c.people


def collective_parents(sequence, i, pair, pair_start, add, rec):
    """Bind an explicit backward reference to exactly two preceding children."""
    c = sequence[i]
    if not i or not clean(c.body):
        return
    if re.fullmatch(
        r"(?:для )?обоих детей родителями названа (?:именно )?(?:указанная )?супружеская пара",
        c.body,
    ):
        adults = pair
        start = pair_start
    elif len(c.people) == 2 and re.fullmatch(
        r"(?:[а-я -]+: )?(?:отец обоих детей — @0@, мать — @1@|"
        r"обоим детям в родительской строке (?:прямо )?указаны @0@ и @1@|"
        r"родителями обоих детей (?:названы|указаны) @0@ и @1@)",
        c.body,
    ):
        adults = c.people
        start = sequence[i - 1].start
    else:
        return
    kids = child_group(sequence[i - 1])
    if len(kids) == 1 and i >= 2 and re.search(r"\b(?:сын|дочь) ", sequence[i - 1].body):
        prior = sequence[i - 2]
        if re.search(r"\b(?:сын|дочь) ", prior.body):
            kids = child_group(prior) + kids
            start = min(start, prior.start)
    if not adults or len(kids) != 2 or any(a in kids for a in adults):
        return
    for child in kids:
        # A second signature can repeat already assigned roles.
        if any(k == "parent" and target == child.ref for k, _, target, *_ in rec.claims):
            continue
        for adult in adults:
            add("parent", adult, child, start=start, model=True)


def birth_legend(body, size):
    # A contrast may negate the other event ("not the date of entry").
    # Quotation marks are allowed only around an explicit grammatical label.
    label = body.partition(", а не даты ")[0]
    if clean(label) and (
        BIRTH_LABEL.search(label)
        or re.fullmatch(
            r"(?:[а-я -]{1,60}: )?(?:цифры|даты) (?:возле|около|рядом с) (?:имен|именами)"
            r" [—–-] (?:дни|даты) рождения",
            label,
        )
    ):
        return True
    return size == 2 and bool(
        re.fullmatch(
            r"(?:против|напротив) обоих детей (?:писарь |составитель )?"
            r"(?:поставил|указал|записал) слов[оа] «родился» (?:или|и) «родилась»",
            body,
        )
    )


def spouses(rec, pair):
    if not pair:
        return False
    refs = {p.ref for p in pair}
    return any(k == "spouse" and {a, b} == refs for k, a, b, *_ in [*rec.claims, *rec.proposals])


def deferred_list(sequence, index):
    """Allow one editorial aside between a list announcement and its contents."""
    # Do not carry a couple across arbitrary sentences or an intervening event.
    entry = sequence[index]
    if not re.fullmatch(
        r"их (?:родные |общие )?дети (?:перечислены|указаны|записаны) "
        r"(?:в продолжении|на обороте)(?: [а-я-]+)?(?:, а не в [а-я -]+)?",
        entry.body,
    ):
        return None
    for nxt in sequence[index + 1 : index + 3]:
        if re.match(r"(?:родные |общие )?дети супругов[ :—–-]", nxt.body):
            return nxt.start
        if not (
            clean(nxt.body)
            and re.fullmatch(r"(?:на полях|в примечании) [а-я ,–—-]+", nxt.body)
            and not re.search(
                r"брак|супруг|семь|родител|сын|доч|дет|родил|расторг|развод", nxt.body
            )
        ):
            break
    return None


def enrich(text, rec):
    seen = {claim[:4] for claim in rec.claims}
    pending = set()
    pair = None
    pair_start = rec.start
    biographies = []
    last_subject = None
    previous_list = []
    # Keep a birth list pending only until its explicit date legend.
    sequence = list(clauses(text, rec))
    divorced = None
    collective_pair = None
    continuation = None
    for i, c in enumerate(sequence):
        body = INTRO.sub("", c.body)
        people, dates = c.people, c.dates

        def add(kind, a, b=None, value=None, *, start=c.start, end=c.end, model=False):
            if not a or a == b or (kind.endswith("_date") and not ISO.fullmatch(value or "")):
                return
            if not (start <= a.start < a.end <= end) or (b and not start <= b.start < b.end <= end):
                return
            x, y = a.ref, b.ref if b else None
            if kind in {"spouse", "marriage_date"}:
                x, y = sorted((x, y))
            key = kind, x, y, value
            if key in seen or key in pending:
                return
            claim = (*key, start, end)
            if model:
                rec.proposals.append(claim)
                pending.add(key)
            else:
                rec.claims.append(claim)
                seen.add(key)

        raw = folded(text[c.start : c.end])
        affirmative = clean(raw)
        if affirmative:
            collective_parents(sequence, i, collective_pair, pair_start, add, rec)
        collective_pair = None
        history, biographies = biographies, []
        former, divorced = divorced, None
        prior, last_subject = last_subject, None
        annotated, previous_list = previous_list, []
        if not people and not dates and annotated and birth_legend(body, len(annotated)):
            for m, value, start in annotated:
                add("birth_date", m, value=value, start=start)
            pair = None
            continue
        if continuation is not None and c.start < continuation:
            continue
        deferred = continuation == c.start
        continuation = None
        if pair and not people and not dates and body.startswith("их "):
            if (resume_at := deferred_list(sequence, i)) is not None and spouses(rec, pair):
                continuation = resume_at
                continue
        if not affirmative or not clean(c.body):
            # A missing wedding date says nothing against the named spouses.
            if pair and re.fullmatch(
                r"(?:самой )?дат[аы] (?:их )?(?:брака|бракосочетания) (?:нет|не заполнена|не указана)",
                body,
            ):
                continue
            pair = None
            continue

        if attributed_roles(body, people, add):
            pair = None
            continue
        if len(people) == 2 and re.fullmatch(r"брак @0@ (?:и|с) @1@ расторгнут(?: %0%)?", body):
            divorced = c
            pair = None
            continue
        if former and (
            again := re.fullmatch(r"после развода ([а-я-]+) вступил[а]? в брак с @0@ %0%", c.body)
        ):
            adult = named(former.people, again[1])
            if adult:
                pair, pair_start = [adult, people[0]], former.start
                add("spouse", *pair, start=pair_start, model=True)
                add("marriage_date", *pair, dates[0][2], start=pair_start, model=True)
                continue
        if pair and len(people) == 2 and re.match(r"(?:сын|дочь) ", body) and child_group(c):
            # Keep the antecedent only for a following explicit collective reference.
            collective_pair = pair
            pair = None
            continue
        if pair and re.fullmatch(
            r"(?:в приложении [а-я -]+ )?(?:назван[а]?|указан[а]?) их (?:сын|дочь) @0@,"
            r" родивш\w+ %0%",
            body,
        ):
            for adult in pair:
                add("parent", adult, people[0], start=pair_start, model=True)
            continue
        if (
            len(people) == 1
            and len(dates) == 1
            and not LIST.fullmatch(body)
            and re.search(r"@0@,? (?:родился|родилась|родивш\w+) %0%(?: в [а-я -]+)?$", body)
        ):
            if place := location(text, dates[0][1], c.end):
                add("birth_place", people[0], value=place)
            last_subject = people[0]
            biographies = [*history[-1:], last_subject]
            if (
                pair
                and not re.search(r"\b(?:другой|другая|тезка)\b", body)
                and (prior_member := partner(pair, last_subject))
            ):
                rec.bindings[last_subject.ref] = prior_member.ref
            else:
                pair = None
            continue

        if len(people) == 2 and ROLE_PAIR.fullmatch(body):
            if prior and re.match(r"(?:его|ее|отцом|матерью) ", body):
                for adult in people:
                    add("parent", adult, prior, start=prior.start, model=True)
            pair, pair_start = people, c.start
            continue

        if len(people) == 2:
            wedding = WEDDING.fullmatch(body)
            listed_spouses = SPOUSES.fullmatch(body)
            if (
                wedding
                or listed_spouses
                or any(
                    k == "spouse"
                    and {x, y} == {m.ref for m in people}
                    and c.start <= lo < hi <= c.end
                    for k, x, y, _, lo, hi in rec.claims
                )
            ):
                pair, pair_start = people, c.start
                if wedding or listed_spouses:
                    add("spouse", *pair, model=bool(listed_spouses))
                if wedding and (wedding["date"] or "женился %0% на" in body):
                    add("marriage_date", *pair, dates[int(wedding["date"] or 0)][2])
                continue

        if (
            not people
            and len(history) == 2
            and (
                witness := re.fullmatch(
                    r"в (?:записи|акте) о (?:венчании|браке) от %0% (?:указано|записано), "
                    r"что ([а-я-]+) и ([а-я-]+) стали супругами",
                    c.body,
                )
            )
        ):
            if (
                named(history, witness[1]) == history[0]
                and named(history, witness[2]) == history[1]
            ):
                pair, pair_start = history, history[0].start
                add("spouse", *pair, start=pair_start, model=True)
                add("marriage_date", *pair, dates[0][2], start=pair_start, model=True)
                continue

        if pair and DATE_OF_UNION.fullmatch(body):
            value = dates[0][2]
            # A registration date needs a marriage antecedent, never just
            # two names, parent labels or a birth registration.
            marriage = spouses(rec, pair)
            if marriage and "регистрации" in body:
                earlier = sequence[i - 1]
                marriage = "брак" in earlier.body and all(
                    value and value.startswith(d[2]) for d in earlier.dates if d[2]
                )
            if marriage:
                add("marriage_date", *pair, value, start=pair_start, model=True)
            continue
        if re.fullmatch(r"(?:в свидетельстве указан )?развод супругов от %0%", body) and spouses(
            rec, pair
        ):
            add("divorce", *pair, start=pair_start)
            add("divorce_date", *pair, dates[0][2], start=pair_start)
            pair = None
            continue

        if pair and (born := SHORT_BIRTH.fullmatch(body)):
            subject = named(pair, born["who"])
            if born["who"] == "ее муж" and "вышла замуж за" in folded(text[pair_start : c.start]):
                subject = pair[1]
            if subject:
                add("birth_date", subject, value=dates[0][2], start=pair_start, model=True)
                if place := location(text, dates[0][1], c.end):
                    add("birth_place", subject, value=place, start=pair_start, model=True)
                last_subject = subject
                continue
        if change := CHANGE.fullmatch(body):
            subject = people[0] if people else None
            if change["who"] not in (None, "она", "@0@"):
                subject = named(pair or [], change["who"])
            elif not people and prior and re.search(r"родилась|родившаяся", sequence[i - 1].body):
                subject = prior
            if not change["who"] and not subject and pair and not prior:
                if "вышла замуж" in folded(text[pair_start : c.start]):
                    subject = pair[0]
            if subject and (people or pair and subject in pair):
                surname = text[c.start : c.end].strip().rstrip(".!").split()[-1]
                if re.fullmatch(r"[А-ЯЁ][а-яё-]+", surname):
                    add(
                        "married_surname",
                        subject,
                        value=surname,
                        start=c.start if people else pair_start,
                        model=True,
                    )
                if pair and (prior_member := partner(pair, subject)) and subject != prior_member:
                    rec.bindings[subject.ref] = prior_member.ref
                continue

        inline = PARENTS.fullmatch(body)
        listed = LIST.fullmatch(body)
        if inline:
            pair, pair_start = people[:2], c.start
            if inline["spouse"]:
                add("spouse", *pair)
        if pair and re.fullmatch(r"их (?:сын|дочь) @0@ (?:родился|родилась) %0% в [а-я -]+", body):
            if place := location(text, dates[0][1], c.end):
                add("birth_place", people[0], value=place)
            continue
        if not pair or not (inline or listed):
            pair = None
            continue
        tail = (inline or listed)["items"]
        items = children(tail)
        if not items or any(people[int(m["child"])] in pair for m in items):
            pair = None
            continue
        indirect = deferred or any(
            f[0] == "spouse" and {f[1], f[2]} == {p.ref for p in pair} for f in rec.proposals
        )
        for item in items:
            minor = people[int(item["child"])]
            for adult in pair:
                add("parent", adult, minor, start=pair_start, model=indirect)
            if item["date"] is not None:
                value = dates[int(item["date"])][2]
                if item["born"] or listed and listed["birth"]:
                    add("birth_date", minor, value=value)
                else:
                    previous_list.append((minor, value, c.start))
    for claim in rec.proposals:
        rec.issues.add("parent" if claim[0] == "parent" else "marriage" if claim[2] else "event")
