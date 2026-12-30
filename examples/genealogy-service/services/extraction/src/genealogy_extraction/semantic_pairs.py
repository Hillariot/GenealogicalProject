"""Local evidence for model-supplied kinship, independent of the family templates."""

import re

from genealogy_extraction.semantic_grounding import DENIAL, JOINT, UNCERTAINTY
from genealogy_extraction.semantic_v4 import folded, segments

# A stem like "разв" also matches "развели огонь", "разводили" and "развитие".
UNION = re.compile(rf"\b{JOINT}\b")
UNION_AND_DIVORCE = re.compile(
    rf"@0@ и @1@ {JOINT}(?: %(?P<wedding>\d+)%)?(?:, (?:а |и )?| и )"
    r"(?:(?:в )?%(?P<before>\d+)% )?"
    r"(?:развелись|расторгли брак|брак (?:расторгли|(?:был )?расторгнут))"
    r"(?: %(?P<after>\d+)%)?"
)
DIVORCE = re.compile(
    r"\b(?:развел(?:ись|ся|ась)|разведен[аы]?|развод(?:а|ом)?|расторг(?:нут[аы]?|ли|ла)?)\b"
)
NOT_FINAL = re.compile(
    r"\b(?:заявлен\w*|ходатайств\w*|иск|иска|обсужда\w*|обсуд\w*|намерен\w*|планир\w*|собирал\w*|"
    r"хотел\w*|решил\w*|просил\w*|намеревал\w*|ожида\w*|договорил\w*|отказ\w*|"
    r"отмен\w*|предстоящ\w*|предложил\w*|назначил\w*|планы|планах)\b"
)
MISSING = re.compile(
    r"\b(?:не (?:указ|установ|извест|назван|запис|подтвержд|сохран|найден|отмеч|"
    r"обнаруж|приведен|привод|сообщ|упомян|ясн|заполн)\w*|неизвест\w*|нет сведений|"
    r"нет (?:данных|записи|свидетельства|даты)|(?:данных|сведений|записи|даты) нет)\b"
)
CO_PARENTS = re.compile(
    r"\b(?:родители|родителями|отец и мать|мать и отец|отцом и матерью|матерью и отцом)\b"
)
ATTENDEES = re.compile(
    r"\b(?:гост\w*|приглаш\w*|присутств\w*|посетил\w*|пришли|поехали|приехали|"
    r"на свадьбу|на бракосочетание|записи о браке|свадьб\w* друзей)\b"
)
PARENT = re.compile(
    r"\b(?:отец|отц(?:а|у|ом|е|ы|ами|ов)|мать|матер(?:ь|и|ью|ей|ями)|"
    r"пап(?:а|ы|е|у|ой)|мам(?:а|ы|е|у|ой)|родител\w*|сын(?:а|у|ом|овья|овей)?|"
    r"доч(?:ь|ери|ерью|ерей|ка)|дети|детей|ребен(?:ок|ка)|родила|родившая)\b"
)
OTHER_ROLE = re.compile(
    r"\b(?:крестн\w*|духовн\w*|посажен\w*|названый|названая|опекун\w*|"
    r"отчим\w*|мачех\w*|пасын\w*|падчер\w*|сводн\w*|неродн\w*|приемн\w*)\b"
)
ADOPTION = re.compile(r"\b(?:усынов|удочер|приемн)\w*\b")
WEDDING = re.compile(
    r"\b(?:брак(?:а|е|ом|осочетани\w*)?|супруг\w*|муж(?:а|ем|у)?|жен(?:а|ой|ы|у|ат\w*|ился)|"
    r"замуж\w*|поженил\w*|венча\w*|обвенча\w*|свадьб\w*|гименея)\b"
)
WITNESS = re.compile(
    r"\b(?:свидетел(?:ь|и|я|ем|ями|ей)|гости|гостями|присутствовал[аи]?|"
    r"поручител(?:ь|и|ями)|подписал[аи]?|заверил[аи]?|приглашен[аы]?)\b"
)
CHANGE = re.compile(
    r"\b(?:(?:принял|носил|взял|получил)а? (?:новую )?фамилию|"
    r"сменил[а]? (?:свою )?фамилию на)\s+([А-ЯЁ][а-яё-]+)\b"
)


def divorce_event(body):
    """Distinguish a completed divorce from plans and other kinds of termination."""
    if NOT_FINAL.search(body):
        return False
    for hit in DIVORCE.finditer(body):
        if hit[0].startswith("расторг"):
            if not re.search(r"\bбрак(?:а|е|ом)?\b", body) or re.search(
                r"\b(?:договор\w*|контракт\w*|соглашени\w*|помолвк\w*)\b", body
            ):
                continue
        if hit[0].startswith("развод") and not (
            re.search(r"\b(?:супруг\w*|брак\w*|оформ\w*|зарегистрир\w*|состоялся|дата)\b", body)
            or re.match(r"^(?:их )?развод\b", body)
        ):
            continue
        return True
    return False


def _attested_role(body, kind):
    if kind == "adoptive_parent":
        return ADOPTION.search(body)
    if kind in {"parent", "biological_parent", "no_parent"}:
        return PARENT.search(body) and not OTHER_ROLE.search(body) and not CO_PARENTS.search(body)
    if kind in {"divorce", "divorce_date"}:
        return divorce_event(body)
    return WEDDING.search(body) and not divorce_event(body) and not NOT_FINAL.search(body)


