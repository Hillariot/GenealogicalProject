"""Offline, read-only recheck of exported v3.3 completed windows without a Reviewer."""

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path
from time import perf_counter

from genealogy_extraction.core import ExtractionRequest, SemanticWindowState
from genealogy_extraction.semantic import Window, project_window, window_grounding
from genealogy_extraction.semantic_grounding import SourceLexicon
from genealogy_extraction.semantic_identity import canonical, reconcile
from genealogy_extraction.semantic_resume import Projection


def load(source, export, source_sha256, export_sha256):
    def verified(path, digest):
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != digest.lower():
            raise ValueError("Unexpected replay input digest")
        return data

    text = verified(source, source_sha256).decode("utf-8")
    rows = json.loads(verified(export, export_sha256))
    if len({r["fingerprint"] for r in rows}) != 1:
        raise ValueError("Expected one journal fingerprint")
    request = ExtractionRequest(
        source_id="offline",
        document_id="offline",
        page_id="page",
        input_version_id="offline",
        text=text,
    )
    states = []
    cursor = 0
    for row in sorted(rows, key=lambda r: int(r["unit"])):
        payload = row["payload"]
        state = SemanticWindowState.model_validate(payload["state"])
        review, people, _, _ = Projection.validate_python(payload["output"])
        if (
            state.version != "2"
            or state.legacy_projection
            or state.checked
            or state.corrected
            or state.phase != "completed"
            or review.status != "completed"
            or review.semantic_window != state
            or str(state.start) != row["unit"]
            or not cursor <= state.start < state.end <= len(text)
            or state.source_start != Window(state.start, state.end).context_start(text)
            or len(review.context) != 1
            or (review.context[0].start, review.context[0].end) != (state.start, state.end)
        ):
            raise ValueError("Incompatible checkpoint")
        if not people or any(
            not state.source_start <= span.start < span.end <= state.end
            or text[span.start : span.end] != person.original_text
            for person, span in people.values()
        ):
            raise ValueError("Source anchors differ")
        cursor = state.end
        states.append(state)
    return request, states


def replay(request, states, version):
    started = perf_counter()
    lexicon = SourceLexicon.read(request.text)
    people, facts, windows = {}, {}, []
    for old in states:
        state = old.model_copy(update={"version": version, "phase": "extracted"})
        ground, proofs, issues, count = window_grounding(request, state, lambda: None, lexicon)
        local, projected = project_window(request, state, ground, proofs, issues)
        for mention, span in local.values():
            people.setdefault(mention.id, (mention, span))
        for fact, span in projected:
            if fact.source_refs[0].quote != request.text[span.start : span.end]:
                raise ValueError("Incorrect evidence span")
            facts.setdefault(fact.id, (fact, span))
        windows.append(
            dict(
                start=state.start,
                inputs=count,
                accepted=len(proofs),
                reasons=Counter(i.reason for i in issues),
                issues=Counter(i.state for i in issues),
            )
        )
    aliases = reconcile(request, [(s.start, s.end) for s in states], people, facts)
    people, facts = canonical(request, people, facts, aliases)
    return (
        dict(
            version=version,
            windows=windows,
            mentions=len(people),
            facts=Counter(f.predicate for f, _ in facts.values()),
            seconds=perf_counter() - started,
        ),
        people,
        facts,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("export", type=Path)
    parser.add_argument("--source-sha256", required=True)
    parser.add_argument("--export-sha256", required=True)
    args = parser.parse_args()
    inputs = load(**vars(args))
    for version in ("2", "3"):
        print(json.dumps(replay(*inputs, version)[0]))
