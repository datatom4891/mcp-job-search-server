"""Ephemeral in-memory cache for live search results awaiting selective persistence."""

from __future__ import annotations

import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4

from job_search_server.schemas import JobRecord, SearchFilters

DEFAULT_TTL_SECONDS = 3600.0
DEFAULT_MAX_ENTRIES = 50


@dataclass(frozen=True, slots=True)
class CachedSearch:
    """Snapshot of a single `search_jobs` invocation held in memory."""

    search_id: str
    filters: SearchFilters
    source: str
    jobs_by_id: dict[str, JobRecord]
    created_at: datetime
    expires_at: float


@dataclass(frozen=True, slots=True)
class CacheLookupResult:
    """Result of resolving requested `job_ids` against a cached search."""

    entry: CachedSearch
    matched_jobs: list[JobRecord]
    unknown_job_ids: list[str]


class SearchCache:
    """Bounded, TTL-expiring in-memory store mapping `search_id` to full job records.

    Allows `search_jobs` to return concise summaries to the MCP client while `save_jobs`
    retrieves full descriptions and search metadata without re-querying the provider.
    """

    def __init__(
        self,
        *,
        ttl_seconds: float = DEFAULT_TTL_SECONDS,
        max_entries: int = DEFAULT_MAX_ENTRIES,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive.")
        if max_entries < 1:
            raise ValueError("max_entries must be at least 1.")

        self._ttl_seconds = ttl_seconds
        self._max_entries = max_entries
        self._clock = clock
        self._entries: OrderedDict[str, CachedSearch] = OrderedDict()

    def put(
        self,
        *,
        filters: SearchFilters,
        source: str,
        jobs: list[JobRecord],
    ) -> str:
        """Cache full job records under a new `search_id`, evicting oldest entries if full."""
        self.prune_expired()

        search_id = f"srch_{uuid4().hex[:12]}"
        jobs_by_id: dict[str, JobRecord] = {}
        for job in jobs:
            ext_id = job.external_id.strip()
            if ext_id and ext_id not in jobs_by_id:
                jobs_by_id[ext_id] = job

        now_mono = self._clock()
        self._entries[search_id] = CachedSearch(
            search_id=search_id,
            filters=filters,
            source=source,
            jobs_by_id=jobs_by_id,
            created_at=datetime.now(UTC),
            expires_at=now_mono + self._ttl_seconds,
        )

        # Enforce max capacity by evicting the oldest cached searches first.
        while len(self._entries) > self._max_entries:
            self._entries.popitem(last=False)

        return search_id

    def get(self, search_id: str) -> CachedSearch | None:
        """Return a live `CachedSearch` for `search_id`, or `None` if missing or expired."""
        key = search_id.strip()
        if not key:
            return None

        entry = self._entries.get(key)
        if entry is None:
            return None

        if self._clock() >= entry.expires_at:
            self._entries.pop(key, None)
            return None

        return entry

    def select_jobs(self, search_id: str, job_ids: list[str]) -> CacheLookupResult | None:
        """Resolve `job_ids` from a cached search into matched jobs and unknown IDs.

        Returns `None` if `search_id` does not exist or has expired.
        """
        entry = self.get(search_id)
        if entry is None:
            return None

        matched: list[JobRecord] = []
        unknown: list[str] = []
        seen: set[str] = set()

        for raw_id in job_ids:
            job_id = raw_id.strip()
            if not job_id or job_id in seen:
                continue
            seen.add(job_id)

            job = entry.jobs_by_id.get(job_id)
            if job is not None:
                matched.append(job)
            else:
                unknown.append(job_id)

        return CacheLookupResult(
            entry=entry,
            matched_jobs=matched,
            unknown_job_ids=unknown,
        )

    def prune_expired(self) -> int:
        """Remove all expired cache entries and return the number removed."""
        now_mono = self._clock()
        expired_keys = [
            key for key, entry in self._entries.items() if now_mono >= entry.expires_at
        ]
        for key in expired_keys:
            self._entries.pop(key, None)
        return len(expired_keys)

    def clear(self) -> None:
        """Remove all entries from the cache."""
        self._entries.clear()

    def __len__(self) -> int:
        """Return the count of non-expired cached searches."""
        self.prune_expired()
        return len(self._entries)
