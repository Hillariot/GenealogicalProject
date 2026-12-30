"""Veto a contradicted assertion, without extending its evidence span."""

import re

from genealogy_extraction.semantic_family import clauses, matches
from genealogy_extraction.semantic_grounding import PARAGRAPHS
from genealogy_extraction.semantic_pairs import ADOPTION, MISSING, NOT_FINAL, WEDDING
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
    r"\b(?:друг\w* (?:пар\w*|супруг\w*|брак\w*|семь\w*|люд\w*)|"
    r"(?:их|его|ее) (?:дети|родители|друзья|соседи)|(?:у|для) другого ребенка)\b"
)
METADATA = re.compile(r"\b(?:дат[ауы]|место|свидетельств[оа]|документ\w*|номер|копи[яю])\b")
NEGATED = re.compile(
    r"\b(?:не (?:был[аои]?|явля\w*|приход\w*|стал[аи]?) (?:ее |его |их |родн\w* |биологическ\w* )*"
    r"(?:отц\w*|матер\w*|родител\w*|сыном|дочерью|супруг\w*|мужем|женой|усынов\w*|удочер\w*|"
    r"заключ\w*|расторг\w*|зарегистр\w*|оформ\w*|подтвержд\w*|в браке)|"
    r"не (?:был[аои]?(?=$|[,;:—-]| (?:а |но |это |запись |сведени|на самом деле|в действительности))|"
    r"состоя\w*|оформ\w*|соверша\w*|производ\w*|заключ\w*|регистр\w*|зарегистр\w*|"
    r"расторг\w*|развел\w*|развод\w*|усынов\w*|удочер\w*|произош\w*|подтверд\w*|"
    r"подтвержд\w*|имел\w*|супруг\w*|муж\w*|жен\w*|отец|отц\w*|мать|матер\w*|родител\w*|"
    r"родн\w*|биологическ\w*|его|ее|их|заключен\w*|пожен\w*|сын|дочь)|нет(?=$|,)|"
    r"ошиб\w*|невер\w*|опровер\w*|ложн\w*|отмен\w*|недействител\w*|фиктив\w*|вымышл\w*)\b"
)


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


def contradicted(source, rec, row):
    """Resolve a local correction only inside this record and paragraph."""
    kind, a, b, _, s, e = row
    people = [m for m in rec.mentions if m.ref in (a, b)]
    if len(people) != 2:
        return True
    adult = next(m for m in people if m.ref == a)
    for c in clauses(source, rec):
        if c.start < e:
            continue
        if PARAGRAPHS.search(source, e, c.start):
            break
        # The temporal parser can mask missing-information phrases as dates.
        body = c.body
        for index, (lo, hi, *_) in enumerate(c.dates):
            body = body.replace(f"%{index}%", folded(source[lo:hi]))
        redirect = REDIRECT.search(body) and re.search(
            r"относ\w*|каса\w*|другого ребенка|другой семьи", body
        )
        if not redirect and any(not any(matches(m, p) for p in people) for m in c.people):
            break
        if OTHER_SUBJECT.search(body) or METADATA.search(body):
            break
        # A circumstance such as “после развода” is not the negated predicate.
        if re.match(
            r"^(?:после|до|со дня|с момента) (?:развода|удочерения|усыновления|брака)\b", body
        ):
            break
        denial = NEGATED.search(body)
        divorce = DIVORCE.search(body)
        if kind in {"spouse", "marriage_date", "divorce", "divorce_date"}:
            if divorce:
                if kind.startswith("divorce"):
                    return bool(denial or NOT_FINAL.search(body))
                # A positive dissolution may sit between the marriage and its correction.
                if not denial and not c.people and c.start <= e + 2:
                    continue
                break
            if WEDDING.search(body) and denial:
                return True
            return False
        if kind == "adoptive_parent":
            return bool(ADOPTION.search(body) and (denial or NOT_FINAL.search(body)))
        father, mother = FATHER.search(body), MOTHER.search(body)
        if (
            redirect
            and not (father or mother)
            and re.search(r"\b(?:запись|данные|сведения|строка)\b", body)
        ):
            return True
        if father or mother or PARENT.search(body) or SUBSTITUTE.search(body):
            role = parent_role(source, rec, adult, s, e)
            if (father and not mother and role == "мать") or (
                mother and not father and role == "отец"
            ):
                return False
            if ADOPTION.search(body) or WEDDING.search(body) or divorce:
                return False
            substitute = (
                SUBSTITUTE.search(body)
                and not MISSING.search(body)
                and not re.search(r"\bне (?:был[а]? )?(?:крестн|опекун|отчим|мачех)", body)
            )
            return bool(denial or redirect or substitute)
        break
    return False
