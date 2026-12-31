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

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


RETRYABLE_REJECTIONS = {
    "invalid_output",
    "generation_limit",
    "context_limit",
    "window_limit",
    "unavailable",
}


def verify_saved_projection(page, output):
    """A stored projection must still follow from this source, including its citations."""
    from genealogy_extraction.semantic import project_window, window_grounding

    state = output[0].semantic_window
    if not getattr(page, "v4", False) or state is None:
        return
    if state.version != "5" or state.v4_revision != page.v4_revision:
        raise ValueError("Incompatible Semantic V4 checkpoint")
    ground, proofs, unresolved, _ = window_grounding(
        page.request,
        state,
        page.pool.check_cancelled,
        page.lexicon,
        v4_layout=(page.records, page.mapping),
    )
    identities, claims = project_window(page.request, state, ground, proofs, unresolved)
    if {m.id: (m, span) for m, span in identities.values()} != output[1] or {
        f.id: (f, span) for f, span in claims
    } != output[2]:
        raise ValueError("Stored Semantic projection differs from source")


class Ledger:
    def __init__(self, page, saved_plan):
        self.page = page
        self.store = page.pool.durable
        self.plan = set(page.todo) | set(page.states)
        self.counts = Counter()
        self.previous = {}
        self.reasons = Counter()
        self.window_reasons = {}
        self.grounding_seconds = 0.0
        self.saved_seconds = 0
        self.retry_epoch = getattr(self.store, "retry_epoch", 0)
        page.splits = getattr(self.store, "splits", 0)
        self.retry_windows = set()
        self.reprocessing = set()
        self.retry_errors = {}
        saved, units = saved_plan
        if units and not saved:
            raise ValueError("Missing partition")
        if saved:
            self.plan = set()
            page.states.clear()
            for entry in saved:
                start, end, *flags = entry
                window = Window(start, end)
                if flags == ["recovery_child"]:
                    page.recovery_children.add(window)
                elif flags:
                    raise ValueError("Unknown Semantic window flag")
                self.plan.add(window)
            if len(self.plan) != len(saved) or list(
                missing_windows(page.text, [(w.start, w.end) for w in self.plan])
            ):
                raise ValueError("Incomplete partition")
            seen = set()
            for body in units:
                if getattr(page, "v4", False) and "specialty" in body:
                    page.completed_tasks[body["specialty"]] = body
                    continue
                if "rejected" in body:
                    w = Window(*body["rejected"])
                    if w not in self.plan or w in seen:
                        raise ValueError("Invalid deferred window")
                    seen.add(w)
                    output = Projection.validate_python(body["output"])
                    review = output[0]
                    state = review.semantic_window
                    if (
                        review.status == "completed"
                        or len(review.context) != 1
                        or (review.context[0].start, review.context[0].end) != (w.start, w.end)
                        or (
                            state is None
                            and (output[1] or output[2])
                            or state is not None
                            and (
                                review.status != "partial"
                                or state.phase != "completed"
                                or not state.pending_issues
                                or (state.start, state.end) != (w.start, w.end)
                                or (output[3].semantic_stages or {})
                                .get("projection", {})
                                .get("accepted")
                                != len(output[2])
                            )
                        )
                    ):
                        raise ValueError("Invalid deferred projection")
                    verify_saved_projection(page, output)
                    self.count_partial(w, output)
                    if review.termination_reason in RETRYABLE_REJECTIONS:
                        self.retry_windows.add(w)
                        self.retry_errors[w] = (
                            state.pending_issues
                            if state
                            else [
                                error
                                for trace in output[3].semantic_attempts or []
                                for error in trace.get("schema_errors", [])
                            ]
                        )
                        # A V4 specialty can run out of calls/tokens mid-window.
                        # Resume it on the next delivery of this same attempt.
                        # The saved projection protects facts, and completed_tasks
                        # prevents resubmission of already verified specialties.
                        if state and state.version == "5" and state.v4_pause == "window_limit":
                            page.prior_partial[w] = output
                            continue
                        if body.get("retry_epoch", 0) < self.retry_epoch:
                            self.reprocessing.add(w)
                            if state:
                                page.prior_partial[w] = output
                            continue
                    page.done[w] = output
                    continue
                state = SemanticWindowState.model_validate(body["state"])
                w = Window(state.start, state.end)
                if getattr(page, "v4", False) and (
                    state.version != "5" or state.v4_revision != page.v4_revision
                ):
                    raise ValueError("Incompatible Semantic V4 checkpoint")
                if w not in self.plan or w in seen:
                    raise ValueError("Invalid unit")
                seen.add(w)
                page.states[w] = state
                if body.get("output"):
                    if state.phase != "completed":
                        raise ValueError("Unexpected projection for pending window")
                    page.done[w] = Projection.validate_python(body["output"])
                    verify_saved_projection(page, page.done[w])
            page.todo.clear()
            page.todo.extend(
                sorted(self.plan - page.states.keys() - page.done.keys(), key=lambda w: w.start)
            )
            page.ordered.clear()
            page.ordered.extend(sorted(self.plan - page.done.keys(), key=lambda w: w.start))
        self.restored = sum("specialty" not in unit for unit in units)
        self.restored_completed = sum(
            output[0].status == "completed" for output in page.done.values()
        )
        self.write("restoring" if units else "segmentation", plan=not saved)

    def count_partial(self, window, output):
        state = output[0].semantic_window
        if state is None:
            self.reasons.subtract(self.window_reasons.get(window, {}))
            self.window_reasons[window] = output[3].reason_counts
            self.reasons.update(output[3].reason_counts)
            return
        stats = output[3]
        stages = stats.semantic_stages or {}
        if not {"identity", "normalization", "grounding", "projection"} <= stages.keys():
            raise ValueError("Incomplete partial Semantic projection")
        ground = stages["grounding"]
        if ground["inputs"] != sum(ground[key] for key in ("accepted", "rejected", "ambiguous")):
            raise ValueError("Incomplete partial Semantic grounding")
        values = Counter(
            extracted=1,
            checked=len(state.checked),
            candidates=len(state.candidates["people"]),
            mentions=len(output[1]),
            facts=len(output[2]),
            links=sum(f.predicate in ("parent", "spouse") for f, _ in output[2].values()),
            checked_people=len(state.candidates["people"]),
            analyzed_chars=window.end - window.start,
            unconfirmed_claims=ground["rejected"] + ground["ambiguous"],
            checked_claims=ground["inputs"],
        )
        self.counts.subtract(self.previous.get(window, {}))
        self.previous[window] = values
        self.counts.update(values)
        self.reasons.subtract(self.window_reasons.get(window, {}))
        self.window_reasons[window] = stats.reason_counts
        self.reasons.update(stats.reason_counts)

    def write(self, stage, w=None, plan=False, rejected=None, result=None):
        rows = {}
        if rejected:
            self.count_partial(rejected, self.page.done[rejected])
            rows[str(rejected.start)] = dict(
                rejected=[rejected.start, rejected.end],
                output=Projection.dump_python(self.page.done[rejected], mode="json"),
                retry_epoch=self.retry_epoch,
            )
            self.retry_windows.discard(rejected)
            if self.page.done[rejected][0].termination_reason in RETRYABLE_REJECTIONS:
                self.retry_windows.add(rejected)

        for window in (
            [w] if w else list(self.page.states) if stage in ("segmentation", "restoring") else []
        ):
            state = self.page.states[window]
            self.retry_windows.discard(window)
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
                    review, people, _, stats = output
                    stages = stats.semantic_stages or {}
                    if (
                        review.semantic_window != state
                        or review.status != "completed"
                        or len(review.context) != 1
                        or (review.context[0].start, review.context[0].end)
                        != (window.start, window.end)
                        or not {"identity", "normalization", "grounding", "projection"}
                        <= stages.keys()
                        or stages["projection"].get("accepted") != len(output[2])
                    ):
                        raise ValueError("Incomplete Semantic projection")
                    grounding = stages["grounding"]
                    if grounding["inputs"] != sum(
                        grounding[k] for k in ("accepted", "rejected", "ambiguous")
                    ):
                        raise ValueError("Incomplete grounding")
                    self.reasons.subtract(self.window_reasons.get(window, {}))
                    self.window_reasons[window] = stats.reason_counts
                    self.reasons.update(stats.reason_counts)
                    values.update(
                        completed=1,
                        covered=window.end - window.start,
                        analyzed_chars=window.end - window.start,
                        unconfirmed_claims=grounding["rejected"]
                        + grounding["ambiguous"]
                        + len(state.v4_review),
                        checked_people=values["candidates"],
                        mentions=len(people),
                        checked_claims=grounding["inputs"],
                        mass_absent=int(
                            grounding["inputs"] >= 10
                            and stats.reason_counts.get("absent") == grounding["inputs"]
                        ),
                    )
                    if w:
                        self.grounding_seconds += grounding["seconds"]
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
        with pool.lock:
            started = perf_counter()
            metrics = dict(
                busy_seconds=sum(m["execution_seconds"] for m in pool.metrics.values())
                + sum(started - v[0] for v in pool.inflight.values()),
                wait_seconds=pool.wait_seconds + sum(started - t for t in pool.waiting.values()),
                generation_calls=pool.totals["generation_calls"],
                peak=pool.max_generating,
                generation_seconds=pool.totals["generation_seconds"]
                + sum(started - t for t in pool.submitted.values()),
                prompt_tokens=pool.totals["prompt_tokens"],
                completion_tokens=pool.totals["completion_tokens"],
                preflight_seconds=pool.totals["preflight_seconds"],
                errors=[m["errors"] for m in pool.metrics.values()],
                retries=sum(m["retries"] for m in pool.metrics.values()),
                checkpoint_seconds=self.saved_seconds,
                grounding_seconds=self.grounding_seconds,
            )
        submitted = (
            self.page.states.keys()
            | self.page.prior_partial.keys()
            | {
                w
                for w, output in self.page.done.items()
                if output[0].semantic_window
                or output[0].termination_reason in {"invalid_output", "generation_limit"}
            }
        )
        v4 = {}
        if getattr(self.page, "v4", False):
            reviews = [
                item[0].semantic_window
                for item in self.page.done.values()
                if item[0].semantic_window
            ]
            items = [
                dict(kind=k, start=a, end=b)
                for r in sorted(reviews, key=lambda r: r.start)
                for k, a, b in r.v4_review
            ]
            v4 = dict(
                cpu_layout_seconds=self.page.layout_elapsed,
                verified_chars=sum(r.end - r.start for r in reviews if not r.v4_review),
                v4_submitted_chars=sum(r.v4_counts.get("submitted_chars", 0) for r in reviews),
                needs_review=len(items),
                review_items=items[:64],
                restored_tasks=sum(r.v4_counts.get("restored", 0) for r in reviews),
                v4_rejected=sum(
                    sum(
                        v
                        for k, v in r.v4_counts.items()
                        if (r.v4_revision >= 4 and k == "rejected")
                        or k
                        in {
                            "unsupported",
                            "invalid_quote",
                            "reference",
                            "shape",
                            "empty_event",
                            "malformed",
                            "conflict",
                            "chronology",
                            "date_conflict",
                            "parent_conflict",
                        }
                    )
                    for r in reviews
                ),
            )
            if self.page.v4_revision >= 4:
                total = Counter()
                for state in reviews:
                    total.update(state.v4_counts)
                keys = (
                    "candidates",
                    "neural_confirmed",
                    "rejected",
                    "uncertain",
                    "technical_recovered",
                    "review_calls",
                    "review_success",
                    "additional_proposed",
                    "new_evidence",
                    "generation_limit",
                    "malformed",
                    "unavailable",
                    "generation_uncertain",
                    "context_limit",
                    "review_limit",
                    "source_veto",
                    "missing_votes",
                    "conflicting_votes",
                    "reference",
                    "shape",
                    "invalid_quote",
                    "unsupported",
                )
                if self.page.v4_revision < 7:
                    total["neural_confirmed"] = total["supported"]
                v4["verification"] = {k: total[k] for k in keys}
                with pool.lock:
                    v4["model_nodes"] = [
                        {
                            k: m[k]
                            for k in (
                                "generation_calls",
                                "prompt_tokens",
                                "completion_tokens",
                                "generation_seconds",
                                "tokenization_seconds",
                                "errors",
                            )
                        }
                        for m in pool.metrics.values()
                    ]
        if getattr(self.page, "primary_only", False):
            for row in rows.values():
                row["policy"] = "context5"
        self.store.save(
            rows,
            [
                (item.start, item.end, "recovery_child")
                if item in self.page.recovery_children
                else (item.start, item.end)
                for item in sorted(self.plan, key=lambda item: item.start)
            ]
            if plan
            else None,
            dict(
                self.counts,
                **v4,
                unfinished_windows=len(self.plan) - self.counts["completed"],
                submitted_chars=sum(w.end - w.start for w in self.plan & submitted),
                verified_facts=self.counts["facts"],
                final_mentions=len(result.mentions) if result else None,
                final_facts=len(result.facts) if result else None,
                final_links=sum(f.predicate in ("parent", "spouse") for f in result.facts)
                if result
                else None,
                reason_counts=dict(+self.reasons),
                checked_people=self.counts["checked_people"],
                checked_claims=self.counts["checked_claims"],
                mass_absent=self.counts["mass_absent"],
                mentions=self.counts["mentions"],
                metrics=metrics,
                phase=stage,
                total=len(self.plan),
                chars=len(self.page.text),
                restored=self.restored,
                restored_completed=self.restored_completed,
                retry_pending=len(self.retry_windows),
                splits=self.page.splits,
                limits=self.page.stats.termination_counts.get("generation_limit", 0),
                elapsed_cycle=perf_counter() - pool.start,
            ),
        )
        self.saved_seconds += perf_counter() - started
