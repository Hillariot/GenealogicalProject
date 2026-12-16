"""Bounded model calls for a single page sharing the installation-wide admission queue."""

import time
from collections import Counter
from math import isfinite
from threading import Event, Lock

from genealogy_extraction.qwen import (
    GenerationUncertain,
    QwenClient,
    QwenContextExceeded,
    QwenInvalidOutput,
    QwenSettings,
    QwenUnavailable,
)
from genealogy_extraction.review_runtime import ReviewLimitReached
from genealogy_extraction.semantic_queue import Admission, Store


class BudgetExceeded(QwenUnavailable):
    pass


class PoolClient:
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
        self.store = Store(self.config)
        self.queue = Admission(self.config, self.store, self.transport, self.check_cancelled)
        self.totals = Counter()
        self.metrics = {key: Counter() for key in self.queue.profiles}
        self.active = self.peak = 0
        self.served = set()
        self.generating = 0
        self.max_generating = 0

    def check_cancelled(self):
        self.cancel()
        if (
            self.stopped.is_set()
            or time.perf_counter() - self.start >= self.config.deadline_seconds
        ):
            raise TimeoutError("Semantic page interrupted")

    def complete(self, *args, **kwargs):
        return self.call("extract", args, kwargs)

    def complete_review(self, *args, **kwargs):
        return self.call("review", args, kwargs)

    def call(self, role, args, kwargs):
        previous = set()
        callback = kwargs.pop("telemetry", None)
        # Charge the parent Reviewer only after the combined page budget admits
        # this physical generation. Keep the client's review-mode preflight.
        reserve = kwargs.get("reserve")
        if reserve:
            kwargs["reserve"] = lambda: None
        if role == "extract":
            kwargs["retries"] = 0
        for attempt in range(self.config.retries + 1):
            self.check_cancelled()
            queued = time.perf_counter()
            host, ticket = self.queue.acquire(role, previous)
            profile = self.queue.profiles[host]
            started = time.perf_counter()
            metrics = self.metrics[host]
            failed = uncertain = sent = False
            with self.lock:
                metrics["wait_seconds"] += started - queued
                metrics[role + "_tasks"] += 1
                metrics["retries"] += int(attempt > 0)
                metrics["switches"] += int(bool(previous) and host not in previous)
                self.active += 1
                self.peak = max(self.peak, self.active)

            def observe(event, host=host, ticket=ticket, metrics=metrics, profile=profile):
                nonlocal sent
                if event.get("generation_calls"):
                    self.check_cancelled()
                    self.queue.fence(host, ticket)
                with self.lock:
                    if event.get("generation_calls"):
                        if (
                            self.totals["generation_calls"] >= self.config.max_calls
                            or self.totals["token_reservation"] + event["token_reservation"]
                            > self.config.max_tokens
                        ):
                            raise BudgetExceeded("Semantic generation budget exhausted")
                        if reserve:
                            reserve()
                        metrics[role + "_calls"] += 1
                        sent = True
                        self.generating += 1
                        self.max_generating = max(self.max_generating, self.generating)
                    if "generation_seconds" in event:
                        self.generating -= 1
                    for key, value in event.items():
                        if type(value) in (float, int) and isfinite(value) and value >= 0:
                            self.totals[key] += value
                            metrics[key] += value
                    if event.get("served_model") == profile.model:
                        self.served.add(profile.model)
                if callback:
                    callback(event)

            try:
                values = profile.model_dump()
                values["timeout_seconds"] = min(
                    profile.timeout_seconds,
                    max(0.01, self.config.deadline_seconds - (started - self.start)),
                )
                client = QwenClient(
                    QwenSettings(**values, retries=0), transport=self.transport, telemetry=observe
                )
                invoke = client.complete_review if role == "review" else client.complete
                result = invoke(*args, **kwargs, telemetry=None, cancelled=self.check_cancelled)
                self.check_cancelled()
                return result
            except ReviewLimitReached:
                if attempt:
                    raise QwenUnavailable("Retry needs additional review budget") from None
                raise
            except BudgetExceeded:
                with self.lock:
                    metrics["budget_rejections"] += 1
                raise
            except TimeoutError:
                failed = True
                uncertain = sent
                raise
            except QwenUnavailable as exc:
                failed = True
                uncertain = isinstance(exc, GenerationUncertain)
                previous.add(host)
                if attempt == self.config.retries:
                    raise
            except (QwenInvalidOutput, QwenContextExceeded):
                with self.lock:
                    metrics["rejected"] += 1
                raise
            finally:
                with self.lock:
                    duration = time.perf_counter() - started
                    metrics["execution_seconds"] += duration
                    metrics[role + "_seconds"] += duration
                    metrics["errors"] += int(failed)
                    metrics["uncertain"] += int(uncertain)
                    self.active -= 1
                owned = self.queue.release(host, ticket, failed, uncertain)
                if not owned:
                    raise QwenUnavailable("Lost endpoint ownership")

    def report(self, diagnostics):
        states = self.queue.status()
        elapsed = max(time.perf_counter() - self.start, 1e-9)
        with self.lock:
            busy = sum(m["execution_seconds"] for m in self.metrics.values())
            diagnostics.semantic_stages["scheduler"] = dict(
                instances=len(self.metrics),
                peak_parallelism=self.max_generating,
                peak_allocated=self.peak,
                utilization=busy / (len(self.metrics) * elapsed),
                seconds=elapsed,
                reserved_tokens=self.totals["token_reservation"],
            )
            diagnostics.semantic_stages.setdefault("primary", {})["seconds"] = sum(
                m["execution_seconds"] - m["review_seconds"] for m in self.metrics.values()
            )
            for step in ("parse", "validation"):
                diagnostics.semantic_stages[step] = dict(seconds=self.totals[step + "_seconds"])
            for index, (host, m) in enumerate(self.metrics.items()):
                diagnostics.semantic_stages[f"endpoint_{index}"] = dict(
                    m, **states[host], utilization=m["execution_seconds"] / elapsed
                )
            return self.totals.copy(), self.served.copy()
