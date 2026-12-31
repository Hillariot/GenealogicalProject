"""Bind dates and places to their own life events, preserving original offsets."""

import re
from dataclasses import dataclass
from functools import lru_cache

from genealogy_extraction.evidence_values import _russian_morphology, temporal_value
from genealogy_extraction.semantic_grounding import DENIAL, UNCERTAINTY
from genealogy_extraction.semantic_v4 import ARCHIVE, CUE, folded, segments

# Stop the current event at the next predicate. In particular, "родился …,
# переехал в …" does not name a birthplace.
EVENT = re.compile(
    r"\b(?:(?P<birth>родил(?:ся|ась)|родивш\w+|рожден[а]?|появил(?:ся|ась) на свет|"
    r"(?:место|дата) рождения)|"
    r"(?P<death>умер(?:ла)?|скончал(?:ся|ась)|уш(?:ел|ла) из жизни|погиб(?:ла)?|"
    r"почил[а]?|(?:место|дата) смерти)|"
    r"(?P<other>(?:про)?жил[аи]?|прожива\w*|работа\w*|служил[аи]?|уеха\w*|перееха\w*|"
    r"участвова\w*|обуча\w*|учил\w*|поступи\w*|окончи\w*|пересели\w*|прибыл[аи]?|выбыл[аи]?|крещ\w*|окрещ\w*|похорон\w*|погреб\w*|"
    r"выда\w*|завер\w*|выписк\w*|справк\w*|копия|записан\w*|"
    r"брак\w*|женил\w*|замуж\w*|пожен\w*|венча\w*|свадьб\w*|разв\w*|расторг\w*))\b"
)
QUALIFIER = re.compile(
    r"\b(?:около|примерно|приблизительно|ориентировочно|ранее|позднее|после|до|"
    r"между|перед|не позже|не раньше|ок\.)\s*$"
)
LOCATION = re.compile(
    r"(?i:\b(?:въ?|во)\s+(?:соседн(?:ем|ей)\s+)?(?:(?:городе|селе|деревне|пос[её]лке|станице|[гдс]\.)\s+)?)"
    r"(?P<place>[А-ЯЁ][а-яё]+(?:-[А-ЯЁа-яё][а-яё]+)*(?:[ \t]+[А-ЯЁ][а-яё-]+){0,3})(?![\w-])"
)
LOCATION_PREFIX = re.compile(
    r"(?i:\b(?:въ?|во)\s+(?:(?:городе|селе|деревне|пос[её]лке|станице|[гдс]\.)\s+)?)$"
)
PLACE_LABEL = re.compile(r"(?i:место (?:рождения|смерти))\s*[:—-]\s*([А-ЯЁ][а-яё-]+)")


@lru_cache(maxsize=1024)
def _geographic_lemma(word):
    try:
        analyzer = _russian_morphology()
    except ImportError:
        # The lightweight extractor can run without the morphology extra.
        return word
    parts = word.split()
    if not 1 <= len(parts) <= 2:
        return word
    readings = set()
    for parsed in analyzer.parse(parts[-1]):
        if not (
            parsed.is_known and "Geox" in parsed.tag and parsed.tag.case in {"loct", "loc2", "nomn"}
        ):
            continue
        if len(parts[-1].split("-")) != len(parsed.normal_form.split("-")):
            continue
        name = "-".join(
            form.capitalize() if original.istitle() else form
            for form, original in zip(
                parsed.normal_form.split("-"), parts[-1].split("-"), strict=True
            )
        )
        if len(parts) == 1:
            readings.add(name)
        elif parsed.tag.case == "loct" and parsed.tag.gender and parsed.tag.number == "sing":
            for spec in analyzer.parse(parts[0]):
                if (
                    spec.is_known
                    and spec.tag.POS == "ADJF"
                    and spec.tag.case == "loct"
                    and spec.tag.gender == parsed.tag.gender
                    and spec.tag.number == "sing"
                ):
                    nom = spec.inflect({"nomn", "sing", parsed.tag.gender})
                    if nom:
                        readings.add(nom.word.capitalize() + " " + name)
    return readings.pop() if len(readings) == 1 else word


