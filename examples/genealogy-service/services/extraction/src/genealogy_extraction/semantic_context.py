"""Window-relative evidence addresses, independent of response order."""

import re
from collections import defaultdict
from dataclasses import replace

from genealogy_extraction.evidence_values import name_key
from genealogy_extraction.semantic_grounding import (
    NAME_TOKEN,
    paragraphs,
    record_name_forms,
    same_name_form,
    sentences,
)

REFERENCE = re.compile(r"#([1-9][0-9]{0,4}):(.{1,160})")


def context_index(source):
    index = {}
    number = 0
    for low, high in paragraphs(source, 0, len(source)):
        for start, end in sentences(source, low, high):
            number += 1
            runs = []
            for token in NAME_TOKEN.finditer(source, start, end):
                if token[0].casefold() in {
                    "другой",
                    "другая",
                    "тёзка",
                    "тезка",
                    "однофамилец",
                    "однофамилица",
                    "родители",
                    "сын",
                    "дочь",
                    "супруги",
                    "дети",
                    "ранее",
                    "это",
                    "тот",
                    "та",
                }:
                    continue
                if not token[0][0].isupper():
                    continue
                if runs and source[runs[-1][1] : token.start()].isspace():
                    runs[-1][1] = token.end()
                else:
                    runs.append([token.start(), token.end()])
            index[number] = runs
    return index


def locate(source, index, ref):
    """The ordinal counts capitalized groups, including non-persons.
    Grounding must independently prove the event at the selected occurrence.
    """
    match = REFERENCE.fullmatch(ref)
    if not match:
        return None
    runs = index.get(int(match[1]), [])
    label = match[2]
    if re.fullmatch(r"[1-9][0-9]{0,3}", label):
        pos = int(label) - 1
        if pos < len(runs):
            a, b = runs[pos]
            name = source[a:b]
            if len(name.split()) < 2 or len(name.split()) > 5:
                return None
            return name, [a, b]
        return None
    parts = name_key(label).split()
    if not 2 <= len(parts) <= 5:
        return None
    matches = []
    for a, b in runs:
        words = list(NAME_TOKEN.finditer(source, a, b))
        for i in range(len(words) - len(parts) + 1):
            segment = words[i : i + len(parts)]
            if same_name_form([name_key(word[0]) for word in segment], parts, record_name_forms):
                matches.append([segment[0].start(), segment[-1].end()])
    return (label, matches[0]) if len(matches) == 1 else None


def restrict_occurrences(names, anchors):
    owners = defaultdict(set)
    for code, span in anchors.items():
        owners[tuple(span)].add(code)
    for occurrence in names:
        local = owners.get((occurrence.start, occurrence.end), set())
        candidates = occurrence.candidates
        if local:
            candidates = candidates.intersection(local)
        elif len(candidates) > 1 and candidates.intersection(anchors):
            # Neither the nearest namesake nor the unindexed remainder wins.
            candidates = frozenset()
        yield replace(
            occurrence,
            candidates=frozenset(candidates),
            complete=occurrence.complete.intersection(candidates),
        )


def indexed_source(source):
    """Keep the original verbatim for exact evidence and legacy clients.
    Include the compact address inventory only for competing full forms.
    """
    runs = context_index(source)
    labels = defaultdict(list)
    for sentence, groups in runs.items():
        for position, (start, end) in enumerate(groups, 1):
            value = source[start:end]
            if 2 <= len(value.split()) <= 5:
                labels[name_key(value)].append((sentence, position, start, end))
    if not any(len(entries) > 1 for entries in labels.values()):
        return source
    # Cap the auxiliary index even on adversarial windows.
    hints = []
    for entries in labels.values():
        if len(entries) < 2:
            continue
        _, _, a, b = entries[0]
        refs = " ".join(f"#{n}:{k}" for n, k, _, _ in entries)
        hints.append(f"{source[a:b]} {refs}")
    legend = "\n".join(hints)
    if len(legend) > 512:
        return source
    return source + "\nСсылки на повторные упоминания (нумерация только по тексту):\n" + legend
