"""Bounded review calls and an ephemeral, source-versioned cache for one provider client."""

import copy
import hashlib
import json
import re
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass, field
from math import ceil
from threading import Lock
from time import monotonic

REVIEW_VERSION = "nlp-02-v1"
PRIORITIES = {
    "rejected_evidence": 100,
    "chronology_conflict": 95,
    "relationship_conflict": 95,
    "conflicting_values": 90,
    "inconsistent_name_component": 90,
    "suspicious_person": 85,
    "ocr_uncertain": 80,
    "missing_person": 75,
    "low_confidence": 70,
    "incomplete_name": 60,
    "missing_information": 50,
    "source_uncertainty": 40,
}


class ReviewLimitReached(RuntimeError):
    pass


@dataclass
class ReviewBudget:
    limit: int
    used: int = 0
    unavailable: bool = False
    parent: object = None
    lock: object = field(default_factory=Lock, repr=False, compare=False)

    def __post_init__(self):
        if (
            type(self.limit) is not int
            or type(self.used) is not int
            or not 0 <= self.used <= self.limit
        ):
            raise ValueError("Review budget requires nonnegative integer limits and usage")

    @property
    def remaining(self):
        own = self.limit - self.used
        return own if self.parent is None else min(own, self.parent.remaining)

    @property
    def exhausted(self):
        return self.used >= self.limit or (self.parent is not None and self.parent.exhausted)

    @property
    def circuit_open(self):
        return self.unavailable or (self.parent is not None and self.parent.circuit_open)

    @property
    def disabled(self):
        return self.limit == 0 or (self.parent is not None and self.parent.disabled)

    def stop(self):
        self.unavailable = True
        if self.parent is not None:
            self.parent.stop()

    def reserve(self):
        # Called immediately before each physical completion attempt, including retries.
        with self.lock:
            if self.used >= self.limit or self.circuit_open:
                raise ReviewLimitReached()
            if self.parent is not None:
                self.parent.reserve()
            self.used += 1


class ReviewCache:
    def __init__(self, capacity=128, ttl=900):
        self.capacity, self.ttl = capacity, ttl
        self.entries = OrderedDict()
        self.lock = Lock()
        # Fixed stripes also prevent concurrent identical cache misses without a growing lock map.
        self.stripes = [Lock() for _ in range(8)]

    @contextmanager
    def scope(self, key):
        with self.stripes[int(key[:8], 16) % len(self.stripes)]:
            yield

    def get(self, key):
        with self.lock:
            item = self.entries.pop(key, None)
            if item is None:
                return None
            created, value = item
            if monotonic() - created >= self.ttl:
                return None
            self.entries[key] = item
            return copy.deepcopy(value)

    def clear(self):
        with self.lock:
            self.entries.clear()

    def put(self, key, value):
        if not self.capacity:
            return
        with self.lock:
            self.entries.pop(key, None)
            self.entries[key] = (monotonic(), copy.deepcopy(value))
            while len(self.entries) > self.capacity:
                self.entries.popitem(last=False)


def request_key(request):
    return hashlib.sha256(
        json.dumps(request.model_dump(mode="json"), sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def review_key(
    request, unit, first, instruction, settings, request_fingerprint=None, response_schema=None
):
    # No text is used as a log key or a filename. Source and model changes invalidate reuse.
    data = {
        "version": REVIEW_VERSION,
        "schema": response_schema,
        "request": request_fingerprint or request_key(request),
        "ranges": unit.ranges,
        "part": {
            "kind": unit.part.kind,
            "issues": sorted(unit.part.issues),
            "headers": [(h.start, h.end) for h in unit.part.headers],
        }
        if unit.part
        else None,
        "first": {
            "mentions": [(m.model_dump(), s.model_dump()) for m, s in first.mentions.values()],
            "facts": [(f.model_dump(), s.model_dump()) for f, s in first.facts.values()],
            "issues": first.issues,
        },
        "instruction": instruction,
        "settings": settings.model_dump(mode="json")
        if hasattr(settings, "model_dump")
        else vars(settings),
    }
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def review_weights(requests):
    """A prior for allocating the job cap before actual verified findings are known."""
    cue = re.compile(
        r"\b(?:родил\w+|отец|мать|сын|дочь|брак\w*|поженились|урожденная|фамили\w+)\b|[?�]",
        re.I,
    )
    return [
        max(1, ceil(len(request.text) / 1500)) + min(20, len(cue.findall(request.text)))
        for request in requests
    ]


def page_budget(shared, weight, remaining_weight):
    """Unused reservations stay available to later pages, including after a cache hit."""
    if shared.exhausted:
        return shared
    return ReviewBudget(ceil(shared.remaining * weight / remaining_weight), parent=shared)
