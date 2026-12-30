"""Bounded model calls for a single page sharing the installation-wide admission queue."""

import time
from collections import Counter
from hashlib import sha256
from math import isfinite
from threading import Event, Lock

from genealogy_extraction.qwen import (
    GenerationUncertain,
    QwenClient,
    QwenContextExceeded,
    QwenGenerationLimit,
    QwenInvalidOutput,
    QwenJSONError,
    QwenSchemaError,
    QwenSettings,
    QwenUnavailable,
)
from genealogy_extraction.review_runtime import ReviewLimitReached
from genealogy_extraction.semantic_queue import Admission, Store
from genealogy_extraction.semantic_wire import has_rows

ADDITIVE = {
    "generation_calls",
    "token_reservation",
    "generation_seconds",
    "preflight_seconds",
    "tokenization_seconds",
    "parse_seconds",
    "validation_seconds",
    "prompt_tokens",
    "completion_tokens",
    "metadata_hits",
    "tokenization_hits",
}


def aggregate(counter, event):
    for key, value in event.items():
        if type(value) not in (float, int) or not isfinite(value) or value < 0:
            continue
        if key in ADDITIVE:
            counter[key] += value
        elif key in ("context_limit", "preflight_tokens"):
            counter[key] = value
            if key == "preflight_tokens":
                counter["peak_preflight_tokens"] = max(value, counter["peak_preflight_tokens"])


def end_stage(trace, now):
    if "since" in trace:
        trace["durations"][trace["stage"]] = now - trace.pop("since")


class BudgetExceeded(QwenUnavailable):
    pass


