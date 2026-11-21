"""Small anchored grammar over occurrence placeholders, never page-wide name matching."""

import re
from dataclasses import dataclass
from functools import lru_cache

from ..names import _morphology
from .models import RelationshipSpec

TOKEN = r"@\d+@"
A = rf"(?P<a>{TOKEN})"
B = rf"(?P<b>{TOKEN})"
C = rf"(?P<c>{TOKEN})"
SEP = r"[\s,:—–-]+"
ROLE = (
    r"(?:(?:бывший|бывшая|нынешний|нынешняя)\s+)?"
    r"(?:приемный сын|приемная дочь|усыновленный|удочеренная|"
    r"усыновленный сын|усыновленная дочь|усыновленный ребенок|удочеренная дочь|усыновлен|удочерена|родной брат|родная сестра|"
    r"сын|дочь|отец|мать|родитель|ребенок|муж|жена|супруг|супруга|брат|сестра|вдовец|вдова)"
)
CUE = re.compile(
    rf"(?<![\w])(?:{ROLE}|усыновил|усыновила|удочерил|удочерила|сыном|дочерью|отцом|матерью|братом|сестрой|мужем|женой|супругом|супругой|родители|венчались|вступили в брак|брак|венчание)(?![\w])"
)
HEAD_ROLE = re.compile(rf"^\s*(?:\d+\s*[.):=]\s*)?(?P<role>{ROLE})\s+главы\s+двора\s*:\s*$")
PAIR = re.compile(
    rf"^{A}{SEP}(?:(?:был|была|являлся|являлась|является|приходится|приходился|приходилась|доводился|доводилась|есть)\s+)?"
    rf"(?P<role>{ROLE})\s+(?:(?:крестьянина|крестьянки|мещанина|дворянина)\s+)?{B}$"
)
ROLE_FIRST = re.compile(rf"^(?P<role>{ROLE})\s+{A}{SEP}{B}$")
WITH_ROLE = re.compile(rf"^{A}\s+с\s+(?P<role>{ROLE})\s+{B}$")
HAS_ROLE = re.compile(rf"^у\s+{A}\s+(?P<role>{ROLE})\s+{B}$")
WEDDING = re.compile(
    rf"^{A}\s+(?:и|с)\s+{B}\s+(?P<role>венчались|вступили в брак)"
    r"(?:\s+в\s+(?P<year>\d{4})(?:\s+году)?)?$"
)
WEDDING_FIRST = re.compile(
    rf"^(?P<role>венчались|вступили в брак)\s+{A}\s+и\s+{B}"
    r"(?:\s+в\s+(?P<year>\d{4})(?:\s+году)?)?$"
)
ADOPTION = re.compile(rf"^{A}\s+(?P<role>усыновил|усыновила|удочерил|удочерила)\s+{B}$")
PARENTS = re.compile(rf"^{A}{SEP}родители{SEP}{B}\s+и\s+{C}$")
PARENTS_FIRST = re.compile(rf"^родители\s+{A}{SEP}{B}\s+и\s+{C}$")
BIRTH = re.compile(rf"^у\s+{A}(?:\s+и\s+{C})?\s+(?:родился\s+сын|родилась\s+дочь)\s+{B}$")


def normalize(text: str) -> str:
    text = text.lower().translate(str.maketrans({"ѣ": "е", "і": "и", "ѳ": "ф", "ѵ": "и", "ё": "е"}))
    return re.sub(r"ъ\b", "", text)


@lru_cache(maxsize=8192)
def _role_word(word):
    """Use the existing OpenCorpora analyzer only for a small kinship vocabulary."""
    if len(word) > 64:
        return word
    nouns = {
        "сын",
        "дочь",
        "отец",
        "мать",
        "родитель",
        "ребенок",
        "муж",
        "жена",
        "супруг",
        "супруга",
        "брат",
        "сестра",
        "вдовец",
        "вдова",
    }
    adjectives = {"родной", "приемный", "бывший", "нынешний"}
    for parsed in _morphology().parse(word):
        lemma = normalize(parsed.normal_form)
        if parsed.tag.POS == "NOUN" and lemma in nouns:
            # Plural parents has a separate, existing two-parent construction.
            return "родители" if lemma == "родитель" and "plur" in parsed.tag else lemma
        if parsed.tag.POS == "ADJF" and lemma in adjectives:
            return lemma
        if parsed.tag.POS in {"PRTF", "PRTS"} and lemma in {"усыновить", "удочерить"}:
            return "удочеренная" if lemma == "удочерить" else "усыновленный"
    return word


def canonical_roles(text):
    """Private grammar view. Published names, quotes and coordinates stay untouched."""
    text = re.sub(r"[а-я]+", lambda match: _role_word(match.group()), normalize(text))
    for masculine, feminine in (
        ("родной", "родная"),
        ("приемный", "приемная"),
        ("бывший", "бывшая"),
        ("нынешний", "нынешняя"),
    ):
        text = re.sub(rf"\b{masculine}(?=\s+(?:дочь|сестра|жена|супруга)\b)", feminine, text)
    text = text.replace("усыновленный дочь", "усыновленная дочь")
    return text


def cue_matches(text):
    # Long units are retained for review without running unbounded morphology.
    return CUE.finditer(canonical_roles(text) if len(text) <= 800 else normalize(text))


