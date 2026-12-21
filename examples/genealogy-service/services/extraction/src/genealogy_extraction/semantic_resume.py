"""Worker-backed window ledger. Payloads never enter the public progress DTO."""

from collections import Counter
from time import perf_counter

from pydantic import TypeAdapter

from genealogy_extraction.core import (
    FactAssertion,
    NLPDiagnostics,
    PersonMention,
    RecordReview,
    SemanticWindowState,
    Span,
)
from genealogy_extraction.semantic import Window, missing_windows

Projection = TypeAdapter(
    tuple[
        RecordReview,
        dict[str, tuple[PersonMention, Span]],
        dict[str, tuple[FactAssertion, Span]],
        NLPDiagnostics,
    ]
)


class ContinueSemantic(Exception):
    """Yield the delivery without concluding its processing attempt."""


class SemanticExhausted(Exception):
    """Persistent resource or stall guard reached."""


class Ledger:
    def __init__(self, page, saved_plan):
        self.page = page
        self.store = page.pool.durable
        self.plan = set(page.todo) | set(page.states)
        self.counts = Counter()
        self.previous = {}
        self.saved_seconds = 0
        saved, units = saved_plan
        if saved:
            self.plan = {Window(*bounds) for bounds in saved}
            if list(missing_windows(page.text, [(w.start, w.end) for w in self.plan])):
                raise ValueError("Incomplete partition")
            for body in units:
                if "rejected" in body:
                    w = Window(*body["rejected"])
                    if w not in self.plan:
                        raise ValueError("Invalid deferred window")
                    page.done[w] = Projection.validate_python(body["output"])
                    continue
                state = SemanticWindowState.model_validate(body["state"])
                w = Window(state.start, state.end)
                if w not in self.plan:
                    raise ValueError("Invalid unit")
                page.states[w] = state
                if body.get("output"):
                    page.done[w] = Projection.validate_python(body["output"])
            page.todo.clear()
            page.todo.extend(
                sorted(self.plan - page.states.keys() - page.done.keys(), key=lambda w: w.start)
            )
            page.ordered.clear()
            page.ordered.extend(sorted(self.plan - page.done.keys(), key=lambda w: w.start))
        self.restored = len(units)
        self.write("restoring" if units else "segmentation", plan=not saved)

    def write(self, stage, w=None, plan=False, rejected=None):
        rows = {}
        if rejected:
            rows[str(rejected.start)] = dict(
                rejected=[rejected.start, rejected.end],
                output=Projection.dump_python(self.page.done[rejected], mode="json"),
            )

        for window in (
            [w] if w else list(self.page.states) if stage in ("segmentation", "restoring") else []
        ):
            state = self.page.states[window]
            output = self.page.done.get(window)
            values = Counter(
                checked=len(state.checked), candidates=len(state.candidates["people"]), extracted=1
            )
            if output:
                values.update(
                    facts=len(output[2]),
                    links=sum(f.predicate in ("parent", "spouse") for f, _ in output[2].values()),
                )
                if state.phase == "completed":
                    values.update(completed=1, covered=window.end - window.start)
            self.counts.subtract(self.previous.get(window, {}))
            self.previous[window] = values
            self.counts.update(values)
            if w or not self.restored:
                rows[str(window.start)] = dict(
                    state=state.model_dump(mode="json"),
                    output=Projection.dump_python(output, mode="json")
                    if output and state.phase == "completed"
                    else None,
                )
        pool = self.page.pool
        started = perf_counter()
        with pool.lock:
            metrics = dict(
                busy_seconds=sum(m["execution_seconds"] for m in pool.metrics.values()),
                wait_seconds=sum(m["wait_seconds"] for m in pool.metrics.values()),
                peak=pool.max_generating,
                generation_seconds=pool.totals["generation_seconds"],
                prompt_tokens=pool.totals["prompt_tokens"],
                completion_tokens=pool.totals["completion_tokens"],
                preflight_seconds=pool.totals["preflight_seconds"],
                errors=[m["errors"] for m in pool.metrics.values()],
                retries=sum(m["retries"] for m in pool.metrics.values()),
                checkpoint_seconds=self.saved_seconds,
                grounding_seconds=self.page.stats.semantic_stages.get("grounding", {}).get(
                    "seconds", 0
                ),
            )
        self.store.save(
            rows,
            [(item.start, item.end) for item in self.plan] if plan else None,
            dict(
                self.counts,
                metrics=metrics,
                phase=stage,
                total=len(self.plan),
                chars=len(self.page.text),
                restored=self.restored,
                splits=self.page.splits,
                limits=self.page.stats.termination_counts.get("generation_limit", 0),
                elapsed_cycle=perf_counter() - pool.start,
            ),
        )
        self.saved_seconds += perf_counter() - started