def place_value(quote, value):
    """Only inflect an unambiguous dictionary-backed toponym after a locative preposition."""
    if not re.fullmatch(r"[А-ЯЁ][а-яёА-ЯЁ-]{1,63}(?: [А-ЯЁ][а-яё-]{1,63})?", value):
        return value
    for hit in re.finditer(r"(?<![\w-])" + re.escape(value) + r"(?![\w-])", quote):
        if LOCATION_PREFIX.search(quote[: hit.start()]):
            return _geographic_lemma(value)
    return value


@dataclass(frozen=True)
class Event:
    kind: str
    person: str | None
    start: int
    end: int
    cue: int
    dates: tuple[tuple[int, int, str], ...]
    places: tuple[tuple[str, int, int], ...]


def _places(text, start, end, people):
    for match in LOCATION.finditer(text, start, end):
        value = match["place"]
        if any(m.start < match.end() and m.end > match.start() for m in people):
            continue
        yield value, match.start(), match.end("place")
    for match in PLACE_LABEL.finditer(text, start, end):
        yield match[1], match.start(), match.end()


OTHER_SUBJECT = re.compile(
    r"\b(?:(?:его|ее|их|у него|у нее|у них)\s+)?"
    r"(?:отец|мать|сын|дочь|сестра|брат|супруг[а]?|жена|муж|ребенок|внук|внучка)\b"
)


def _other_subject(text, owner, start, cue, end, predicate):
    if owner.start >= end:
        return True
    after = folded(text[cue : min(owner.start, end) if owner.start > cue else end])
    before = folded(text[max(start, owner.end) : cue])
    if owner.start < cue:
        if OTHER_SUBJECT.search(before):
            return True
        if re.search(r"\bу\s*$", folded(text[start : owner.start])) or re.search(
            r"\bродил(?:ся|ась)\s+(?:сын|дочь|ребенок)\b", after
        ):
            return True
    elif re.search(r"\bу\b", after):
        return True
    elif OTHER_SUBJECT.search(after) and not re.fullmatch(
        r"родил(?:ся|ась)\s+(?:сын|дочь|ребенок)\s*[—:-]?\s*", after
    ):
        return True
    # In a short continuation the verb and pronoun must agree with the patronymic.
    if owner.end <= start:
        female = re.search(r"\b[а-я]+(?:вна|ична)\b", folded(owner.name))
        male = re.search(r"\b[а-я]+(?:вич|ьич)\b", folded(owner.name))
        if (
            female
            and (
                predicate in {"умер", "скончался", "погиб", "почил", "ушел из жизни"}
                or "он " in before
            )
            or male
            and (
                predicate in {"умерла", "скончалась", "погибла", "почила", "ушла из жизни"}
                or "она " in before
            )
        ):
            return True
    return False


def _statements(text, rec):
    """Split only at a new named subject followed by its own life predicate."""
    for a, b in segments(text, rec.start, rec.end):
        people = [m for m in rec.mentions if a <= m.start < m.end <= b]
        if len(people) < 2 or DENIAL.search(text[a:b]) or UNCERTAINTY.search(text[a:b]):
            yield a, b, people
            continue
        lo = a
        first = 0
        for n, person in enumerate(people[1:], 1):
            gap = folded(text[people[n - 1].end : person.start])
            predicate = EVENT.match(folded(text[person.end : min(b, person.end + 80)]).lstrip())
            if not predicate or predicate.lastgroup == "other":
                continue
            separator = re.search(r"(?:[,;]\s*(?:(?:а|и|но)\s+)?|\s+и\s+)$", gap)
            if not separator or ("и" in separator[0] and not EVENT.search(gap)):
                continue
            yield lo, people[n - 1].end + separator.start(), people[first:n]
            lo, first = person.start, n
        yield lo, b, people[first:]


# A contrast may separately negate an unrelated, explicitly named activity.
# Restrict this recovery to a complete, simple negative clause with a known
# non-life predicate; never treat arbitrary text after "но" as irrelevant.
_ACTIVITY = r"(?:работал[аи]?|служил[аи]?|учился|училась|учились|обучался|обучалась|обучались|участвовал[аи]?|посещал[аи]?)"
_ADJUNCT = r"(?:в|во|на|с|по|при) [а-я-]+(?: [а-я-]+){0,4}"
_UNRELATED_NEGATIVE = re.compile(
    rf"(?:он |она )?(?:{_ADJUNCT} )?не {_ACTIVITY}(?: {_ADJUNCT})?[.!]?"
)
_CONTRAST = re.compile(r"[,;]\s*(?:а|но)\s+", re.I)
_LIFE_REFERENCE = re.compile(
    r"\b(?:родил\w*|родив\w*|рожден\w*|рождени\w*|появил\w* на свет|"
    r"умер\w*|скончал\w*|погиб\w*|смерт\w*|почил\w*|уш(?:ел|ла) из жизни)\b"
)


