"""Veto a contradicted assertion, without extending its evidence span."""

import re

from genealogy_extraction.semantic_family import clauses, local_name_match, matches
from genealogy_extraction.semantic_grounding import PARAGRAPHS
from genealogy_extraction.semantic_pairs import MISSING, NOT_FINAL
from genealogy_extraction.semantic_v4 import folded

ROLE_VALUE = re.compile(
    r"мужа|супруга|жены|супруги|матери|отца|родителей|мамы|папы|брата|сестры|"
    r"деда|дедушки|бабушки|отчима|мачехи|жениха|невесты|усыновителя|опекуна"
)
FATHER = re.compile(r"\b(?:отец|отц\w*|отцовств\w*|пап\w*|крестный|крестным|отчим\w*)\b")
MOTHER = re.compile(r"\b(?:мать|матер\w*|мам\w*|крестная|крестной|мачех\w*)\b")
PARENT = re.compile(r"\b(?:родител\w*|сын(?:ом)?|дочь|дочерью|ребенком)\b")
SUBSTITUTE = re.compile(r"\b(?:крестн\w*|восприемни\w*|отчим\w*|мачех\w*|опекун\w*)\b")
REDIRECT = re.compile(
    r"\b(?:друг|ин)(?:ого|ому|ой|ых|им) (?:ребенк\w*|сын\w*|дочер\w*|дет\w*|лиц\w*|семь\w*|запис\w*)\b"
)
DIVORCE = re.compile(r"\b(?:развод\w*|развел\w*|разведен\w*|расторж\w*|расторг\w*)\b")
OTHER_SUBJECT = re.compile(
    r"\b(?:друг\w* (?:семь\w*|семе\w*|пар\w*|супруг\w*|брак\w*|люд\w*)|"
    r"(?:их|его|ее) (?:дети|родители|друзья|соседи)|(?:у|для) другого ребенка)\b"
)
# Bind a negative operator to the event head. A participant label elsewhere in
# the clause is not the grammatical object of a denial.
KIN = r"(?:отец|отц(?:ом|а)|мать|матерью|родител\w*|сын(?:ом)?|дочь|дочерью|ребенком)"
QUALITY = r"(?:ошибоч\w*|неверн\w*|опровер\w*|ложн\w*|отмен\w*|недействител\w*|фиктив\w*|вымышл\w*)"
ABSENT = r"(?:отсутств\w*|не было|нет|не имел[ои]? места|не состоял(?:ся|ась|ось|ись)|не произошло)"
COPULA = r"не (?:(?:был[аои]?|явля\w*|приход\w*|стал[аи]?) )?"
MODIFIERS = r"(?:(?:ее|его|их|ему|ей|этого|указанного|родн\w*|биологическ\w*) ){0,3}"
CORRECTION = r"(?:(?:сведения|запись|информация|данные) (?:о|об) |факт )?"
# An invalid certificate is not an invalid event. Exclude the nominal group
# headed by the artifact, retaining any subsequent assertion about the event.
ARTIFACT = re.compile(
    r"\b(?:дат[ауы]|место|свидетельств[оаеу]|документ\w*|справк\w*|номер|копи[яюи]|подтверждени\w*) "
    r"(?:(?:о|об|на) )?(?:факте )?(?:развод\w*|расторжении брака|брак\w*|усынов\w*|удочер\w*|отцовств\w*|материнств\w*)\b"
)


def negated(predicate):
    # Only predicates may precede the negative auxiliary. In particular, a
    # nominative subject in "отец не был ..." does not negate fatherhood.
    return rf"(?:{COPULA}(?:{predicate})|(?:{predicate}) не был[аои]?(?=$|[,;:!?—–]| никогда\b))"


