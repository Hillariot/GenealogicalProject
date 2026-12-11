"""A bounded document session layered over page publication, never a global NLP session."""

from copy import deepcopy
from dataclasses import dataclass, field
from threading import Event

from genealogy_extraction import ExtractionResult
from genealogy_extraction.compatibility import processing_fingerprint
from genealogy_extraction.hybrid.hybrid_reuse import HybridReuseSettings, digest

from genealogy_api.services.nlp_cache import ManagedNLPCache


def verified_memory(result):
    return [
        *({"category": "people", "value": m.original_text} for m in result.mentions),
        *(
            {"category": f.predicate, "value": f.value.original or f.value.value}
            for f in result.facts
            if f.value.original or f.value.value
        ),
    ]


@dataclass
class PageReuse:
    requests: tuple
    user_id: str
    config: HybridReuseSettings
    buffer: object
    memory: list
    cancelled: Event = field(default_factory=Event)


class DocumentReuse:
    def __init__(self, context, settings, requests):
        self.context, self.settings = context, settings
        self.enabled = bool(
            context.reuse_user_id
            and settings.nlp_extraction_mode == "hybrid"
            and (settings.nlp_hybrid_cache_enabled or settings.nlp_hybrid_memory_enabled)
        )
        self.requests = tuple(r.model_copy(deep=True) for r in requests) if self.enabled else ()
        self.cache = ManagedNLPCache(context.results) if self.enabled else None
        self.snapshot_id = (
            digest(
                {
                    "requests": [r.model_dump(mode="json") for r in self.requests],
                    "user": context.reuse_user_id,
                    "processing": processing_fingerprint(settings),
                }
            )
            if self.enabled
            else ""
        )
        self.memory = []

    async def page(self):
        if not self.enabled:
            return None
        buffer = await self.cache.snapshot(self.context, self.snapshot_id)
        if not buffer.authorized:
            self.memory.clear()
            return None
        if not self.settings.nlp_hybrid_cache_enabled:
            buffer.entries.clear()
        config = HybridReuseSettings(
            cache_enabled=self.settings.nlp_hybrid_cache_enabled,
            memory_enabled=self.settings.nlp_hybrid_memory_enabled,
            # Used only by the standalone validator; Backend always supplies DB buffer storage.
            cache_root=self.settings.result_storage_root,
            model_revision=self.settings.nlp_model_revision,
            max_memory_items=self.settings.hybrid_max_memory_items,
            max_memory_chars=self.settings.hybrid_max_memory_chars,
        )
        return PageReuse(
            self.requests, self.context.reuse_user_id, config, buffer, deepcopy(self.memory)
        )

    def remember(self, result):
        if not self.enabled or not self.settings.nlp_hybrid_memory_enabled:
            return
        result = ExtractionResult.model_validate(result.model_dump(mode="json"))
        if result.request not in self.requests:
            raise ValueError("Memory input differs from the frozen document snapshot")
        self.memory.extend(verified_memory(result))
        self.memory = self.memory[-self.settings.hybrid_max_memory_items :]

    async def commit(self, page):
        if page is not None and self.settings.nlp_hybrid_cache_enabled:
            await self.cache.commit(self.context, self.snapshot_id, page.buffer, page.cancelled)

    def clear(self):
        self.memory.clear()
        self.requests = ()


def extract_reusing(provider, request, page):
    provider.reuse = page.config
    provider.cache_storage = page.buffer
    with provider._reuse_context(page.requests, page.user_id):
        session = provider._reuse_session
        session.memory = deepcopy(page.memory)
        return provider.extract(request, user_id=page.user_id)