def _positive_before_unrelated_denial(text, start, end, people):
    """Return a narrower original span only for a locally scoped non-life denial."""
    for boundary in _CONTRAST.finditer(text, start, end):
        cut = boundary.start()
        first = [m for m in people if m.end <= cut]
        rest = [m for m in people if m.start >= boundary.end()]
        # No clipped mention, ambiguous owner, or unnamed relative inference.
        if len(first) != 1 or len(rest) > 1 or len(first) + len(rest) != len(people):
            continue
        tail_start = boundary.end()
        if rest:
            if text[tail_start : rest[0].start].strip():
                continue
            tail_start = rest[0].end
        prefix = folded(text[start:cut])
        tail = folded(text[tail_start:end]).strip()
        # The complete remaining clause must be solely a negative activity.
        # Further denial, uncertainty, archive/family/life references, and
        # any additional predicate keep the original fail-closed behavior.
        markers = list(EVENT.finditer(prefix))
        tail_markers = list(EVENT.finditer(tail))
        if (
            len(markers) != 1
            or markers[0].lastgroup not in {"birth", "death"}
            or DENIAL.search(prefix)
            or UNCERTAINTY.search(prefix)
            or not _UNRELATED_NEGATIVE.fullmatch(tail)
            or len(list(DENIAL.finditer(tail))) != 1
            or UNCERTAINTY.search(tail)
            or CUE.search(tail)
            or ARCHIVE.search(tail)
            or any(m.lastgroup != "other" for m in tail_markers)
            or len(tail_markers) > 1
        ):
            continue
        return start + len(text[start:cut].rstrip()), first
    return None


def _events(text, rec):
    previous = None
    life_denials = None
    for a, b, people in _statements(text, rec):
        clause = folded(text[a:b])
        clipped = False
        if rec.revision >= 8 and DENIAL.search(clause) and _CONTRAST.search(clause):
            # Other explicit negative life statements in this record may
            # be unbound corrections. Abstain rather than guess ownership.
            # Build the index only once if a candidate needs this recovery.
            if life_denials is None:
                life_denials = {
                    (lo, hi)
                    for lo, hi in segments(text, rec.start, rec.end)
                    if DENIAL.search(folded(text[lo:hi]))
                    and _LIFE_REFERENCE.search(folded(text[lo:hi]))
                }
            if len(life_denials) <= int((a, b) in life_denials):
                scope = _positive_before_unrelated_denial(text, a, b, people)
                if scope:
                    b, people = scope
                    clause = folded(text[a:b])
                    clipped = True
        owner = people[0] if len(people) == 1 else None
        prior, previous = previous, None
        markers = list(EVENT.finditer(clause))
        if not markers or DENIAL.search(clause) or UNCERTAINTY.search(clause):
            continue
        if (
            not people
            and prior
            and markers[0].lastgroup == "death"
            and re.fullmatch(r"\s*(?:(?:он|она)\s+)?", clause[: markers[0].start()])
        ):
            owner = prior
        if owner is None:
            continue
        for pos, mark in enumerate(markers):
            if mark.lastgroup == "other":
                continue
            cue = a + mark.start()
            end = a + markers[pos + 1].start() if pos + 1 < len(markers) else b
            # Dates before the verb belong to it only in a single-event sentence.
            low = a if len(markers) == 1 else cue
            if ARCHIVE.search(folded(text[low:end])):
                continue
            other = _other_subject(text, owner, a, cue, end, mark[0])
            dates = tuple((i, j, date) for i, j, date in rec.dates if low <= i < j <= end and date)
            places = tuple(_places(text, low, end, people))
            yield Event(
                mark.lastgroup,
                None if other else owner.ref,
                min(owner.start, a),
                end,
                cue,
                dates,
                places,
            )
            if (
                not clipped
                and not other
                and mark.lastgroup == "birth"
                and len(markers) == 1
                and people
            ):
                previous = owner