def denied_event(subject, action, predicate, *, event_predicate=None):
    """Negative assertion, predicate negation, or explicit correction of the event."""
    status = r"(?:подтвержден|совершен|оформлен|зарегистрирован|произведен)[аоы]?"
    if event_predicate:
        status = rf"(?:{status}|{event_predicate})"
    return re.compile(
        rf"\b(?:{ABSENT} (?:факта )?{MODIFIERS}{subject}|"
        rf"(?:{QUALITY}|опровержение) (?:факт\w* )?{subject}|"
        rf"{CORRECTION}{subject} (?:(?:между ними|так и|никогда|был[аои]?|признан[аыо]?) ){{0,2}}"
        rf"(?:{QUALITY}|{ABSENT}|{negated(status)}|{COPULA}(?:подтвержд\w*|подтверд\w*|произош\w*|соверш\w*|состоял(?:ся|ась|ось|ись)|оформ\w*|зарегистр\w*|{action}))|"
        rf"{negated(predicate)}|{COPULA}(?:{action}))\b"
    )


PARENT_DENIED = denied_event(
    r"(?:отцовств\w*|материнств\w*|родительств\w*)",
    rf"{MODIFIERS}{KIN}",
    rf"{MODIFIERS}(?:отцом|матерью|родителем|родителями|сыном|дочерью|ребенком)",
)
ROLE_CORRECTION = re.compile(
    rf"\b(?:{KIN} (?:указан[аы]?|записан[аы]?|назван[аы]?) {QUALITY}|"
    rf"{QUALITY} (?:указан[аы]?|записан[аы]?|назван[аы]?) {KIN})\b"
)
UNION_DENIED = denied_event(
    r"(?:брак(?:а|е|ом)?|супружеств\w*)",
    r"(?:заключ\w* брак|состоя\w* в браке|в браке|супруг\w*|мужем|женой|пожен\w*|женил\w*|вступ\w* в брак)",
    r"(?:супругами|супругом|супругой|мужем|женой|в браке)",
    event_predicate=r"заключен[аоы]?",
)
DIVORCE_DENIED = denied_event(
    r"(?:развод(?:а|е|ом)?|расторжени\w* брака)",
    r"(?:развел\w*|разводил\w*|расторг\w*)",
    r"расторгнут[аоы]?",
)
ADOPTION_DENIED = denied_event(
    r"(?:усыновлени\w*|удочерени\w*)", r"(?:усынов\w*|удочер\w*)", r"(?:усыновлен|удочерен)[аоы]?"
)
# A registered union is an event, registration of a person is not.
UNION_ACTION = re.compile(r"\bбрак (?:между ними )?(?:так и )?не (?:был )?заключ\w*\b")
MAX_FOLLOWING = 4


def parent_role(text, rec, adult, start, end):
    # Read the label attached to this occurrence, not a sibling field.
    for c in clauses(text, rec):
        if start <= c.start < end:
            for i, m in enumerate(c.people):
                if m.ref == adult.ref:
                    prefix = c.body.split(f"@{i}@")[0]
                    label = re.search(r"(отец|мать)\s*[:—–-]\s*$", prefix)
                    if label:
                        return label[1]
    name = folded(adult.name)
    if re.search(r"\b\w+(?:вич|вича|вичем)\b", name):
        return "отец"
    if re.search(r"\b\w+(?:вна|вны|вной)\b", name):
        return "мать"
    return None


SURNAME_ACTION = r"не (?:менял|сменил|изменил|брал|взял|принял)а?"
SURNAME_DENIAL = re.compile(
    rf"(?:(?:на самом деле|фактически|в действительности|однако|но|выяснилось, что),? )?"
    rf"(?:(?:(?:он|она|@0@) )?{SURNAME_ACTION} (?:свою )?фамилию|"
    rf"(?:(?:он|она|@0@) )?фамилию (?:(?:он|она|@0@) )?{SURNAME_ACTION}|"
    r"фамилия (?:не (?:была )?(?:изменена|сменена|менялась)|(?:изменена|сменена) не была)|"
    r"смены фамилии не было)(?: (?:на )?(?P<name>[а-я-]+))?"
)


def surname_denied(body, person, value):
    # The owner must be the same mention or a compatible local pronoun.
    name = folded(person.name)
    if re.search(r"\b\w+(?:вна|вны|вной|ична)\b", name) and re.search(r"\bон\b", body):
        return False
    if re.search(r"\b\w+(?:вич|вича|вичем)\b", name) and re.search(r"\bона\b", body):
        return False
    hit = SURNAME_DENIAL.fullmatch(body)
    return bool(hit and (not hit["name"] or hit["name"] == folded(value)))


