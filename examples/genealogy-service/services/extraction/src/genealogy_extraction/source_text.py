"""Shared source offsets and OCR geometry for all extractors."""

from collections import defaultdict

from genealogy_extraction.core import MentionLocation

HISTORICAL = str.maketrans("ѢѣІіѲѳѴѵ", "ЕеИиФфИи")


def historical_shadow(text):
    """A private lookup view with a reversible map to untouched OCR characters."""
    chars, offsets = [], []
    for index, char in enumerate(text):
        if char in "ъЪ" and (index + 1 == len(text) or not text[index + 1].isalpha()):
            if offsets:
                offsets[-1] = (offsets[-1][0], index + 1)
            continue
        chars.append(char.translate(HISTORICAL))
        offsets.append((index, index + 1))
    return "".join(chars), offsets


def aligned_fragments(request):
    """Align each fragment kind independently, abstaining on ambiguous text occurrences."""
    groups = defaultdict(list)
    for fragment in request.fragments:
        groups[fragment.kind].append(fragment)
    aligned = []
    for fragments in groups.values():
        fragments = sorted((f for f in fragments if f.text), key=lambda f: f.order)
        earliest, latest = {}, {}
        cursor = 0
        for index, fragment in enumerate(fragments):
            start = request.text.find(fragment.text, cursor)
            if start >= 0:
                earliest[index] = start
                cursor = start + len(fragment.text)
        cursor = len(request.text)
        for index in range(len(fragments) - 1, -1, -1):
            fragment = fragments[index]
            start = request.text.rfind(fragment.text, 0, cursor)
            if start >= 0:
                latest[index] = start
                cursor = start
        for index, fragment in enumerate(fragments):
            start = earliest.get(index)
            if start is None or start != latest.get(index):
                continue
            end = start + len(fragment.text)
            aligned.append((fragment, start, end))
    return aligned


def locate(request, spans):
    locations = []
    for fragment, start, end in aligned_fragments(request):
        if fragment.bbox is None:
            continue
        for span in spans:
            if span.start < end and start < span.end:
                locations.append(
                    MentionLocation(
                        entity_id=span.entity_id, fragment=fragment, text_start=start, text_end=end
                    )
                )
    return locations
