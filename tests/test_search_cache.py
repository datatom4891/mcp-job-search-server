"""Unit tests for the ephemeral in-memory `SearchCache`."""

from __future__ import annotations

import pytest

from job_search_server.schemas import JobRecord, SearchFilters
from job_search_server.services.search_cache import SearchCache


def _make_job(external_id: str, title: str = "Software Engineer") -> JobRecord:
    """Build a sample `JobRecord` for cache tests."""
    return JobRecord(
        source="jsearch",
        external_id=external_id,
        title=title,
        company="Acme Corp",
        description=f"Full description for {external_id}",
    )


def test_put_and_get_cached_search() -> None:
    """Verify storing and retrieving a search preserves filters, source, and full job records."""
    cache = SearchCache()
    filters = SearchFilters(query="Python", location="Austin, TX", remote_only=True)
    jobs = [_make_job("job-1", "Senior Python Dev"), _make_job("job-2", "Staff Python Dev")]

    search_id = cache.put(filters=filters, source="jsearch", jobs=jobs)

    assert search_id.startswith("srch_")
    assert len(cache) == 1

    entry = cache.get(search_id)
    assert entry is not None
    assert entry.search_id == search_id
    assert entry.filters == filters
    assert entry.source == "jsearch"
    assert list(entry.jobs_by_id.keys()) == ["job-1", "job-2"]
    assert entry.jobs_by_id["job-1"].title == "Senior Python Dev"


def test_select_jobs_handles_matched_unknown_and_duplicate_ids() -> None:
    """Verify `select_jobs` preserves order, deduplicates IDs, and reports unknown IDs."""
    cache = SearchCache()
    filters = SearchFilters(query="Backend")
    search_id = cache.put(
        filters=filters,
        source="jsearch",
        jobs=[_make_job("job-1"), _make_job("job-2"), _make_job("job-3")],
    )

    result = cache.select_jobs(search_id, ["job-3", "missing-1", "job-1", "job-3", "missing-1"])

    assert result is not None
    assert [job.external_id for job in result.matched_jobs] == ["job-3", "job-1"]
    assert result.unknown_job_ids == ["missing-1"]


def test_missing_or_blank_search_id_returns_none() -> None:
    """Verify lookups with nonexistent or blank `search_id` return `None`."""
    cache = SearchCache()

    assert cache.get("srch_doesnotexist") is None
    assert cache.get("   ") is None
    assert cache.select_jobs("srch_doesnotexist", ["job-1"]) is None


def test_max_entries_evicts_oldest_searches() -> None:
    """Verify inserting beyond `max_entries` evicts the oldest cached searches first."""
    cache = SearchCache(max_entries=2)
    filters = SearchFilters(query="Data Engineer")

    id_1 = cache.put(filters=filters, source="jsearch", jobs=[_make_job("job-1")])
    id_2 = cache.put(filters=filters, source="jsearch", jobs=[_make_job("job-2")])
    id_3 = cache.put(filters=filters, source="jsearch", jobs=[_make_job("job-3")])

    assert len(cache) == 2
    assert cache.get(id_1) is None
    assert cache.get(id_2) is not None
    assert cache.get(id_3) is not None


def test_ttl_expiration_and_pruning() -> None:
    """Verify entries expire cleanly once the monotonic clock passes their TTL."""
    now = [100.0]
    cache = SearchCache(ttl_seconds=60.0, clock=lambda: now[0])
    filters = SearchFilters(query="AI Engineer")

    search_id = cache.put(filters=filters, source="jsearch", jobs=[_make_job("job-1")])

    # Still valid just before expiry.
    now[0] = 159.9
    assert cache.get(search_id) is not None
    assert len(cache) == 1

    # Expired at TTL boundary.
    now[0] = 160.0
    assert cache.select_jobs(search_id, ["job-1"]) is None
    assert cache.get(search_id) is None
    assert len(cache) == 0


def test_prune_expired_returns_removed_count() -> None:
    """Verify `prune_expired` removes only expired entries and keeps live ones."""
    now = [10.0]
    cache = SearchCache(ttl_seconds=30.0, clock=lambda: now[0])
    filters = SearchFilters(query="DevOps")

    id_old = cache.put(filters=filters, source="jsearch", jobs=[_make_job("old")])
    now[0] = 25.0
    id_new = cache.put(filters=filters, source="jsearch", jobs=[_make_job("new")])

    now[0] = 45.0
    removed = cache.prune_expired()

    assert removed == 1
    assert cache.get(id_old) is None
    assert cache.get(id_new) is not None


def test_invalid_cache_configuration_raises() -> None:
    """Verify non-positive TTL or max_entries values are rejected."""
    with pytest.raises(ValueError, match="ttl_seconds"):
        SearchCache(ttl_seconds=0)

    with pytest.raises(ValueError, match="max_entries"):
        SearchCache(max_entries=0)
