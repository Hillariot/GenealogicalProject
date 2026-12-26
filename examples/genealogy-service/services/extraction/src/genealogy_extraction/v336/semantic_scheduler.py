"""Parallel I/O, source-ordered allocation of scarce review calls, single-writer snapshots."""

import json
from collections import Counter, deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from copy import copy
from hashlib import sha256
from queue import SimpleQueue
from time import perf_counter
from uuid import uuid4

from genealogy_extraction.core import NLPDiagnostics, SemanticWindowState
from genealogy_extraction.qwen import (
    QwenContextExceeded,
    QwenGenerationLimit,
    QwenInvalidOutput,
    QwenJSONError,
    QwenSchemaError,
    QwenUnavailable,
)
from genealogy_extraction.review_runtime import ReviewBudget
from genealogy_extraction.semantic_resume import ContinueSemantic, SemanticExhausted
from genealogy_extraction.v336.semantic import (
    MAX_SOURCE_CHARS,
    Window,
    claim_keys,
    missing_windows,
    normalized_key,
    reviewable,
    stage,
    window_grounding,
)
from genealogy_extraction.v336.semantic_contract import (
    PROMPT,
    SemanticRelationRepair,
    SemanticResponse,
    relation_error_guidance,
    salvage_relation_ids,
)
from genealogy_extraction.v336.semantic_grounding import SourceLexicon, paragraphs, sentences
from genealogy_extraction.v336.semantic_pool import BudgetExceeded, PoolClient
from genealogy_extraction.v336.semantic_resume import Ledger


def diagnostics():
    return NLPDiagnostics(semantic_stages={}, effective_mode="semantic", semantic_decisions=[])


def plan(text, windows, profiles, window_max_chars=None):
    if window_max_chars is not None:
        for w in windows:
            while w.end - w.context_start(text) > window_max_chars:
                if text[w.start : w.end].isspace():
                    for start in range(w.start, w.end, window_max_chars):
                        yield Window(start, min(start + window_max_chars, w.end))
                    w = None
                    break
                # Pack whole paragraphs first. Use a sentence boundary when
                # even the first paragraph would exceed the target.
                limit = w.context_start(text) + window_max_chars
                cuts = (a for a, _ in paragraphs(text, w.start, w.end) if a > w.start)
                at = None
                for a in cuts:
                    if a > limit:
                        break
                    at = a
                if at is None:
                    for _, end in sentences(text, w.start, w.end):
                        if end > limit:
                            at = at or end
                            break
                        at = end
                if at is None or at >= w.end:
                    break
                yield Window(w.start, at)
                w = Window(at, w.end)
            if w is not None:
                yield w
        return
    # A reply token limit does not measure source size. For an admissible
    # source window let the endpoint's exact context check decide.
    target = MAX_SOURCE_CHARS
    pending = deque(windows)
    while pending:
        w = pending.popleft()
        if w.end - w.context_start(text) > target and (parts := w.split(text)):
            pending.extendleft(reversed(parts))
        else:
            yield w