MAIDEN = r"(?:девичья фамилия|фамилия в девичестве)"
MAIDEN_PREFIX = r"(?:(?:на самом деле|фактически|в действительности|однако|но),? )?"
MAIDEN_OWNER = r"(?:(?:его|ее) )?"
MAIDEN_LABEL = rf"{MAIDEN_OWNER}{MAIDEN}(?: @\d+@)?"
MAIDEN_SEP = r"(?:\s*[-—–:]\s*| )"
MAIDEN_DENIAL = re.compile(
    rf"^{MAIDEN_PREFIX}(?:(?:это )?не {MAIDEN_LABEL}|"
    rf"{MAIDEN_LABEL}{MAIDEN_SEP}не (?P<different>[а-я-]+)|"
    rf"{MAIDEN_LABEL}(?: (?P<erroneous>[а-я-]+))? (?:была )?(?:указана|записана|названа) {QUALITY}|"
    rf"{MAIDEN_LABEL} (?:(?:оказалась|была|признана) )?{QUALITY}|"
    rf"(?P<inverse>[а-я-]+){MAIDEN_SEP}не (?:была )?(?:{MAIDEN_OWNER}{MAIDEN}|девичьей фамилией)|"
    rf"(?:указание|запись|сведения) (?:о )?(?:девичьей фамилии|фамилии в девичестве) {QUALITY})$"
)


def maiden_denied(body, person, value):
    # Absence of a copy, certificate or entry is not a denied surname. A
    # named correction must address the same surname, not a different alias.
    if not (hit := MAIDEN_DENIAL.fullmatch(body)):
        return False
    if possessive := re.search(r"\b(его|ее) (?:девичья фамилия|фамилия в девичестве)", body):
        from genealogy_extraction.semantic_discovery42 import possessive_owner

        other = "ее" if possessive[1] == "его" else "его"
        if possessive_owner(person.name, other):
            return False
    named = hit["different"] or hit["erroneous"] or hit["inverse"]
    return not named or named == folded(value)


def linked_correction(clause, scope, people):
    """Return same, sibling, ambiguous or outside for occurrence-local review.

    Never merge people. A short repeat must identify a unique occurrence
    within the original assertion. A different child in a known role group
    is not a contradiction of this child, nor a new family boundary.
    """
    if not clause.people:
        return "same"
    if re.search(r"\b(?:друг(?:ой|ая|ого|ую|ому|ой)|иной|иная|тезка) @\d+@", clause.body):
        return "outside"
    ids = {p.ref for p in people}
    resolved = set()
    ambiguous = False
    for mention in clause.people:
        found = [p for p in scope if local_name_match(mention, p)]
        if not found:
            return "outside"
        if len(found) > 1:
            if any(p.ref in ids for p in found):
                ambiguous = True
            else:
                return "sibling"
        resolved.update(p.ref for p in found)
    if ambiguous:
        return "ambiguous"
    return "same" if resolved <= ids else "sibling"


