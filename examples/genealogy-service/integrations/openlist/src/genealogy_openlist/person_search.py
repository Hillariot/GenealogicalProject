"""Bounded retrieval hypotheses over B-04.2, with no identity decision or page parsing."""

import asyncio
import re
from collections import deque
from itertools import zip_longest

from genealogy_matching.names import RussianNameNormalizer, normalize_text
from genealogy_search.combined import date_interval
from genealogy_search.models import SearchQuery
from pydantic import ValidationError

from .contracts import OpenListAdapter, OpenListAdapterError
from .models import OpenListError, OpenListSearchRequest, OpenListSearchResult
from .person_models import (
    NormalizedDate,
    NormalizedPlace,
    PersonPlaceCriterion,
    PersonSearchCandidate,
    PersonSearchConfig,
    PersonSearchPlan,
    PersonSearchProbe,
    PersonSearchRequest,
    PersonSearchResult,
)

COMPONENTS = ("surname", "given_name", "patronymic")


def _fail(code, message, **details):
    return OpenListAdapterError(OpenListError(code=code, message=message, **details))


def _terms(value):
    # Serialize literal word tokens, not MediaWiki operators. Keep source letters
    # (including historical/yo spellings); C-01 owns orthographic normalization.
    return " ".join(re.findall(r"[^\W_]+", value or "")).casefold()


def _informative(value):
    return value and any(sum(c.isalpha() for c in token) >= 2 for token in value.split())