def repair_partition(text, window):
    """Make one smaller plan for a long response that fails validation."""
    target = max(1600, (window.end - window.start + 3) // 4)
    work = [window]
    parts = []
    while work:
        part = work.pop()
        if (
            part.end - part.start > target
            and (children := part.split(text))
            and all(child.end - child.start >= 512 for child in children)
        ):
            work.extend(reversed(children))
        else:
            parts.append(part)
    return parts if 1 < len(parts) <= 8 else []


class Journal:
    """Short-lived private candidate checkpoint, separate from the public job artifact."""

    def __init__(self, pool, request):
        from genealogy_extraction.compatibility import (
            SEMANTIC_PREVIOUS_IMPLEMENTATIONS,
            runtime_implementation_digest,
        )

        self.store = pool.store
        self.ttl = pool.config.checkpoint_ttl
        self.owner = uuid4().hex
        digest = sha256(request.model_dump_json().encode())
        pool.document = digest.hexdigest()
        digest.update(pool.settings.model_dump_json().encode())
        # v3.3.2 used the source-wide implementation hash. Its durable
        # projection and grounding formats remain compatible with this fix.
        self.compatible_keys = []
        for revision in (
            *SEMANTIC_PREVIOUS_IMPLEMENTATIONS,
            "5f8478e5075e51752184ae416c80bb056199d315ab8daab34e816f77180705bc",
            "9f1bb8a1b527e984e833d90531d5abfaa9353ba3b29d22de868320e4c3e50ab3",
            "854be10b63fd97e8a856b1529449fd7b8b26ca2dd278bb560b170e81315d3abe",
            "0c58fd322a65ca40fa8f09d86b32b8141206c75e943cc4e875909bea21e684c4",
        ):
            previous = digest.copy()
            previous.update(revision.encode())
            self.compatible_keys.append("progress:" + previous.hexdigest())
        digest.update(runtime_implementation_digest().encode())
        self.key = "progress:" + digest.hexdigest()

    def load(self):
        def begin(record):
            record["owner"] = self.owner
            return [SemanticWindowState.model_validate(s) for s in record.get("windows", [])]

        return self.store.update(self.key, begin, self.ttl) if self.ttl else []

    def save(self, states):
        if not self.ttl:
            return

        def persist(record):
            if record.get("owner") != self.owner:
                raise QwenUnavailable("Superseded Semantic attempt")
            if states is None:
                record.clear()
            else:
                record["windows"] = [s.model_dump(mode="json") for s in states.values()]

        self.store.update(self.key, persist, self.ttl)


class Page:
    def __init__(self, provider, request, saved):
        self.pool = PoolClient(provider)
        self.worker = copy(provider)
        self.worker.client = self.pool
        self.request = request
        self.text = request.text
        self.stats = diagnostics()
        self.lexicon = None
        self.budget = ReviewBudget(
            min(2, self.pool.settings.review_max_calls), parent=provider.review_budget
        )
        self.remaining = self.budget.remaining
        self.tried = set()
        self.progress = SimpleQueue()
        self.journal = Journal(self.pool, request)
        restored = []
        if saved is not None:
            _, _, reviews, _ = provider.checkpoint(request, saved)
            restored = [r.semantic_window for r in reviews.values()]
        self.states = {Window(s.start, s.end): s for s in restored}
        for state in [] if self.pool.durable else self.journal.load():
            w = Window(state.start, state.end)
            old = self.states.get(w)
            if not old or (old.phase != "completed" and len(state.checked) >= len(old.checked)):
                self.states[w] = state
        saved_plan = (
            self.pool.durable.open(self.journal.key, self.journal.compatible_keys)
            if self.pool.durable
            else (None, [])
        )
        holes = missing_windows(self.text, [(w.start, w.end) for w in self.states])
        self.todo = (
            deque()
            if saved_plan[0]
            else deque(
                plan(
                    self.text, holes, self.pool.config.endpoints, self.pool.config.window_max_chars
                )
            )
        )
        self.ordered = deque(sorted([*self.todo, *self.states], key=lambda w: w.start))
        self.pending = {}
        self.done = {}
        self.prior_partial = {}
        self.repair_counts = {}
        self.splits = 0
        self.recovery_children = set()
        self.ledger = Ledger(self, saved_plan) if self.pool.durable else None
        if self.ordered:
            self.lexicon = SourceLexicon.read(self.text)
        self.yielding = False

    def partition(self, w, parts):
        if self.ledger and self.splits + len(parts) - 1 > self.pool.config.max_job_calls:
            raise SemanticExhausted("splits")
        self.splits += len(parts) - 1
        i = self.ordered.index(w)
        self.ordered.remove(w)
        for offset, part in enumerate(parts):
            self.ordered.insert(i + offset, part)
        self.todo.extendleft(reversed(parts))
        if self.ledger:
            self.ledger.plan.remove(w)
            self.ledger.plan.update(parts)
            self.ledger.write("extraction", plan=True)

    def extract(self, w):
        if self.text[w.start : w.end].isspace() and w.end - w.start <= MAX_SOURCE_CHARS:
            return SemanticWindowState(
                version="4",
                start=w.start,
                end=w.end,
                source_start=w.start,
                phase="extracted",
                candidates=SemanticResponse(
                    people=[], parents=[], marriages=[], surname_changes=[]
                ).model_dump(mode="json"),
            )
        low = w.context_start(self.text)
        source = self.text[low : w.end]
        if len(source) > MAX_SOURCE_CHARS:
            return "source_size"
        if prior := self.prior_partial.get(w):
            state = prior[0].semantic_window
            return self.repair_relations(w, state, self.text[state.source_start : state.end])
        correcting = self.ledger and w in self.ledger.reprocessing
        prompt = PROMPT + source
        if correcting:
            prompt += (
                "\nПроверь JSON перед ответом: все ID людей уникальны, положительны и целочисленны. "
                "Каждая связь должна использовать только ID из people. "
                "Не добавляй неподтверждённые отношения или отсутствующих людей."
            )
            prompt += relation_error_guidance(self.ledger.retry_errors.get(w, []))
        failures = []
        try:
            answer = self.pool.complete(
                "",
                None,
                SemanticResponse,
                window=[w.start, w.end],
                retries=0,
                wire_messages=[{"role": "user", "content": prompt}],
                repair_invalid=not correcting and w not in self.recovery_children,
                max_output_tokens=None
                if self.pool.config.window_max_chars or self.ledger
                else 512 + len(source) // 4,
            )
        except QwenContextExceeded:
            return "context_limit"
        except QwenGenerationLimit:
            return "generation_limit"
        except QwenJSONError:
            return "invalid_response"
        except QwenSchemaError as exc:
            recovered = salvage_relation_ids(exc.payload)
            if recovered is None:
                return "invalid_response"
            answer, failures = recovered
        except QwenInvalidOutput:
            return "invalid_output"
        except BudgetExceeded:
            return "window_limit"
        except QwenUnavailable:
            return "unavailable"
        return SemanticWindowState(
            version="4",
            start=w.start,
            end=w.end,
            source_start=low,
            phase="extracted",
            candidates=answer.model_dump(mode="json"),
            schema_errors=failures,
        )

    def repair_relations(self, w, state, source):
        slots = sorted({path.rsplit(".", 1)[0] for path in state.schema_errors})
        prompt = (
            "Восстанови только ошибочные строки родства по исходному тексту. "
            "Сохранённая таблица участников и валидные строки неизменны. Используй их ID. "
            'Верни JSON {"repairs": [{"path": "parents.0", "row": [1, 2]}], "people": []}. '
            "path — один из указанных слотов; row — полная строка соответствующего массива. "
            "В parents сначала ребёнок, затем родитель. В marriages два супруга и дата или null. "
            "В surname_changes ID и фамилия. Пропусти слот, если доказательства недостаточны. "
            "Нового участника можно добавить только с новым ID и явно указанным в тексте именем, "
            "датой и местом рождения только при их наличии. Не повторяй сохранённые строки.\n"
            "Ошибочные слоты: " + json.dumps(slots, ensure_ascii=False) + "\n"
            "Ошибочные ссылки: " + json.dumps(state.schema_errors, ensure_ascii=False) + "\n"
            "Сохранённые данные: " + json.dumps(state.candidates, ensure_ascii=False) + "\n"
            "Исходный текст:\n" + source
        )
        try:
            answer = self.pool.complete(
                "",
                None,
                SemanticRelationRepair,
                window=[w.start, w.end],
                retries=0,
                wire_messages=[{"role": "user", "content": prompt}],
                repair_invalid=False,
                max_output_tokens=None,
            )
        except QwenContextExceeded:
            return "context_limit"
        except QwenGenerationLimit:
            return "generation_limit"
        except QwenInvalidOutput:
            return "retry_schema_invalid"
        except BudgetExceeded:
            return "window_limit"
        except QwenUnavailable:
            return "unavailable"
        if not answer.repairs:
            return "retry_no_repair"
        try:
            combined, additions, remaining, selected = answer.apply(
                state.candidates, state.schema_errors
            )
        except ValueError:
            return "retry_schema_invalid"

        def verify(combined, remaining):
            candidate = state.model_copy(
                update={
                    "candidates": combined.model_dump(mode="json"),
                    "schema_errors": remaining,
                    "phase": "extracted",
                    "checked": [],
                    "corrected": [],
                }
            )
            ground, proofs, issues, _ = window_grounding(
                self.request, candidate, self.pool.check_cancelled, self.lexicon
            )
            return (
                candidate,
                ground,
                {
                    (
                        proof.subject,
                        proof.predicate,
                        proof.related,
                        normalized_key(proof.predicate, proof.value),
                    )
                    for proof in proofs
                },
                issues,
            )

        def claim_set(response):
            return {
                (subject, predicate, related, normalized_key(predicate, value))
                for subject, predicate, related, value in claim_keys(response)
            }

        candidate, ground, supported, issues = verify(combined, remaining)
        schema_rejected = len(answer.repairs) - len(selected)
        grounded_rejected = 0
        if (
            not claim_set(additions) <= supported
            or not {row[0] for row in additions.people} <= ground.anchors.keys()
        ):
            # Keep only individually supported rows and their anchored additions.
            # Recheck the combined context: dropping one proposed relation can
            # change the interpretation of another, particularly family roles.
            empty = SemanticResponse(people=[], parents=[], marriages=[], surname_changes=[])
            ungrounded_people = {
                row[0]
                for row in additions.people
                if row[0] not in ground.anchors
                or not claim_set(empty.model_copy(update={"people": [row]})) <= supported
            }
            verified = [
                repair
                for repair in selected
                if not set(repair.endpoints) & ungrounded_people
                and claim_set(empty.model_copy(update={repair.field: [repair.row]})) <= supported
            ]
            grounded_rejected = len(selected) - len(verified)
            if not verified:
                return "retry_ungrounded"
            combined, additions, remaining, _ = answer.model_copy(
                update={"repairs": verified}
            ).apply(state.candidates, state.schema_errors)
            candidate, ground, supported, issues = verify(combined, remaining)
            if (
                not claim_set(additions) <= supported
                or not {row[0] for row in additions.people} <= ground.anchors.keys()
            ):
                return "retry_ungrounded"
        self.repair_counts[w] = {
            key: value
            for key, value in (
                ("retry_schema_rows_rejected", schema_rejected),
                ("retry_ungrounded_rows_rejected", grounded_rejected),
            )
            if value
        }
        # Review indices are grammar-relative. Transfer only identical resolved
        # issues, then compare the entire projected evidence before publication.
        if state.checked:
            _, _, old_issues, _ = window_grounding(
                self.request, state, self.pool.check_cancelled, self.lexicon
            )
            checked, corrected = [], []
            for index in state.checked:
                matches = [i for i, issue in enumerate(issues) if issue == old_issues[index]]
                if len(matches) == 1:
                    checked.extend(matches)
                    if index in state.corrected:
                        corrected.extend(matches)
            candidate = candidate.model_copy(
                update={"checked": sorted(set(checked)), "corrected": sorted(set(corrected))}
            )
        return candidate

    def extracted(self, w, value):
        ok = isinstance(value, SemanticWindowState)
        stage(self.stats, "primary", inputs=1, accepted=int(ok), rejected=int(not ok))
        if ok:
            if (
                value.schema_errors
                and not value.candidates["people"]
                and w not in self.recovery_children
                and not (self.ledger and w in self.ledger.reprocessing)
                and (parts := repair_partition(self.text, w))
            ):
                self.recovery_children.update(parts)
                self.stats.termination_counts["invalid_response_split"] = (
                    self.stats.termination_counts.get("invalid_response_split", 0) + 1
                )
                self.partition(w, parts)
                return
            self.states[w] = value
            if self.ledger and w not in self.prior_partial:
                self.ledger.write("grounding", w)
            return
        if value == "invalid_response":
            if (
                not (self.ledger and w in self.ledger.reprocessing)
                and w not in self.recovery_children
                and (parts := repair_partition(self.text, w))
            ):
                self.recovery_children.update(parts)
                self.stats.termination_counts["invalid_response_split"] = (
                    self.stats.termination_counts.get("invalid_response_split", 0) + 1
                )
                self.partition(w, parts)
                return
            value = "invalid_output"
        if (
            value in ("context_limit", "generation_limit", "source_size")
            and not (self.ledger and w in self.ledger.reprocessing)
            and (value != "generation_limit" or w not in self.recovery_children)
            and (self.ledger or self.pool.totals["generation_calls"] < self.pool.config.max_calls)
            and (self.ledger or self.splits < self.pool.config.max_calls)
            and (parts := w.split(self.text))
        ):
            self.stats.termination_counts[value] = self.stats.termination_counts.get(value, 0) + 1
            if value == "generation_limit" or w in self.recovery_children:
                self.recovery_children.discard(w)
                self.recovery_children.update(parts)
            self.partition(w, parts)
            return
        if self.ledger and value in ("window_limit", "unavailable"):
            self.yielding = True
        local = diagnostics()
        if value in {"retry_schema_invalid", "retry_no_repair", "retry_ungrounded"}:
            local.termination_counts[value] = 1
            value = "invalid_output"
        if value == "invalid_output":
            with self.pool.lock:
                local.semantic_attempts = [
                    trace
                    for trace in self.pool.attempts
                    if trace["window"] == [w.start, w.end] and trace["outcome"] == "invalid_output"
                ]
        output = (
            self.worker.window_review(self.request, w, reason=value),
            {},
            {},
            local,
        )
        if prior := self.prior_partial.get(w):
            output = (*prior[:3], prior[3].model_copy(deep=True))
            output[3].semantic_attempts = [
                *(output[3].semantic_attempts or []),
                *(local.semantic_attempts or []),
            ]
            output[3].termination_counts = dict(
                Counter(output[3].termination_counts) + Counter(local.termination_counts)
            )
        self.done[w] = output
        if self.ledger and value not in ("unavailable", "window_limit"):
            self.prior_partial.pop(w, None)
            self.ledger.write("extraction", rejected=w)

    def project(self, w, state, prepared, limit):
        people, facts, local = {}, {}, diagnostics()
        local.termination_counts.update(self.repair_counts.get(w, {}))

        def checkpoint(review, anchors, assertions):
            # A soft worker timeout during verification must retain all facts
            # already supported by the source, including this pending window.
            local_people = {m.id: (m, span) for m, span in anchors.values()}
            local_facts = {f.id: (f, span) for f, span in assertions}
            self.progress.put((w, (review, local_people, local_facts, diagnostics())))

        review = self.worker.process_window(
            self.request,
            w,
            state,
            people,
            facts,
            local,
            ReviewBudget(limit, parent=self.budget),
            self.tried,
            lambda event: None,
            self.lexicon,
            checkpoint,
            prepared,
        )
        return review, people, facts, local

    def ready(self, executor):
        # Wait for the earlier prefix only to allocate Reviewer quota, never for extraction.
        while self.ordered:
            w = self.ordered[0]
            if w in self.done:
                self.ordered.popleft()
                continue
            if w not in self.states:
                return
            state = self.states[w]
            started = perf_counter()
            prepared = window_grounding(
                self.request, state, self.pool.check_cancelled, self.lexicon
            )
            # Keep timing with the unit so it survives a worker restart.
            prepared[0].verification_seconds = max(
                0,
                perf_counter()
                - started
                - prepared[0].identity_seconds
                - prepared[0].normalization_seconds,
            )
            demand = sum(
                reviewable(issue) and i not in state.checked for i, issue in enumerate(prepared[2])
            )
            limit = (
                0
                if state.phase == "completed" or w in self.prior_partial
                else min(self.remaining, demand)
            )
            if limit and len(self.ordered) == 1:
                limit = self.remaining
            self.remaining -= limit
            self.ordered.popleft()
            if limit:
                self.pending[executor.submit(self.project, w, state, prepared, limit)] = (
                    w,
                    "review",
                )
            else:
                self.finish(w, self.project(w, state, prepared, 0))

    def finish(self, w, output):
        state = output[0].semantic_window
        if state.schema_errors:
            with self.pool.lock:
                output[3].semantic_attempts = [
                    trace
                    for trace in self.pool.attempts
                    if trace["window"] == [w.start, w.end] and trace["outcome"] == "invalid_output"
                ]
        if prior := self.prior_partial.get(w):
            if state.phase != "completed":
                if output[0].termination_reason != "review_cancelled":
                    self.yielding = True
                return
            # A correction cannot erase a previously source-confirmed claim.
            if any(output[i].get(key) != value for i in (1, 2) for key, value in prior[i].items()):
                output = prior
                state = output[0].semantic_window
                counts = output[3].termination_counts
                counts["retry_omitted_confirmed"] = counts.get("retry_omitted_confirmed", 0) + 1
            else:
                counts = output[3].termination_counts
                for reason, count in prior[3].termination_counts.items():
                    if reason.startswith("retry_"):
                        counts[reason] = counts.get(reason, 0) + count
                repaired = len(prior[0].semantic_window.schema_errors) - len(state.schema_errors)
                counts["retry_repaired_references"] = (
                    counts.get("retry_repaired_references", 0) + repaired
                )
            self.prior_partial.pop(w)
        self.done[w] = output
        self.states[w] = state
        if self.ledger:
            if state.phase == "completed" and output[0].status == "partial":
                del self.states[w]
                self.ledger.write("extraction", rejected=w)
            else:
                self.ledger.write("review" if state.phase != "completed" else "extraction", w)

    def snapshot(self):
        people, facts, reviews = {}, {}, {}
        stats = self.stats.model_copy(deep=True)
        prior_attempts = []
        available = self.prior_partial | self.done
        for w in sorted(set(available) | set(self.states), key=lambda w: w.start):
            if w not in available:
                state = self.states[w]
                if state.phase == "completed":
                    # An earlier hole can temporarily block re-projection on resume.
                    state = state.model_copy(update={"phase": "grounded"})
                reviews[w.start, w.end] = self.worker.window_review(
                    self.request,
                    w,
                    state=state,
                    reason="review_cancelled"
                    if state.phase == "review_pending"
                    else "grounding_cancelled",
                )
                continue
            review, anchors, claims, local = available[w]
            reviews[w.start, w.end] = review
            for key, entry in anchors.items():
                people.setdefault(key, entry)
            for key, entry in claims.items():
                facts.setdefault(key, entry)
            for name, entry in local.semantic_stages.items():
                stage(
                    stats,
                    name,
                    elapsed=entry["seconds"],
                    **{k: v for k, v in entry.items() if k != "seconds"},
                )
            stats.semantic_decisions.extend(local.semantic_decisions)
            prior_attempts.extend(local.semantic_attempts or ())
            stats.accepted_changes += local.accepted_changes
            stats.rejected_changes += local.rejected_changes
            stats.termination_counts = dict(
                Counter(stats.termination_counts) + Counter(local.termination_counts)
            )
        counters, served = self.pool.report(stats)
        stats.semantic_attempts.extend(
            trace for trace in prior_attempts if trace not in stats.semantic_attempts
        )
        result = self.worker.result(
            self.request,
            people,
            facts,
            reviews,
            stats,
            self.budget,
            counters,
            served,
            self.pool.start,
        )

        if self.ledger:
            result.diagnostics.semantic_stages["checkpoint"] = dict(
                restored=self.ledger.restored,
                restored_completed=self.ledger.restored_completed,
                retry_pending=len(self.ledger.retry_windows),
                created=len(self.ledger.plan) - self.ledger.restored,
                completed=self.ledger.counts["completed"],
            )
        models = sorted({p.model for p in self.pool.config.endpoints})
        result.diagnostics.requested_model = models[0] if len(models) == 1 else "semantic-pool"
        result.diagnostics.semantic_seconds = perf_counter() - self.pool.start
        return result

    def publish(self):
        if self.ledger:
            return
        self.journal.save(self.states)
        if self.worker.checkpoint_observer:
            self.worker.checkpoint_observer(self.snapshot())

    def run(self):
        width = len(self.pool.config.endpoints)
        executor = ThreadPoolExecutor(max_workers=width + 2, thread_name_prefix="semantic")
        exhausted = None
        try:
            while self.todo or self.pending or self.ordered:
                self.pool.check_cancelled()
                room = width - sum(role == "extract" for _, role in self.pending.values())
                if (
                    self.ledger
                    and self.todo
                    and (
                        self.pool.totals["generation_calls"] >= self.pool.config.max_calls
                        or self.pool.admission_closed()
                    )
                ):
                    self.yielding = True
                # Preserve the last calls for pending reviews. Otherwise let
                # free endpoints work while the writer verifies the prefix.
                if (
                    self.ledger
                    and self.remaining
                    and self.pool.config.max_calls - self.pool.totals["generation_calls"]
                    <= width + self.remaining
                ):
                    self.ready(executor)
                while room and self.todo and not self.yielding:
                    w = self.todo.popleft()
                    self.pending[executor.submit(self.extract, w)] = (w, "extract")
                    room -= 1
                self.ready(executor)
                if not self.pending:
                    if exhausted:
                        self.ledger.write("waiting")
                        raise exhausted
                    if self.yielding:
                        raise ContinueSemantic()
                    continue
                completed, _ = wait(self.pending, timeout=0.05, return_when=FIRST_COMPLETED)
                changed = False
                while not self.progress.empty():
                    w, partial = self.progress.get()
                    if (w, "review") in self.pending.values():
                        self.finish(w, partial)
                        changed = True
                for future in completed:
                    w, role = self.pending.pop(future)
                    try:
                        if role == "extract":
                            self.extracted(w, future.result())
                        else:
                            self.finish(w, future.result())
                    except SemanticExhausted as error:
                        exhausted = error
                        self.yielding = True
                    changed = True
                if changed and (self.states or self.done):
                    self.publish()
            self.pool.check_cancelled()
            if self.ledger:
                if exhausted:
                    self.ledger.write("waiting")
                    raise exhausted
                if self.yielding or any(
                    item[0].termination_reason
                    in {"review_cancelled", "review_unavailable", "grounding_cancelled"}
                    for item in self.done.values()
                ):
                    raise ContinueSemantic()
                self.ledger.write("identity")
                result = self.snapshot()
                self.ledger.write("projection", result=result)
                return result
            result = self.snapshot()
            self.journal.save(
                None if all(r.status == "completed" for r in result.reviews) else self.states
            )
            return result
        except TimeoutError:
            self.pool.stopped.set()
            self.pool.cancel()
            if self.ledger:
                # The Worker closes its event loop after this delivery. Allow
                # HTTP timeouts already in flight a short cleanup interval for
                # ticket release. Never wait beyond the page's outer timeout.
                if self.pending:
                    wait(self.pending, timeout=1)
                # A sibling may have returned a valid result while a different
                # request timed out. Drain only completed futures, never late writes.
                for future, (window, role) in list(self.pending.items()):
                    if future.done() and not future.cancelled() and future.exception() is None:
                        if role == "extract":
                            self.extracted(window, future.result())
                        else:
                            self.finish(window, future.result())
                self.ledger.write("waiting")
                raise ContinueSemantic() from None
            for w in set(self.ordered) | set(self.todo) | {w for w, _ in self.pending.values()}:
                if w not in self.states and w not in self.done:
                    self.done[w] = (
                        self.worker.window_review(self.request, w, reason="timeout"),
                        {},
                        {},
                        diagnostics(),
                    )
            result = self.snapshot()
            result.limitations.append("Semantic page checkpoint: timeout")
            return result
        finally:
            self.pool.stopped.set()
            executor.shutdown(wait=False, cancel_futures=True)


def schedule(provider, request, saved):
    return Page(provider, request, saved).run()