def guard_reasons(text: str) -> tuple[str, ...]:
    normalized = normalize(text)
    reasons = []
    if re.search(r"\b(?:не|нет|никогда|ни)\b|не\s*явля", normalized):
        reasons.append("negation")
    if re.search(
        r'[«»“”"„]|\b(?:якобы|говорил|говорила|утверждал|утверждала|сообщил)\b|по словам|со слов',
        normalized,
    ):
        reasons.append("reported_claim")
    if re.search(r"\b(?:его|ее|их)\b", normalized):
        reasons.append("unresolved_pronoun")
    if re.search(r"\?|\[|\]|неразборчив|лакуна", normalized):
        reasons.append("illegible_text")
    if re.search(
        r"\b(?:крестн\w*|духовн\w*|восприемни\w*|поручител\w*|свидетел\w*|опекун\w*|опека|воспитанни\w*)\b",
        normalized,
    ):
        reasons.append("non_kin_role")
    if re.search(r"(?<!\w)(?:cын|жепа|сыи)(?!\w)", normalized):
        reasons.append("ocr_cue")
    if re.search(
        r"\b(?:возможно|вероятно|предположительно|будто|считался|считалась)\b|по-видимому",
        normalized,
    ):
        reasons.append("hypothetical_claim")
    return tuple(reasons)


@dataclass(frozen=True)
class Parsed:
    a: int
    b: int
    spec: RelationshipSpec
    role: str
    sex_a: str = "unknown"
    sex_b: str = "unknown"


def _number(token: str) -> int:
    return int(token.strip("@"))


def describe_role(role: str) -> tuple[RelationshipSpec, bool, str]:
    """Return semantic kind, whether the described subject is the child, and its sex."""
    role = {
        "сыном": "сын",
        "дочерью": "дочь",
        "отцом": "отец",
        "матерью": "мать",
        "братом": "брат",
        "сестрой": "сестра",
        "мужем": "муж",
        "женой": "жена",
        "супругом": "супруг",
        "супругой": "супруга",
    }.get(role, role)
    if role in {"усыновил", "усыновила", "удочерил", "удочерила"}:
        return (
            RelationshipSpec(kind="adoptive_parent", adoption_basis="explicit_adoption"),
            False,
            "unknown",
        )
    if role.startswith(("усыновлен", "удочерен", "приемн")):
        foster = role.startswith("приемн")
        return (
            RelationshipSpec(
                kind="adoptive_parent",
                adoption_basis="foster_term" if foster else "explicit_adoption",
            ),
            True,
            "unknown"
            if "ребенок" in role
            else "female"
            if ("дочь" in role or role.startswith("удочерен"))
            else "male",
        )
    if role in {"сын", "дочь", "отец", "мать", "родитель", "ребенок"}:
        return (
            RelationshipSpec(kind="parent"),
            role in {"сын", "дочь", "ребенок"},
            (
                "unknown"
                if role in {"родитель", "ребенок"}
                else "male"
                if role in {"сын", "отец"}
                else "female"
            ),
        )
    if role in {"брат", "сестра", "родной брат", "родная сестра"}:
        return RelationshipSpec(kind="sibling"), False, ("male" if "брат" in role else "female")
    former = role.startswith(("бывш", "вдов"))
    current = role.startswith("нынешн")
    return (
        RelationshipSpec(
            kind="spouse",
            marital_status="former" if former else "current" if current else "historical",
        ),
        False,
        "unknown",
    )


def parse(text: str) -> tuple[Parsed, ...]:
    if len(text) > 800:
        return ()
    text = canonical_roles(text).strip(" \t\r\n.!;")
    pair = PAIR.fullmatch(text)
    if pair:
        spec, inverse, sex = describe_role(pair["role"])
        a, b = _number(pair["a"]), _number(pair["b"])
        return (
            Parsed(b, a, spec, pair["role"], sex_b=sex)
            if inverse
            else Parsed(a, b, spec, pair["role"], sex_a=sex),
        )
    reversed_pair = (
        ROLE_FIRST.fullmatch(text) or WITH_ROLE.fullmatch(text) or HAS_ROLE.fullmatch(text)
    )
    if reversed_pair:
        spec, child, sex = describe_role(reversed_pair["role"])
        a, b = _number(reversed_pair["a"]), _number(reversed_pair["b"])
        return (
            Parsed(a, b, spec, reversed_pair["role"], sex_b=sex)
            if child
            else Parsed(b, a, spec, reversed_pair["role"], sex_a=sex),
        )
    adoption = ADOPTION.fullmatch(text)
    if adoption:
        return (
            Parsed(
                _number(adoption["a"]),
                _number(adoption["b"]),
                RelationshipSpec(kind="adoptive_parent", adoption_basis="explicit_adoption"),
                adoption["role"],
                sex_b="female" if adoption["role"].startswith("удочер") else "male",
            ),
        )
    wedding = WEDDING.fullmatch(text) or WEDDING_FIRST.fullmatch(text)
    if wedding:
        if wedding["year"] == "0000":
            return ()
        from ..models import HistoricalDate

        date = (
            HistoricalDate(value=wedding["year"], precision="exact", original=wedding["year"])
            if wedding["year"]
            else HistoricalDate()
        )
        return (
            Parsed(
                _number(wedding["a"]),
                _number(wedding["b"]),
                RelationshipSpec(kind="spouse", marital_status="historical", date=date),
                wedding["role"],
            ),
        )
    parents = PARENTS.fullmatch(text) or PARENTS_FIRST.fullmatch(text)
    if parents:
        return tuple(
            Parsed(
                _number(parents[name]),
                _number(parents["a"]),
                RelationshipSpec(kind="parent"),
                "родители",
            )
            for name in ("b", "c")
        )
    birth = BIRTH.fullmatch(text)
    if birth:
        sex = "female" if "родилась" in text else "male"
        return tuple(
            Parsed(
                _number(birth[name]),
                _number(birth["b"]),
                RelationshipSpec(kind="parent"),
                "родилась дочь" if sex == "female" else "родился сын",
                sex_b=sex,
            )
            for name in ("a", "c")
            if birth[name]
        )
    return ()
