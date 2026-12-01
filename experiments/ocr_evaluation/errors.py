"""Deterministic diagnostic tags on the same JiWER alignments used for CER/WER."""

import re
from collections import Counter

import jiwer

CATEGORIES = (
    "character_substitutions",
    "letter_omissions",
    "word_omissions",
    "extra_characters",
    "extra_words",
    "line_breaks_and_hyphenation",
    "prereform_letters",
)
PREREFORM = frozenset("ѣіѳѵъѢІѲѴЪ")
EXAMPLE_LIMIT = 5


def classify_errors(reference, hypothesis, characters, words):
    """Counts overlap across character/word levels and additional diagnostic tags."""
    chars = jiwer.process_characters(
        reference, hypothesis, reference_transform=characters, hypothesis_transform=characters
    )
    tokens = jiwer.process_words(
        reference, hypothesis, reference_transform=words, hypothesis_transform=words
    )
    counts = dict.fromkeys(CATEGORIES, 0)
    examples = {key: [] for key in CATEGORIES}

    def add(category, count, ref, hyp):
        counts[category] += count
        if count and len(examples[category]) < EXAMPLE_LIMIT:
            examples[category].append({"reference": ref[:160], "hypothesis": hyp[:160]})

    for edit in chars.alignments[0]:
        if edit.type == "equal":
            continue
        ref = reference[edit.ref_start_idx : edit.ref_end_idx]
        hyp = hypothesis[edit.hyp_start_idx : edit.hyp_end_idx]
        if edit.type == "substitute":
            add("character_substitutions", len(ref), ref, hyp)
        elif edit.type == "delete":
            add("letter_omissions", sum(c.isalpha() for c in ref), ref, hyp)
        elif edit.type == "insert":
            add("extra_characters", len(hyp), ref, hyp)
        if edit.type == "substitute":
            historical = sum(
                a in PREREFORM or b in PREREFORM for a, b in zip(ref, hyp, strict=True)
            )
        else:
            historical = sum(c in PREREFORM for c in ref + hyp)
        add("prereform_letters", historical, ref, hyp)
        # A diagnostic event per edit chunk touching a line ending, or a hyphen
        # adjacent to one in either original text. No rejoining/modernization.
        ref_context = reference[max(0, edit.ref_start_idx - 2) : edit.ref_end_idx + 2]
        hyp_context = hypothesis[max(0, edit.hyp_start_idx - 2) : edit.hyp_end_idx + 2]
        line_edit = any(c in ref + hyp for c in "\r\n")
        hyphen_edit = any(c in ref + hyp for c in "-­‐") and bool(
            re.search(r"[-­‐]\s*[\r\n]", ref_context + " " + hyp_context)
        )
        split_word = (
            not ref
            and hyp.isspace()
            and reference[max(0, edit.ref_start_idx - 1) : edit.ref_start_idx].isalpha()
            and reference[edit.ref_start_idx : edit.ref_start_idx + 1].isalpha()
        )
        joined_words = (
            not hyp
            and ref.isspace()
            and hypothesis[max(0, edit.hyp_start_idx - 1) : edit.hyp_start_idx].isalpha()
            and hypothesis[edit.hyp_start_idx : edit.hyp_start_idx + 1].isalpha()
        )
        if line_edit or hyphen_edit or split_word or joined_words:
            add("line_breaks_and_hyphenation", 1, ref_context, hyp_context)
    for edit in tokens.alignments[0]:
        if edit.type in {"delete", "insert"}:
            ref = tokens.references[0][edit.ref_start_idx : edit.ref_end_idx]
            hyp = tokens.hypotheses[0][edit.hyp_start_idx : edit.hyp_end_idx]
            add(
                "word_omissions" if edit.type == "delete" else "extra_words",
                len(ref) if edit.type == "delete" else len(hyp),
                " ".join(ref),
                " ".join(hyp),
            )
    return {"counts": counts, "examples": examples}


def aggregate_errors(rows):
    counts = Counter(dict.fromkeys(CATEGORIES, 0))
    examples = {key: [] for key in CATEGORIES}
    evaluated = [r for r in rows if r.get("error_analysis") is not None]
    for row in evaluated:
        analysis = row["error_analysis"]
        counts.update(analysis["counts"])
        for key in CATEGORIES:
            for example in analysis["examples"][key]:
                if len(examples[key]) < EXAMPLE_LIMIT:
                    examples[key].append({"image_id": row["image_id"], **example})
    return {"units_analyzed": len(evaluated), "counts": dict(counts), "examples": examples}