def _assertions(text, rec):
    for start, end in segments(text, rec.start, rec.end):
        # A witness list may share a sentence with the couple.
        witness = WITNESS.search(folded(text[start:end]))
        if witness:
            end = start + witness.start()
        if start < end:
            yield start, end


def agrees_with_roles(rec, item):
    """A clipped model quote cannot reverse or retype a complete local assertion."""
    kind, a, b = item[:3]
    parents = {"parent", "adoptive_parent", "biological_parent"}
    if rec.revision != 7 or kind not in parents:
        return True
    evidence = [row for row in rec.review_bindings if row[0] in parents]
    if not evidence:
        return True
    participants = [m for m in rec.mentions if m.ref in (a, b)]
    if len(participants) != 2:
        return False
    applicable = [
        row for row in evidence if all(row[4] <= m.start < m.end <= row[5] for m in participants)
    ]
    return not applicable or any(row[:3] == (kind, a, b) for row in applicable)


def pair_supported(text, rec, item):
    """Both participants, the event and any date must share a local assertion."""
    kind, left, right, value, start, end = item
    if not agrees_with_roles(rec, item):
        return False
    if rec.revision == 7 and tuple(item) in rec.review_bindings:
        # Multi-clause fields and joint events have their own complete grammar.
        # Require the exact ordered tuple and the common context checks on replay.
        from genealogy_extraction.semantic_evidence42 import valid_scope

        return valid_scope(text, rec, tuple(item))
    for lo, hi in _assertions(text, rec):
        s, e = max(start, lo), min(end, hi)
        if s >= e:
            continue
        present = [m for m in rec.mentions if lo <= m.start < m.end <= hi]
        if not {left, right} <= {m.ref for m in present if s <= m.start < m.end <= e}:
            continue
        # The model may have clipped an initial "Возможно" or "Не" from the quote.
        whole = folded(text[lo:hi])
        if kind == "adoptive_parent":
            whole = ADOPTION.sub("", whole)
        if UNCERTAINTY.search(whole) or MISSING.search(whole):
            continue
        if not kind.startswith("no_") and DENIAL.search(whole):
            continue
        if kind in {"parent", "biological_parent", "no_parent"} and OTHER_ROLE.search(whole):
            continue
        if kind == "biological_parent" and not re.search(r"\b(?:биологическ|родн|кровн)", whole):
            continue
        if value and not any(s <= i < j <= e and v == value for i, j, v in rec.dates):
            continue
        masked = list(text[s:e])
        for m in present:
            if s <= m.start < m.end <= e:
                masked[m.start - s : m.end - s] = " " * (m.end - m.start)
        body = folded("".join(masked))
        if kind in {"spouse", "marriage_date", "divorce", "divorce_date"} and (
            UNION.search(whole) and divorce_event(whole)
        ):
            # Never borrow a date across coordinated events, even if the quote
            # is clipped just before the verb governing the second date.
            if not any(
                k == kind and {a, b} == {left, right} and v == value and s <= i < j <= e
                for k, a, b, v, i, j in rec.claims
            ):
                continue
        elif not _attested_role(body, kind):
            continue
        if kind in {"spouse", "marriage_date", "divorce", "divorce_date", "no_marriage"}:
            if (
                len(present) != 2
                or ATTENDEES.search(whole)
                or (kind != "no_marriage" and NOT_FINAL.search(whole))
            ):
                continue
        elif len(present) > 2:
            # Do not silently transfer a known parent role to another named person.
            known = {
                (a, b)
                for k, a, b, _, i, j in (*rec.claims, *rec.proposals)
                if k in {"parent", "biological_parent", "adoptive_parent"} and i < hi and lo < j
            }
            if known and (left, right) not in known:
                continue
        return True
    return False


def reversed_parent(text, rec, item):
    """Veto an inverted edge only for a clear, directed construction."""
    kind, parent, child = item[:3]
    if kind not in {"parent", "biological_parent", "adoptive_parent", "no_parent"}:
        return False
    first, second = [m for m in rec.mentions if m.ref in (parent, child)]
    link = folded(text[first.end : second.start]).strip(" ,—–-:")
    if re.fullmatch(
        r"(?:(?:вовсе )?не )?(?:приходится|является|был|была) "
        r"(?:родн\w* |биологическ\w* )?(?:отцом|матерью|папой|мамой|родителем)"
        r"|(?:официально )?(?:усыновил|удочерил)а?",
        link,
    ):
        return parent != first.ref
    if re.fullmatch(r"(?:не )?(?:приходится|является|был|была) (?:сыном|дочерью|ребенком)", link):
        return parent != second.ref
    return False


def surname_supported(text, rec, item):
    """An existing name in a wedding quote is not evidence of a change."""
    _, ref, _, value, start, end = item
    for lo, hi in segments(text, rec.start, rec.end):
        s, e = max(lo, start), min(hi, end)
        if s >= e:
            continue
        people = [m.ref for m in rec.mentions if lo <= m.start < m.end <= hi]
        if people != [ref] or DENIAL.search(text[lo:hi]) or UNCERTAINTY.search(text[lo:hi]):
            continue
        for match in CHANGE.finditer(text, s, e):
            if match[1] == value:
                return True
    return False