def enrich_life(text, rec):
    """Collect proposals for the batch, leaving each publication decision to the reviewer."""
    rec.life = tuple(_events(text, rec))
    rec.inconsistent_lifetimes = tuple(_inconsistent_lifetimes(rec, text))

    # Preserve the old catalog for older journals. Only filter claims in a new layout.
    def eligible(item):
        kind, who, _, value, start, end = item
        if kind not in {"birth_date", "death_date", "birth_place", "death_place"}:
            return True
        scopes = [ev for ev in rec.life if start <= ev.cue < end and kind.startswith(ev.kind + "_")]
        if not scopes:
            return True
        return any(
            ev.person == who
            and (not kind.endswith("_place") or any(raw == value for raw, _, _ in ev.places))
            for ev in scopes
        )

    for collection in (rec.claims, rec.proposals, rec.alternatives):
        collection[:] = [item for item in collection if eligible(item)]
    for event in rec.life:
        if event.person is None:
            continue
        for field, items in (("date", event.dates), ("place", event.places)):
            if len(items) != 1:
                continue
            value = items[0][2] if field == "date" else items[0][0]
            if field == "date" and not re.fullmatch(r"\d{4}(?:-\d{2}(?:-\d{2})?)?", value):
                continue
            rec.proposals.append(
                (event.kind + "_" + field, event.person, None, value, event.start, event.end)
            )


def exact_date(text, i, j):
    parsed = temporal_value(text[i:j])
    return bool(
        parsed
        and parsed.precision == "exact"
        and not QUALIFIER.search(folded(text[max(0, i - 26) : i]))
    )


def local_date(text, rec, s, e, kind, person, value, *, additional=False):
    """A competing explicit event takes precedence over a broad model quote."""
    for i, j, date in rec.dates:
        if not (date == value and s <= i < j <= e and exact_date(text, i, j)):
            continue
        scopes = [ev for ev in rec.life if (i, j, date) in ev.dates]
        if scopes:
            if any(
                ev.person == person and kind == ev.kind + "_date" and s <= ev.cue < e
                for ev in scopes
            ):
                return True
            continue
        # Older family/list grammars also bind dates before or after a child.
        for a, b in segments(text, s, e):
            if not (a <= i < j <= b) or ARCHIVE.search(folded(text[a:b])):
                continue
            if additional and kind in {"birth_date", "death_date"}:
                # A broad quote may contain a parent's name followed by an
                # unnamed relative's death or an independent second biography.
                present = [m.ref for m in rec.mentions if a <= m.start < m.end <= b]
                if (
                    person not in present
                    or len(present) > 1
                    and any(
                        f[0] == kind
                        and f[1] != person
                        and f[3] == value
                        and f[4] <= i
                        and j <= f[5]
                        for f in (*rec.claims, *rec.proposals, *rec.alternatives)
                    )
                ):
                    continue
            markers = list(EVENT.finditer(folded(text[a:i])))
            if markers:
                last = markers[-1]
                if last.lastgroup in {"birth", "death"} and kind != last.lastgroup + "_date":
                    continue
                if last.lastgroup == "other" and re.match(
                    r"(?:[о]?крещ|погреб|похорон|выда|завер|выписк|справк|копия|переех|уех|прожива|работа|участвова|обуча|учил|поступи|окончи)",
                    last[0],
                ):
                    continue
            return True
    return False


def place_anchor(text, rec, kind, person, value, s, e):
    """Return the attested spelling only, including for a model-supplied nominative."""
    for ev in rec.life:
        if ev.person != person or kind != ev.kind + "_place" or not s <= ev.cue < e:
            continue
        for raw, i, j in ev.places:
            if s <= i < j <= e and value in {raw, place_value(text[i:j], raw)}:
                return raw
    return None


def _inconsistent_lifetimes(rec, text):
    """Use one unambiguous pair of source dates as a veto, never as positive votes."""
    dates = {}
    for event in rec.life:
        if event.person is None or len(event.dates) != 1:
            continue
        i, j, value = event.dates[0]
        if exact_date(text, i, j) and re.fullmatch(r"\d{4}(?:-\d{2}(?:-\d{2})?)?", value):
            dates.setdefault(event.person, {}).setdefault(event.kind, set()).add(value)
    for person, events in dates.items():
        births, deaths = events.get("birth", set()), events.get("death", set())
        if len(births) == len(deaths) == 1:
            birth, death = next(iter(births)), next(iter(deaths))
            n = min(len(birth), len(death))
            if birth[:n] > death[:n]:
                yield person