def contradicted(source, rec, row):
    """Resolve a local correction only inside this record and paragraph."""
    kind, a, b, _, s, e = row
    people = [m for m in rec.mentions if m.ref in (a, b)]
    if len(people) != (1 if kind in {"married_surname", "maiden_surname"} else 2):
        return True
    adult = next(m for m in people if m.ref == a)
    if kind == "maiden_surname" and ("?" in source[s:e] or re.match(r"\s*\?", source[e : rec.end])):
        return True
    scope = [m for m in rec.mentions if s <= m.start < m.end <= e]
    # Only use short names in a bounded local correction; ordinary full-name
    # identity rules and the immutable source spans remain untouched.
    remaining = MAX_FOLLOWING
    for c in clauses(source, rec):
        if c.start < e:
            continue
        if not remaining or PARAGRAPHS.search(source, e, c.start):
            break
        remaining -= 1
        # The temporal parser can mask missing-information phrases as dates.
        body = c.body
        for index, (lo, hi, *_) in enumerate(c.dates):
            body = body.replace(f"%{index}%", folded(source[lo:hi]))
        redirect = REDIRECT.search(body) and re.search(
            r"относ\w*|каса\w*|другого ребенка|другой семьи", body
        )
        if kind in {"parent", "biological_parent", "adoptive_parent"} and (
            any(len(m.name.split()) == 1 for m in c.people)
            or any(len(m.name.split()) == 1 for m in people)
        ):
            linkage = linked_correction(c, scope, people)
            if linkage == "outside":
                break
            if linkage == "same" and kind in {"parent", "biological_parent", "adoptive_parent"}:
                # In a short child-named correction, the possessive belongs
                # to the adult. "Павел не её сын" cannot deny his father's
                # relation in the preceding assertion.
                possessive = re.search(r"\b(его|ее) (?:сын(?:ом)?|дочь|дочерью|ребенком)\b", body)
                child = next((p for p in people if p.ref == b), None)
                if possessive and child and any(local_name_match(m, child) for m in c.people):
                    from genealogy_extraction.semantic_discovery42 import possessive_owner

                    other = "ее" if possessive[1] == "его" else "его"
                    if possessive_owner(adult.name, other):
                        continue
            if linkage == "sibling":
                # Continue only for a correction of a known sibling; its
                # independent facts are never removed from the current row.
                if (
                    PARENT_DENIED.search(body)
                    or ROLE_CORRECTION.search(body)
                    or ADOPTION_DENIED.search(body)
                ):
                    continue
                break
        elif any(not any(matches(m, p) for p in people) for m in c.people):
            break
        if OTHER_SUBJECT.search(body):
            break
        body = ARTIFACT.sub("носитель", body)
        if kind in {"married_surname", "maiden_surname"}:
            if kind == "maiden_surname":
                if maiden_denied(body, adult, row[3]):
                    return True
                continue
            if surname_denied(body, adult, row[3]):
                return True
            continue
        if kind in {"spouse", "marriage_date", "divorce", "divorce_date"}:
            if DIVORCE.search(body):
                if kind.startswith("divorce") and (
                    DIVORCE_DENIED.search(body) or NOT_FINAL.search(body)
                ):
                    return True
                continue
            if UNION_DENIED.search(body) or UNION_ACTION.search(body):
                return True
            continue
        father, mother = FATHER.search(body), MOTHER.search(body)
        if (
            redirect
            and not (father or mother)
            and re.search(r"\b(?:запись|данные|сведения|строка)\b", body)
        ):
            return True
        role = (
            parent_role(source, rec, adult, s, e) if father or mother or "указан" in body else None
        )
        if (father and not mother and role == "мать") or (mother and not father and role == "отец"):
            continue
        if kind == "adoptive_parent":
            if ADOPTION_DENIED.search(body) or (
                re.search(r"\b(?:усынов|удочер)\w*", body) and NOT_FINAL.search(body)
            ):
                return True
            if re.search(
                r"\b(?:биологическ|родн|кровн)\w* (?:отец|отц\w*|мать|матер\w*|родител\w*)\b", body
            ):
                continue
            if re.fullmatch(r"(?:он |она )?указан[а]? ошибочно", body):
                if not (
                    role == "отец" and "указана" in body or role == "мать" and "указан " in body
                ):
                    return True
            # Apply the same directed denial and reassignment checks as for
            # parent fields, without treating a biological denial as adoption.
            body = re.sub(r"\bприемн\w* (?=отец|отц|мать|матер|родител)", "", body)
        if not (father or mother or PARENT.search(body) or SUBSTITUTE.search(body)):
            continue
        if PARENT_DENIED.search(body) or ROLE_CORRECTION.search(body) or redirect:
            return True
        # An additional responsibility (guardian, godparent) alone does not
        # negate parenthood. Require a replacement or an explicit qualification.
        if (
            SUBSTITUTE.search(body)
            and not MISSING.search(body)
            and not re.search(r"\bне (?:был[а]? )?(?:крестн|опекун|отчим|мачех)", body)
            and re.search(
                r"\b(?:только|лишь|вместо|на самом деле|это|фактически|в действительности)\b|(?:был[а]? |[—–-] )(?:крестн|отчим|мачех)",
                body,
            )
        ):
            return True
    return False