class PoolClient:
    compact = False

    def __init__(self, provider):
        original = provider.client
        self.settings = original.settings
        self.config = self.settings.semantic_pool
        raw = getattr(original, "client", original)
        self.transport = raw.transport
        self.start = time.perf_counter()
        self.stopped = Event()
        self.cancel = provider.check_cancelled
        self.lock = Lock()
        self.durable = getattr(provider, "semantic_store", None)
        self.store = self.durable or Store(self.config)
        self.deadline = (
            min(self.config.deadline_seconds, self.durable.seconds_left())
            if self.durable
            else self.config.deadline_seconds
        )
        self.queue = Admission(self.config, self.store, self.transport, self.check_cancelled)
        self.totals = Counter()
        self.metrics = {key: Counter() for key in self.queue.profiles}
        self.active = self.peak = 0
        self.served = set()
        self.generating = 0
        self.max_generating = 0
        self.metadata = {}
        self.prompt_counts = {}
        self.attempts = []
        self.inflight = {}
        self.waiting = {}
        self.wait_seconds = 0.0
        self.submitted = {}
        self.document = ""

    def admission_closed(self):
        # Leave space for source verification and committed checkpoints. Do
        # not interrupt a request merely because admission has closed.
        return time.perf_counter() - self.start >= 0.9 * self.deadline

    def check_cancelled(self):
        self.cancel()
        if self.stopped.is_set() or time.perf_counter() - self.start >= self.deadline:
            raise TimeoutError("Semantic page interrupted")

    def complete(self, *args, **kwargs):
        return self.call("extract", args, kwargs)

    def complete_review(self, *args, **kwargs):
        return self.call("review", args, kwargs)

    def call(self, role, args, kwargs):
        unit_start = time.perf_counter()

        def check_unit():
            self.check_cancelled()
            if time.perf_counter() - unit_start >= self.config.unit_seconds:
                raise TimeoutError("Semantic unit interrupted")

        previous = set()
        callback = kwargs.pop("telemetry", None)
        node_timer = kwargs.pop("node_timer", None)
        repair_invalid = kwargs.pop("repair_invalid", True)
        window = kwargs.pop("window", None)
        operation = sha256(
            repr((self.document, role, window, args, kwargs.get("wire_messages"))).encode()
        ).hexdigest()
        last = reason = None
        submitted_before = False
        repair_error = None
        # Charge the parent Reviewer only after the combined page budget admits
        # this physical generation. Keep the client's review-mode preflight.
        reserve = kwargs.get("reserve")
        if reserve:
            kwargs["reserve"] = lambda: None
        if role == "extract":
            kwargs["retries"] = 0
        for attempt in range(self.config.retries + 1):
            self.check_cancelled()
            if attempt:
                # Do not wait for cooldown/probe when we cannot send again.
                with self.lock:
                    if (
                        self.totals["generation_calls"] >= self.config.max_calls
                        or self.totals["token_reservation"] >= self.config.max_tokens
                    ):
                        if repair_error is not None:
                            raise repair_error
                        raise BudgetExceeded("Semantic generation budget exhausted")
                previous.add(last)
                if len(previous) == len(self.metrics):
                    previous = {last}
            waiter = object()
            with self.lock:
                queued = self.waiting[waiter] = time.perf_counter()
            try:
                host, ticket = self.queue.acquire(role, previous, operation, check_unit=check_unit)
            finally:
                with self.lock:
                    self.wait_seconds += time.perf_counter() - self.waiting.pop(waiter)
            profile = self.queue.profiles[host]
            started = time.perf_counter()
            metrics = self.metrics[host]
            failed = uncertain = sent = False
            trace = dict(
                endpoint="endpoint_" + str(list(self.metrics).index(host)),
                role=role,
                window=window,
                attempt=attempt + 1,
                retry_reason=reason,
                stage="admission",
                durations={},
                generation="not_started",
                outcome="interrupted",
            )
            with self.lock:
                self.inflight[host] = (started, role, window, attempt + 1)
                metrics["wait_seconds"] += started - queued
                metrics[role + "_tasks"] += 1
                metrics["switches"] += int(last is not None and host != last)
                last = host
                self.active += 1
                self.peak = max(self.peak, self.active)

            def observe(
                event, host=host, ticket=ticket, metrics=metrics, profile=profile, trace=trace
            ):
                nonlocal sent, submitted_before
                if "preflight_seconds" in event:
                    trace["preflight_seconds"] = event["preflight_seconds"]
                path = event.get("path") or event.get("metadata_path")
                if path or "preflight_tokens" in event or "generation_seconds" in event:
                    now = time.perf_counter()
                    end_stage(trace, now)
                    if path:
                        trace.update(stage=path, since=now)
                        trace.pop("http_status", None)
                if "http_status" in event:
                    trace["http_status"] = event["http_status"]
                    trace.setdefault("statuses", {})[trace["stage"]] = event["http_status"]
                if event.get("response_complete"):
                    trace["response_complete"] = True
                if "transport_error" in event:
                    trace["exception"] = event["transport_error"]
                for key, name in (
                    ("parse_seconds", "parsing"),
                    ("validation_seconds", "schema_validation"),
                ):
                    if key in event:
                        trace["stage"] = name
                        trace["durations"][name] = event[key]
                if event.get("generation_calls"):
                    check_unit()
                    self.queue.fence(host, ticket)
                with self.lock:
                    if event.get("generation_calls"):
                        if (
                            self.totals["generation_calls"] >= self.config.max_calls
                            or self.totals["token_reservation"] + event["token_reservation"]
                            > self.config.max_tokens
                        ):
                            raise BudgetExceeded("Semantic generation budget exhausted")
                        if self.durable:
                            self.durable.reserve(event["token_reservation"], role)
                        if reserve:
                            reserve()
                        metrics[role + "_calls"] += 1
                        metrics["retries"] += int(submitted_before)
                        submitted_before = True
                        if window:
                            metrics["source_chars"] += window[1] - window[0]
                        sent = True
                        self.submitted[host] = time.perf_counter()
                        trace["generation"] = "submitted"
                        self.generating += 1
                        self.max_generating = max(self.max_generating, self.generating)
                    if "generation_seconds" in event:
                        self.submitted.pop(host, None)
                        self.generating -= 1
                        trace["generation"] = (
                            "returned" if trace.get("http_status") == 200 else "failed"
                        )
                    aggregate(self.totals, event)
                    aggregate(metrics, event)
                    if event.get("served_model") == profile.model:
                        self.served.add(profile.model)
                if callback:
                    callback(event)
                if node_timer and "generation_seconds" in event:
                    node_timer(trace["endpoint"], event["generation_seconds"])

            try:
                values = profile.model_dump()
                values["timeout_seconds"] = min(
                    min(profile.timeout_seconds, 60) if self.compact else profile.timeout_seconds,
                    max(0.01, self.deadline - (started - self.start)),
                    max(0.01, self.config.unit_seconds - (started - unit_start)),
                )
                client = QwenClient(
                    QwenSettings(
                        **values,
                        retries=0,
                        raw_response_directory=self.settings.raw_response_directory,
                        raw_response_ttl_seconds=self.settings.raw_response_ttl_seconds,
                    ),
                    transport=self.transport,
                    telemetry=observe,
                )
                client.drain_generation = True
                client.compact = self.compact
                if self.durable:
                    # Never probe a revoked ticket while its request could
                    # still be written after the probe. Fence at the wire.
                    def generation_trace(event, info, host=host, ticket=ticket):
                        if event.endswith(".send_request_headers.started"):
                            check_unit()
                            self.queue.fence(host, ticket, writing=True)
                        elif (
                            event.endswith(".receive_response_headers.complete")
                            and info["return_value"][1] == 200
                        ):
                            self.queue.received(host, ticket)

                    client.generation_trace = generation_trace
                ttl = self.config.metadata_ttl_seconds or (30 if self.compact else 0)
                if ttl:
                    client.metadata_cache = self.metadata, ttl
                    client.prompt_cache = (
                        self.prompt_counts,
                        ttl,
                        profile.model_dump_json().encode(),
                    )
                invoke = client.complete_review if role == "review" else client.complete
                result = invoke(*args, **kwargs, telemetry=None, cancelled=check_unit)
                self.check_cancelled()
                trace["outcome"] = "success"
                return result
            except ReviewLimitReached:
                trace["outcome"] = "review_limit"
                if attempt:
                    raise QwenUnavailable("Retry needs additional review budget") from None
                raise
            except BudgetExceeded:
                trace["outcome"] = "window_limit"
                with self.lock:
                    metrics["budget_rejections"] += 1
                if repair_error is not None:
                    raise repair_error from None
                raise
            except TimeoutError:
                trace["outcome"] = "timeout"
                uncertain = sent and not trace.get("response_complete")
                failed = uncertain
                raise
            except QwenUnavailable as exc:
                failed = True
                uncertain = isinstance(exc, GenerationUncertain)
                trace.setdefault("exception", type(exc).__name__)
                reason = trace["outcome"] = "uncertain" if uncertain else "unavailable"
                self.metadata.pop(profile.url, None)
                self.prompt_counts.pop(profile.url, None)
                if attempt == self.config.retries or (self.compact and uncertain):
                    raise
            except (QwenInvalidOutput, QwenContextExceeded) as exc:
                trace.setdefault("exception", type(exc).__name__)
                if isinstance(exc, QwenSchemaError):
                    trace["schema_errors"] = list(exc.violations)
                reason = trace["outcome"] = (
                    "context_limit"
                    if isinstance(exc, QwenContextExceeded)
                    else "generation_limit"
                    if isinstance(exc, QwenGenerationLimit)
                    else "invalid_output"
                )
                with self.lock:
                    metrics["rejected"] += 1
                if role == "extract" and isinstance(exc, QwenSchemaError):
                    if has_rows(exc.payload):
                        # The scheduler can ground this response. Replacing it with
                        # another model answer could discard independent valid facts.
                        raise
                if repair_error is not None and isinstance(exc, QwenContextExceeded):
                    raise repair_error from None
                if (
                    role != "extract"
                    or reason != "invalid_output"
                    or not isinstance(exc, (QwenJSONError, QwenSchemaError))
                    or not sent
                    or not trace.get("response_complete")
                    or attempt
                    or not self.config.retries
                    or not repair_invalid
                    or not kwargs.get("wire_messages")
                ):
                    raise
                # Retry once with a different instruction. Never echo the
                # invalid response, model-provided keys or source values.
                repair_error = exc
                *prefix, last_message = kwargs["wire_messages"]
                guidance = (
                    "Верни ровно один полный JSON-объект без Markdown."
                    if isinstance(exc, QwenJSONError)
                    else "Проверь схему перед ответом. Используй все четыре массива нужной длины строк. "
                    "В связях используй полные имена из people, без числовых ID. "
                    "Используй null для неизвестных дат. Не добавляй неподтверждённые связи."
                )
                kwargs["wire_messages"] = [
                    *prefix,
                    dict(last_message, content=last_message["content"].rstrip() + "\n" + guidance),
                ]
            except BaseException:
                # Unknown client/transport failure after submission must never
                # mark an unconfirmed physical slot clean.
                failed = uncertain = sent and not trace.get("response_complete")
                raise
            finally:
                end_stage(trace, time.perf_counter())
                if uncertain:
                    trace["generation"] = "uncertain"
                with self.lock:
                    duration = time.perf_counter() - started
                    del self.inflight[host]
                    trace["seconds"] = duration
                    if "preflight_seconds" not in trace and trace["durations"]:
                        trace["preflight_seconds"] = duration
                        metrics["preflight_seconds"] += duration
                        self.totals["preflight_seconds"] += duration
                    metrics["execution_seconds"] += duration
                    metrics[role + "_seconds"] += duration
                    metrics["errors"] += int(failed)
                    metrics["uncertain"] += int(uncertain)
                    self.active -= 1
                if trace["outcome"] != "success" and not self.compact:
                    self.prompt_counts.pop(profile.url, None)
                if failed:
                    self.metadata.pop(profile.url, None)
                    self.prompt_counts.pop(profile.url, None)
                owned = self.queue.release(
                    host, ticket, failed, uncertain, verified=trace["outcome"] == "success"
                )
                if not owned:
                    trace["outcome"] = "ownership_lost"
                    if sent:
                        trace["generation"] = "untrusted"
                with self.lock:
                    self.attempts.append(trace)
                if not owned:
                    raise QwenUnavailable("Lost endpoint ownership")

    def report(self, diagnostics):
        states = self.queue.status()
        with self.lock:
            now = time.perf_counter()
            elapsed = max(now - self.start, 1e-9)
            metrics = {host: m.copy() for host, m in self.metrics.items()}
            diagnostics.semantic_attempts = self.attempts.copy()
            for host, (started, role, window, number) in self.inflight.items():
                metrics[host]["execution_seconds"] += now - started
                metrics[host][role + "_seconds"] += now - started
                diagnostics.semantic_attempts.append(
                    dict(
                        endpoint="endpoint_" + str(list(metrics).index(host)),
                        role=role,
                        window=window,
                        attempt=number,
                        outcome="in_progress",
                        seconds=now - started,
                    )
                )
            busy = sum(m["execution_seconds"] for m in metrics.values())
            diagnostics.semantic_stages["scheduler"] = dict(
                instances=len(self.metrics),
                peak_parallelism=self.max_generating,
                peak_allocated=self.peak,
                utilization=busy / (len(self.metrics) * elapsed),
                execution_seconds=busy,
                wait_seconds=self.wait_seconds + sum(now - t for t in self.waiting.values()),
                generation_seconds=self.totals["generation_seconds"]
                + sum(now - t for t in self.submitted.values()),
                preflight_seconds=self.totals["preflight_seconds"],
                seconds=elapsed,
                reserved_tokens=self.totals["token_reservation"],
            )
            diagnostics.semantic_stages.setdefault("primary", {})["seconds"] = sum(
                m["execution_seconds"] - m["review_seconds"] for m in metrics.values()
            )
            for step in ("parse", "validation"):
                diagnostics.semantic_stages[step] = dict(seconds=self.totals[step + "_seconds"])
            for index, (host, m) in enumerate(metrics.items()):
                diagnostics.semantic_stages[f"endpoint_{index}"] = dict(
                    m,
                    **states[host],
                    utilization=m["execution_seconds"] / elapsed,
                    **(
                        {
                            "output_tokens_per_second": m["completion_tokens"]
                            / m["generation_seconds"]
                            if m["generation_seconds"]
                            else 0
                        }
                        if self.compact
                        else {}
                    ),
                )
            return self.totals.copy(), self.served.copy()
