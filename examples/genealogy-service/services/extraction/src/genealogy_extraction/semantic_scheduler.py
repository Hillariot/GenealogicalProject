"""Parallel I/O, source-ordered allocation of scarce review calls, single-writer snapshots."""

import re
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
from genealogy_extraction.semantic import (
    MAX_SOURCE_CHARS,
    Window,
    missing_windows,
    reviewable,
    stage,
    window_grounding,
)
from genealogy_extraction.semantic_contract import (
    PROMPT,
    SemanticResponse,
)
from genealogy_extraction.semantic_grounding import SourceLexicon, paragraphs, sentences
from genealogy_extraction.semantic_pool import BudgetExceeded, PoolClient
from genealogy_extraction.semantic_recovery import merge_recovery, recovery_prompt
from genealogy_extraction.semantic_resume import ContinueSemantic, Ledger, SemanticExhausted
from genealogy_extraction.semantic_wire import (
    SemanticRecoveryResponse,
    SemanticWireResponse,
    recover_payload,
)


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
            PRE_42,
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
        # Exact pre-fix implementations (LF/CRLF). A compatible journal
        # must retain the grammar that produced its evidence and task keys.
        self.v4_previous = {}
        self.v41_previous = []
        # a84dbc8 supported both modes with separate ledger namespaces.
        previous_batch = (
            "cbe7ef72142908a9b2c03e47f2d578757d99addad8f32a1647689e07082e7ab3",
            "2ee58e2cddf5144b4e62ea323bd1798dd148f21fd1e89f0c1a2b5249afdb1722",
        )
        for revision, implementation in (
            *((3, key) for key in previous_batch),
            # ecad685, LF and CRLF
            (3, "62d6effe9f6301208acf7bfd48ab8ca1461cdb342c679de55da3332efa1cfc86"),
            (3, "893453b34980714bac41f82cfc5159b6202c9958f49a1560912e1747203ef424"),
            # 99c10d3
            (3, "976a8894e82ed94cd4b2fa3a353ee91e536e616016ca8de419861d0664d6e20e"),
            (3, "66283bee0ef33a40bdad58330fd3ae21a2fe3d2ea6f2976f27738d010ebb91c3"),
            # 4cfdff0
            (2, "dc9334139c0dda58bd2503a70a3920ac427daff8d00ccd4a80d9a17b89897b99"),
            (2, "847175da2137ced6796f849729302cb7b175764ff327e2186bf7061da86a2689"),
        ):
            previous = digest.copy()
            previous.update(implementation.encode())
            previous_key = "progress:" + previous.hexdigest()
            self.v4_previous[previous_key] = revision
            if implementation in previous_batch:
                self.v41_previous.append(previous_key)
        # 97cacae (LF/CRLF) also supported the 4.0 and 4.1 modes.
        self.life_previous = []
        for implementation in (
            "8b869f81008d0ec8e85ac114fd0faa0d92cdb33c7ca11adb358bad5d150d2fb6",
            "81414728224ca4d01666eeab9f15bd8ea903ac5326b09fc9ea5a9db66c152d02",
        ):
            previous = digest.copy()
            previous.update(implementation.encode())
            self.life_previous.append("progress:" + previous.hexdigest())
        self.pair_previous = []
        for implementation in PRE_42:
            previous = digest.copy()
            previous.update(implementation.encode())
            self.pair_previous.append("progress:" + previous.hexdigest())
        # Preserve the ledger and original packet prompts for in-flight jobs
        # on f144d485, 6a15e061 and 1bfc7d2 (LF / CRLF).
        self.resume_previous = []
        for implementation in (
            "e08083c571db6b876b0581433f0c5d203f3a08e6c16bf91080323e83f22bf04d",
            "e0be35d86f021963e1fa9efe61113535cfa694830c5d86f8f7dec28c8d11b396",
            "1a31cfee1ce4a6b290ae872e20b9028053cceb7d8cd514c96b228cd97b10aafa",
            "a6e56d85097a31e584704e9da6ff160a35b23ef3bac0bda3ab1c66d1d505de32",
            "f9ec2a72b665eb2a60cfcafca08b11cb4f74799812d2da5b9b4ffde714486ed4",
            "1637a2b6ac77694444ad041f61555c22230cd8bc468263ecad73a5b44672fd48",
        ):
            previous = digest.copy()
            previous.update(implementation.encode())
            self.resume_previous.append("progress:" + previous.hexdigest())
        self.compatible_keys.extend(self.resume_previous)

        # 054b7cf, ba22407 and 900535f LF/CRLF: retain original primary packets.
        def primary_key(implementation):
            previous = digest.copy()
            previous.update(implementation.encode())
            key = "progress:" + previous.hexdigest()
            return "progress:" + sha256((key + "semantic-v4.2/1").encode()).hexdigest()

        self.original_primary = {
            primary_key(version)
            for version in (
                "53221615b854dae2bee064337e8b681ed2a605cfea032c956f5e27b9f1a4aad4",
                "842622608d1e4e429adf1820088a35641e541f947153ba6d0209d5fc93f0cb35",
                "c2d673ec1ced9f4ba363f8dc88d8b1e9ab41ddefd477ec63e2e318f612997a82",
                "72f53e7bf3c0479f800d2aacf3f0951bf546ea5666364591183d0593edd58754",
                "ec7215a9510f0aaf4b35ef2dce43ca2a6eb8e69841110435d7023ae4844e23da",
                "6bf585812682329ddb112c4da4c1aae27f2bb6b9ab3b18abcf7403dd299d99bc",
            )
        }
        # 02f1cfa and a50d5f0 used the prior per-packet schema and review rules.
        self.primary_only = self.original_primary | {
            primary_key(version)
            for version in (
                "f78c92a24e955f939150de59668c7d3039786f5aa6341ccf882c1491cc3d7de1",
                "1ea1f84eea8c5cddd09d30443bd149b782dadd3ba9e416458e1cfda07f42ee69",
                "4954ae8ecc71e5113d750fb35cf4d6b66e730df53e1d5600dfec484ffe441671",
                "fa214f5acd6372e43dfa187f1a321ce8c0e1c0faa6ab9c4423561d18be8f7000",
            )
        }
        # 27f473c (LF/CRLF) introduced short-name/passage discovery packets.
        # Primary packets may be reused only when their exact fingerprint is
        # unchanged; all prior review decisions must be revalidated.
        self.latest_primary = {
            primary_key(version)
            for version in (
                "b51641360be3c79f8f9b39a1c325f2bafaf763f682789cf35e347b8147d3a6b6",
                "319fd5f7565176375ce992deb867bc761dc62228207426b545484b6a2ebf9c2f",
                "c27acec3d6b5604e269db146c4d99ad68d942e32677655b6ae9c101a62e39a78",
                "2bc028e7d5611cdea7958a7cee4b7e802a90a3334560459d104309f39a3f6d7f",
            )
        }
        self.primary_only.update(self.latest_primary)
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
        from genealogy_extraction.semantic_v41 import enabled

        self.v4 = getattr(self.pool.settings, "semantic_version", None) in {
            "4.0",
            "4.1",
            "4.2",
            "4.3",
        }
        neural = enabled(self.pool.settings)
        self.completed_tasks = {}
        if self.v4:
            from genealogy_extraction.semantic_v4 import (
                CONTRACT,
                LAYOUT_REVISION,
                analyze,
                identity_plan,
                schedule_records,
            )

            prior_layouts = {
                "progress:" + sha256((key + CONTRACT).encode()).hexdigest(): revision
                for key, revision in self.journal.v4_previous.items()
            }
            for key in self.journal.v41_previous:
                prior_layouts[
                    "progress:" + sha256((key + "semantic-v4.1/1").encode()).hexdigest()
                ] = 4
            for key in self.journal.life_previous:
                prior_layouts["progress:" + sha256((key + CONTRACT).encode()).hexdigest()] = 3
                prior_layouts[
                    "progress:" + sha256((key + "semantic-v4.1/2").encode()).hexdigest()
                ] = 5
            legacy = "progress:" + sha256((self.journal.key + CONTRACT).encode()).hexdigest()
            batch = (
                "progress:" + sha256((self.journal.key + "semantic-v4.1/3").encode()).hexdigest()
            )
            current = (
                "progress:" + sha256((self.journal.key + "semantic-v4.2/1").encode()).hexdigest()
            )
            for key in self.journal.pair_previous:
                prior_layouts["progress:" + sha256((key + CONTRACT).encode()).hexdigest()] = 3
                prior_layouts[
                    "progress:" + sha256((key + "semantic-v4.1/3").encode()).hexdigest()
                ] = 6
            neural_primary_key = (
                "progress:" + sha256((self.journal.key + "semantic-v4.3/1").encode()).hexdigest()
            )
            revision = (
                8
                if self.pool.settings.semantic_version == "4.3"
                else 7
                if self.pool.settings.semantic_version == "4.2"
                else 6
                if neural
                else LAYOUT_REVISION
            )
            self.journal.key = {3: legacy, 6: batch, 7: current, 8: neural_primary_key}[revision]
            # A change in the opt-in flag never changes an in-flight job.
            for key, layout in ((legacy, 3), (batch, 6), (current, 7)):
                if key != self.journal.key:
                    prior_layouts[key] = layout
            prior_packets = set()
            for key in self.journal.resume_previous:
                for suffix, layout in (
                    (CONTRACT, 3),
                    ("semantic-v4.1/3", 6),
                    ("semantic-v4.2/1", 7),
                ):
                    previous_key = "progress:" + sha256((key + suffix).encode()).hexdigest()
                    prior_layouts[previous_key] = layout
                    if layout == 7:
                        prior_packets.add(previous_key)
            for key in sorted(self.journal.primary_only):
                if key != self.journal.key:
                    prior_layouts[key] = 7
            # A neural-primary job never trusts a projection from an older
            # publication policy or transfers a previous approval by index.
            if revision == 8:
                prior_layouts = {}
            self.journal.compatible_keys = list(prior_layouts)
        restored = []
        if saved is not None:
            _, _, reviews, _ = provider.checkpoint(request, saved)
            restored = [r.semantic_window for r in reviews.values()]
        if self.pool.settings.semantic_version == "4.3" and any(
            s.v4_revision != 8 for s in restored
        ):
            raise QwenInvalidOutput("Start neural-primary Semantic 4.3 with a new checkpoint")
        if self.v4 and any(s.version != "5" or s.v4_revision < 2 for s in restored):
            raise QwenInvalidOutput("Resume with the original Semantic V4 contract")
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
        if self.v4:
            revision = prior_layouts.get(getattr(self.pool.durable, "key", None), revision)
            if restored and not self.pool.durable:
                revision = restored[0].v4_revision
            if any(s.v4_revision != revision for s in self.states.values()):
                raise QwenInvalidOutput("Mixed Semantic V4 revisions")
            self.v4_revision = revision
            self.pool.compact = revision >= 7
            if revision >= 7:
                self.pool.queue.fast_failover = not self.pool.durable
                ledger_key = getattr(self.pool.durable, "key", None)
                self.legacy_packets = ledger_key in prior_packets
                self.latest_primary = ledger_key in self.journal.latest_primary
                self.previous_schema = (
                    ledger_key in self.journal.primary_only and not self.latest_primary
                )
                self.original_primary = ledger_key in self.journal.original_primary
                self.primary_only = (
                    ledger_key != self.journal.key and ledger_key in self.journal.primary_only
                )
                if self.primary_only:
                    # Keep the original partition and immutable packet identities.
                    # Neither pre-policy projections nor old review votes may bypass revalidation.
                    plan_rows, units = saved_plan
                    saved_plan = (
                        plan_rows,
                        [
                            u
                            for u in units
                            if ("specialty" not in u and u.get("policy") == "context7")
                            or re.fullmatch(
                                r"v42/\d+/\d+/p\d+(?:\.\d+)*(?:/resume)?", u.get("specialty", "")
                            )
                            or u.get("specialty", "").startswith("v42/context7/")
                            or u.get("specialty", "").startswith("v42/context7-primary/")
                        ],
                    )
            if revision >= 4:
                self.budget = ReviewBudget(
                    self.pool.settings.review_max_calls, parent=provider.review_budget
                )
                self.remaining = 0
            began = perf_counter()
            self.records = analyze(self.text, revision)
            self.mapping = identity_plan(self.text, self.records)
            if revision >= 7:
                from genealogy_extraction.semantic_evidence42 import consistency_index

                self.consistent_claims = consistency_index(self.text, self.records, self.mapping)
            self.layout_elapsed = perf_counter() - began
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
        if self.v4 and not saved_plan[0]:
            self.todo = deque(w for w in schedule_records(self) if w not in self.states)
        self.ordered = deque(sorted([*self.todo, *self.states], key=lambda w: w.start))
        self.pending = {}
        self.done = {}
        self.prior_partial = {}
        self.repair_counts = {}
        self.auto_repaired = set()
        self.splits = 0
        self.recovery_children = set()
        self.ledger = Ledger(self, saved_plan) if self.pool.durable else None
        if self.ordered:
            self.lexicon = SourceLexicon.read(self.text)
        if not self.ledger and saved is not None:
            for w in self.ordered:
                state = self.states.get(w)
                if state and state.phase == "completed" and state.pending_issues:
                    prepared = window_grounding(
                        request, state, self.pool.check_cancelled, self.lexicon
                    )
                    self.prior_partial[w] = self.project(w, state, prepared, 0)
                    del self.states[w]
                    self.todo.append(w)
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
        if self.v4:
            if self.v4_revision >= 7:
                from genealogy_extraction.semantic_v42 import extract_batch

                return extract_batch(self, w)
            if self.v4_revision >= 4:
                from genealogy_extraction.semantic_v41 import extract_batch

                return extract_batch(self, w)
            from genealogy_extraction.semantic_v4 import extract_unit

            return extract_unit(self, w)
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
            prompt += "\nПроверь все имена и утверждения по источнику. Верни полный объект."
        failures = []
        identity_errors = []
        try:
            answer = self.pool.complete(
                "",
                None,
                SemanticWireResponse,
                window=[w.start, w.end],
                retries=0,
                wire_messages=[{"role": "user", "content": prompt}],
                repair_invalid=not correcting and w not in self.recovery_children,
                max_output_tokens=None
                if self.pool.config.window_max_chars or self.ledger
                else 512 + len(source) // 4,
            )
            answer, failures, identity_errors = recover_payload(
                answer.model_dump(), source, owned_start=w.start - low
            )
        except QwenContextExceeded:
            return "context_limit"
        except QwenGenerationLimit:
            return "generation_limit"
        except QwenJSONError:
            return "invalid_response"
        except QwenSchemaError as exc:
            recovered = recover_payload(exc.payload, source, owned_start=w.start - low)
            if recovered is None:
                return "invalid_response"
            answer, failures, identity_errors = recovered
        except QwenInvalidOutput:
            return "invalid_output"
        except BudgetExceeded:
            return "window_limit"
        except QwenUnavailable:
            return "unavailable"
        if identity_errors:
            with self.pool.lock:
                traces = [item for item in self.pool.attempts if item["window"] == [w.start, w.end]]
                if traces:
                    traces[-1]["identity_errors"] = [
                        issue.model_dump() for issue in identity_errors
                    ]
        return SemanticWindowState(
            version="4",
            start=w.start,
            end=w.end,
            source_start=low,
            phase="extracted",
            candidates=answer.model_dump(mode="json"),
            schema_errors=failures,
            identity_errors=identity_errors,
        )

    def repair_relations(self, w, state, source):
        # The old table may contain only one participant. Give the model the
        # whole unfinished window again, without a frozen slot/ID namespace.
        prompt = recovery_prompt(state, source)
        try:
            answer = self.pool.complete(
                "",
                None,
                SemanticRecoveryResponse,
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
        except QwenJSONError:
            return "retry_json_error"
        except QwenInvalidOutput:
            return "retry_schema_invalid"
        except BudgetExceeded:
            return "window_limit"
        except QwenUnavailable:
            return "unavailable"
        candidate, counts = merge_recovery(
            self.request, state, source, answer, self.pool.check_cancelled, self.lexicon
        )
        self.repair_counts[w] = counts
        return candidate

    def extracted(self, w, value):
        ok = isinstance(value, SemanticWindowState)
        stage(self.stats, "primary", inputs=1, accepted=int(ok), rejected=int(not ok))
        if ok:
            if (
                not self.v4
                and value.pending_issues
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
            if self.v4 and self.v4_revision >= 8:
                from genealogy_extraction.semantic_v4 import neural_split

                possible_parts = neural_split(self.text, w)
            else:
                possible_parts = repair_partition(self.text, w)
            if (
                not (self.ledger and w in self.ledger.reprocessing)
                and w not in self.recovery_children
                and (parts := possible_parts)
            ):
                self.recovery_children.update(parts)
                self.stats.termination_counts["invalid_response_split"] = (
                    self.stats.termination_counts.get("invalid_response_split", 0) + 1
                )
                self.partition(w, parts)
                return
            value = "invalid_output"

        def context_split():
            if self.v4 and self.v4_revision >= 8:
                from genealogy_extraction.semantic_v4 import neural_split

                return neural_split(self.text, w)
            return w.split(self.text)

        if (
            value in ("context_limit", "generation_limit", "source_size")
            and not (self.ledger and w in self.ledger.reprocessing)
            and (value != "generation_limit" or w not in self.recovery_children)
            and (self.ledger or self.pool.totals["generation_calls"] < self.pool.config.max_calls)
            and (self.ledger or self.splits < self.pool.config.max_calls)
            and (parts := context_split())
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
        if value in {
            "retry_schema_invalid",
            "retry_json_error",
            "retry_no_repair",
            "retry_ungrounded",
            "retry_prior_conflict",
        }:
            local.termination_counts[value] = 1
            value = "invalid_output"
        if value == "invalid_output":
            with self.pool.lock:
                local.semantic_attempts = [
                    trace
                    for trace in self.pool.attempts
                    if trace["window"] == [w.start, w.end] and trace["outcome"] == "invalid_output"
                ]
            local.reason_counts = dict(
                Counter(
                    "invalid_json" if trace["exception"] == "QwenJSONError" else "schema_violation"
                    for trace in local.semantic_attempts
                    if trace.get("exception") in {"QwenJSONError", "QwenSchemaError"}
                )
            )
        output = (
            self.worker.window_review(self.request, w, reason=value, issues=local.reason_counts),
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
                self.request,
                state,
                self.pool.check_cancelled,
                self.lexicon,
                **({"v4_layout": (self.records, self.mapping)} if self.v4 else {}),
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

    def can_correct(self, w, state):
        """One automatic attempt after a durable partial projection.

        A later explicit retry epoch is independently bounded. A conflict
        or a genuinely ambiguous participant cannot be fixed by guessing.
        """
        repairable = {
            "invalid_reference",
            "schema_violation",
            "unknown_participant",
            "incomplete_participants",
        }
        codes = {item["code"] for item in state.pending_issues}
        return (
            not self.v4
            and bool(state.candidates.get("anchors") or "invalid_reference" in codes)
            and w not in self.auto_repaired
            and w not in self.ledger.reprocessing
            and bool(codes & repairable)
            and self.pool.totals["generation_calls"] < self.pool.config.max_calls
            and not self.pool.admission_closed()
        )

    def finish(self, w, output):
        state = output[0].semantic_window
        if state.pending_issues:
            with self.pool.lock:
                output[3].semantic_attempts = [
                    trace
                    for trace in self.pool.attempts
                    if trace["window"] == [w.start, w.end]
                    and (trace["outcome"] == "invalid_output" or trace.get("identity_errors"))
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
                if self.v4:
                    pause = prior[0].semantic_window.v4_pause
                    if pause and not state.v4_pause:
                        metric = f"retry_resumed_{pause}"
                        counts[metric] = counts.get(metric, 0) + 1
                else:
                    repaired = max(
                        0, len(prior[0].semantic_window.pending_issues) - len(state.pending_issues)
                    )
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
                # This is a delivery budget, not a failed extraction. Even
                # the final window must yield before publishing a partial page.
                if self.v4 and state.v4_pause == "window_limit":
                    self.yielding = True
                elif self.can_correct(w, state):
                    self.auto_repaired.add(w)
                    self.prior_partial[w] = self.done.pop(w)
                    self.ordered.append(w)
                    self.todo.append(w)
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
        if self.v4 and self.v4_revision >= 4:
            from genealogy_extraction.semantic_v41 import reconcile_page

            rejected = reconcile_page(
                self.request,
                self.records,
                self.mapping,
                [r.semantic_window for r in reviews.values() if r.semantic_window],
                facts,
            )
            if rejected:
                stats.termination_counts["document_conflict"] = rejected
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
        if self.v4:
            counts = Counter(cpu_layout_seconds=self.layout_elapsed)
            for review in result.reviews:
                if review.semantic_window:
                    counts.update(review.semantic_window.v4_counts)
                    counts["review"] += len(review.semantic_window.v4_review)
            stages = result.diagnostics.semantic_stages
            stages["v4"] = dict(counts)
            if self.v4_revision >= 4:
                stages[
                    {8: "semantic_43", 7: "semantic_42"}.get(self.v4_revision, "semantic_41")
                ] = dict(
                    counts,
                    confirmed=counts["supported"],
                    additional=counts["new_evidence"],
                    rejected=counts["rejected"],
                    uncertain=counts["uncertain"],
                    document_conflict=stats.termination_counts.get("document_conflict", 0),
                    published=len(result.facts),
                )
                version = {8: "4.3", 7: "4.2"}.get(self.v4_revision, "4.1")
                result.limitations.append(f"Semantic {version} / neural batch review")
            stages["cpu_claims"] = dict(
                Counter(
                    name for rec in self.records for name, *_ in [*rec.claims, *rec.constraints]
                )
            )
            stages["published"] = dict(Counter(f.predicate for f in result.facts))
            stages["model_claims"].update(
                inputs=counts["considered"],
                supported=counts["supported"],
                new=counts["new_evidence"],
                rejected=counts["rejected"],
                duplicate=counts["duplicate"],
                already_proven=counts["already_proven"],
                selected=counts["selected"],
                corrected=counts["repaired"],
                mismatched=counts["hint_mismatch"],
            )
            if self.v4_revision >= 3:
                # The four rejection reasons are disjoint. Hints, missing
                # assertions and bracket normalization are separate diagnostics.
                stages["model_claims"].update(
                    invalid_reference=counts["reference"],
                    invalid_shape=counts["shape"],
                    empty_event=counts["empty_event"],
                    unsupported=counts["unsupported"],
                    unwrapped_references=counts["unwrapped_ref"],
                    omitted=counts["omitted"],
                )
            stages["document_identity"]["merged"] = len(self.mapping) - len(
                set(self.mapping.values())
            )
            stages["coverage"].update(
                submitted_chars=counts["submitted_chars"],
                verified_chars=sum(
                    r.semantic_window.end - r.semantic_window.start
                    for r in result.reviews
                    if r.semantic_window
                    and r.status == "completed"
                    and not r.semantic_window.v4_review
                ),
                needs_review=counts["review"],
            )
            if self.v4_revision >= 7:
                # Job completion measures work, not the absence of evidentiary gaps.
                stages["coverage"].update(
                    completed_windows=sum(r.status == "completed" for r in result.reviews),
                    verified_windows=sum(
                        r.status == "completed"
                        and r.semantic_window is not None
                        and not r.semantic_window.v4_review
                        for r in result.reviews
                    ),
                    unresolved_windows=sum(
                        bool(r.semantic_window and r.semantic_window.v4_review)
                        for r in result.reviews
                    ),
                )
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