class OpenListPersonSearch:
    def __init__(self, provider: OpenListAdapter, config: PersonSearchConfig | None = None):
        self.provider = provider
        self.config = PersonSearchConfig.model_validate(
            (config or PersonSearchConfig()).model_dump()
        )

    def plan(self, request: PersonSearchRequest) -> PersonSearchPlan:
        request = PersonSearchRequest.model_validate(request.model_dump())
        query = request.criteria
        normalizer = RussianNameNormalizer()
        names = {
            role: normalizer.normalize(getattr(query, role), component=role)
            for role in COMPONENTS
            if getattr(query, role)
        }
        if not names and query.text:
            # Do not guess which unlabelled token is a surname or patronymic.
            names["full"] = normalizer.normalize(query.text)
        places = [
            NormalizedPlace(criterion=p, normalized=normalize_text(p.value)) for p in request.places
        ]
        if query.place:
            places.insert(
                0,
                NormalizedPlace(
                    criterion=PersonPlaceCriterion(semantic="unspecified", value=query.place),
                    normalized=normalize_text(query.place),
                ),
            )
        dates = tuple(
            NormalizedDate(
                criterion=d, interval=date_interval(d.date, self.config.approximate_years)
            )
            for d in query.dates
        )
        characteristics = tuple(normalize_text(c.text) for c in request.characteristics)
        hints = [p.normalized.key for p in places]
        hints.extend(c.key for c in characteristics)
        if names and "full" not in names and query.text:
            hints.append(normalize_text(query.text).key)
        for item in dates:
            # Retrieval hints only: never enumerate an interval or treat it as exact.
            interval = date_interval(item.criterion.date, 0)
            if interval:
                hints.extend(str(year) for year in dict.fromkeys((interval[0][0], interval[1][0])))
        pending = ["name"] if names or query.alternative_spellings else []
        pending.extend(f"dates[{i}]:{d.semantic}" for i, d in enumerate(query.dates))
        pending.extend(f"places[{i}]:{p.criterion.semantic}" for i, p in enumerate(places))
        pending.extend(f"characteristics[{i}]" for i in range(len(characteristics)))
        if names and "full" not in names and query.text:
            pending.append("text")
        if query.relatives:
            pending.append("relatives")

        alternatives = []
        anchor = _terms(" ".join(n.key for n in names.values() if n.key))
        if names:
            original = " ".join(" ".join((n.original or "").split()) for n in names.values())
            alternatives.append((original, "Source name spelling preserved"))
        for spelling in query.alternative_spellings:
            normalized = normalizer.normalize(spelling)
            alternatives.extend(
                (
                    (spelling, "User-supplied full alternative spelling"),
                    (normalized.key, "C-01 normalization of user-supplied alternative"),
                )
            )
        # Replace one explicit component at a time, never a Cartesian product.
        for role, normalized in names.items():
            for variant in normalized.variants:
                text = " ".join(
                    variant.value if key == role else value.key or ""
                    for key, value in names.items()
                )
                alternatives.append((text, f"C-01 {variant.kind}: {variant.explanation}"))
        if not _informative(anchor):
            # Alternative names may be the only known name.
            if query.alternative_spellings:
                anchor = _terms(normalize_text(query.alternative_spellings[0]).key)
            else:
                # Context-only retrieval is bounded too; dates alone are insufficient.
                anchor = next((_terms(v) for v in hints if _informative(_terms(v))), None)
            if not _informative(anchor):
                raise _fail(
                    "unsupported_query", "Provide an informative name, place or characteristic"
                )

        baseline = PersonSearchProbe(text=anchor, basis="C-01 normalized retrieval anchor")
        seen = {anchor.casefold()}
        spelling_probes = []
        for value, basis in alternatives:
            value = _terms(value)
            if _informative(value) and value.casefold() not in seen:
                seen.add(value.casefold())
                spelling_probes.append(PersonSearchProbe(text=value, basis=basis))
        context_probes = []
        for hint in hints:
            hint = _terms(hint)
            if hint and hint.casefold() != anchor.casefold():
                text = f"{anchor} {hint}"
                if text.casefold() not in seen:
                    seen.add(text.casefold())
                    context_probes.append(
                        PersonSearchProbe(
                            text=text,
                            basis="Optional context hint; semantic content check is pending",
                        )
                    )
        # Give both spelling and context a share of the bounded plan.
        choices = [baseline]
        for context, spelling in zip_longest(context_probes, spelling_probes):
            choices.extend(probe for probe in (context, spelling) if probe is not None)
        limitations = ["Candidates are unverified; semantic criteria require page-content review"]
        if any(item.interval is None for item in dates):
            limitations.append(
                "Some historical dates have no numeric interval; original values retained"
            )
        expansion_limited = len(choices) > self.config.max_queries
        if expansion_limited:
            limitations.append("Spelling/context expansion was limited by max_queries")
        return PersonSearchPlan(
            request=request,
            names=names,
            places=tuple(places),
            dates=dates,
            characteristics=characteristics,
            probes=tuple(choices[: self.config.max_queries]),
            pending_checks=tuple(pending),
            expansion_limited=expansion_limited,
            limitations=tuple(limitations),
        )

    async def search(
        self, request: PersonSearchRequest, *, allow_partial=False
    ) -> PersonSearchResult:
        deadline = asyncio.get_running_loop().time() + self.config.operation_timeout_seconds
        plan = self.plan(request)
        return await self._retrieve(plan, allow_partial=allow_partial, deadline=deadline)

    async def _batch(self, request, cursors):
        try:
            batch = OpenListSearchResult.model_validate(
                (await self.provider.search(request)).model_dump()
            )
        except (ValidationError, AttributeError, TypeError):
            raise _fail("invalid_response", "Provider returned invalid search candidates") from None
        if len(batch.items) > request.criteria.limit:
            raise _fail("invalid_response", "Provider exceeded the requested page limit")
        if batch.next_cursor and batch.next_cursor in cursors:
            raise _fail("invalid_response", "Provider continuation did not advance")
        return batch

    async def _retrieve(self, plan, *, allow_partial=False, deadline=None):
        target = min(plan.request.criteria.limit, self.config.max_candidates)
        page_size = min(target, self.config.page_size, self.config.max_inspected_hits)
        # Limit stays fixed per query so B-04.2 cursors remain valid on subsequent pages.
        queue = deque(
            (OpenListSearchRequest(criteria=SearchQuery(text=p.text, limit=page_size)), set())
            for p in plan.probes
        )
        items = {}
        calls = inspected = duplicates = 0
        error = None
        incomplete = plan.expansion_limited
        limitations = list(plan.limitations)
        while queue and len(items) < target and calls < self.config.max_page_calls:
            request, cursors = queue.popleft()
            if inspected + request.criteria.limit > self.config.max_inspected_hits:
                queue.appendleft((request, cursors))
                limitations.append("Inspected-hit budget reached")
                break
            calls += 1
            try:
                async with asyncio.timeout_at(deadline):
                    batch = await self._batch(request, cursors)
            except TimeoutError:
                failure = _fail("timeout", "Person candidate search timed out", retryable=True)
                if not allow_partial:
                    raise failure from None
                error = failure.error
                incomplete = True
                break
            except OpenListAdapterError as exc:
                if not allow_partial:
                    raise
                error = exc.error
                incomplete = True
                break
            inspected += len(batch.items)
            limitations.extend(batch.limitations)
            for hit in batch.items:
                key = (hit.source.site, hit.source.page_id)
                if key in items:
                    duplicates += 1
                    known = items[key]
                    if request.criteria.text not in known.retrieved_by:
                        items[key] = PersonSearchCandidate.model_validate(
                            {
                                **known.model_dump(),
                                "retrieved_by": (*known.retrieved_by, request.criteria.text),
                            }
                        )
                elif len(items) < target:
                    items[key] = PersonSearchCandidate(
                        **hit.model_dump(),
                        retrieved_by=(request.criteria.text,),
                        pending_checks=plan.pending_checks,
                    )
                else:
                    incomplete = True
            if batch.next_cursor:
                cursors.add(batch.next_cursor)
                queue.append(
                    (
                        OpenListSearchRequest(criteria=request.criteria, cursor=batch.next_cursor),
                        cursors,
                    )
                )
            elif batch.truncated:
                incomplete = True
        if queue:
            incomplete = True
            if len(items) >= target:
                limitations.append("Candidate limit reached before exhausting the search plan")
            elif calls >= self.config.max_page_calls:
                limitations.append("Search page-call budget reached")
        return PersonSearchResult(
            plan=plan,
            error=error,
            items=tuple(items.values()),
            search_calls=calls,
            inspected_hits=inspected,
            duplicate_hits=duplicates,
            truncated=incomplete,
            limitations=tuple(dict.fromkeys(limitations)),
        )
