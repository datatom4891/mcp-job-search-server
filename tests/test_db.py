"""Unit and integration tests for the async SQLite + SQLAlchemy database layer."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncEngine

from job_search_server.db.engine import (
    create_db_engine,
    create_session_factory,
    init_db,
)
from job_search_server.db.models import Job, SearchSession, session_jobs
from job_search_server.db.repository import JobRepository
from job_search_server.schemas import JobRecord, JobSummary, SearchFilters


@pytest.fixture
async def db_engine(tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    """Provide an initialized file-backed SQLite async engine in a temp directory."""
    db_path = tmp_path / "nested" / "jobs.db"
    engine = create_db_engine(db_path)
    await init_db(engine)
    yield engine
    await engine.dispose()


@pytest.fixture
def repository(db_engine: AsyncEngine) -> JobRepository:
    """Provide a `JobRepository` backed by the temporary SQLite engine."""
    return JobRepository(create_session_factory(db_engine))


def _make_job(
    external_id: str,
    *,
    title: str = "Backend Python Engineer",
    company: str = "Acme Corp",
    salary_min: float | None = 130000.0,
    description: str = "Build APIs and distributed systems in Python.",
    apply_url: str | None = None,
) -> JobRecord:
    return JobRecord(
        source="jsearch",
        external_id=external_id,
        title=title,
        company=company,
        location="Austin, TX",
        is_remote=True,
        employment_type="FULLTIME",
        salary_min=salary_min,
        salary_max=160000.0,
        salary_currency="USD",
        salary_period="YEAR",
        description=description,
        apply_url=apply_url or f"https://example.com/jobs/{external_id}",
        publisher="LinkedIn",
        posted_at=datetime(2026, 11, 25, 12, 0, tzinfo=UTC),
    )


async def test_init_db_creates_parent_dir_wal_mode_and_foreign_keys(
    tmp_path: Path,
    db_engine: AsyncEngine,
) -> None:
    assert (tmp_path / "nested" / "jobs.db").exists()

    async with db_engine.connect() as conn:
        journal_mode = (await conn.execute(text("PRAGMA journal_mode"))).scalar_one()
        foreign_keys = (await conn.execute(text("PRAGMA foreign_keys"))).scalar_one()

    assert str(journal_mode).lower() == "wal"
    assert foreign_keys == 1


async def test_save_session_and_tiered_session_retrieval(repository: JobRepository) -> None:
    long_description = "Python FastAPI SQLAlchemy async backend services. " * 20
    filters = SearchFilters(query="Python Engineer", location="Austin, TX", remote_only=True)

    result = await repository.save_search_session(
        filters=filters,
        source="jsearch",
        jobs=[
            _make_job("ext-1", title="Senior Python Engineer", description=long_description),
            _make_job("ext-2", title="Staff Platform Engineer", description="Short desc"),
        ],
        notes="Initial remote Python search",
    )

    assert result.session_id >= 1
    assert result.saved_count == 2
    assert result.created_jobs_count == 2
    assert result.updated_jobs_count == 0
    assert len(result.job_ids) == 2

    # Summary view truncates long descriptions to <= 300 chars.
    summary_session = await repository.get_session(
        result.session_id,
        include_full_descriptions=False,
    )
    assert summary_session is not None
    assert summary_session.query == "Python Engineer"
    assert summary_session.notes == "Initial remote Python search"
    assert summary_session.job_count == 2
    assert all(isinstance(job, JobSummary) for job in summary_session.jobs)
    first_summary = summary_session.jobs[0]
    assert isinstance(first_summary, JobSummary)
    assert len(first_summary.description_snippet) <= 300
    assert first_summary.description_snippet.endswith("...")

    # Full view preserves complete descriptions.
    full_session = await repository.get_session(
        result.session_id,
        include_full_descriptions=True,
    )
    assert full_session is not None
    first_full = full_session.jobs[0]
    assert isinstance(first_full, JobRecord)
    assert first_full.description == long_description


async def test_deduplication_and_upsert_across_multiple_sessions(
    db_engine: AsyncEngine,
    repository: JobRepository,
) -> None:
    session_1 = await repository.save_search_session(
        filters=SearchFilters(query="Python Engineer"),
        source="jsearch",
        jobs=[
            _make_job("ext-1", salary_min=120000.0, description="Old description"),
            _make_job("ext-2", title="Data Engineer"),
        ],
    )

    # Re-save `ext-1` with updated compensation/description alongside a brand-new job `ext-3`.
    session_2 = await repository.save_search_session(
        filters=SearchFilters(query="Backend Engineer"),
        source="jsearch",
        jobs=[
            _make_job("ext-1", salary_min=145000.0, description="Updated description"),
            _make_job("ext-3", title="ML Platform Engineer"),
        ],
    )

    assert session_2.saved_count == 2
    assert session_2.created_jobs_count == 1
    assert session_2.updated_jobs_count == 1

    # Confirm 3 unique rows in `jobs` and 4 association rows in `session_jobs`.
    async with create_session_factory(db_engine)() as db:
        total_jobs = await db.scalar(select(func.count()).select_from(Job))
        total_links = await db.scalar(select(func.count()).select_from(session_jobs))

    assert total_jobs == 3
    assert total_links == 4

    # `ext-1` should have refreshed metadata and link to both sessions.
    updated_job = await repository.get_job(session_1.job_ids[0])
    assert updated_job is not None
    assert updated_job.salary_min == 145000.0
    assert updated_job.description == "Updated description"
    assert updated_job.session_ids == [session_1.session_id, session_2.session_id]


async def test_fallback_dedup_by_apply_url_when_external_id_blank(
    repository: JobRepository,
) -> None:
    url = "https://example.com/jobs/no-id-role"
    first = await repository.save_search_session(
        filters=SearchFilters(query="DevOps"),
        source="jsearch",
        jobs=[_make_job("", title="DevOps v1", apply_url=url)],
    )
    second = await repository.save_search_session(
        filters=SearchFilters(query="SRE"),
        source="jsearch",
        jobs=[_make_job("", title="DevOps v2", apply_url=url)],
    )

    assert first.created_jobs_count == 1
    assert second.created_jobs_count == 0
    assert second.updated_jobs_count == 1
    assert first.job_ids == second.job_ids

    job = await repository.get_job(first.job_ids[0])
    assert job is not None
    assert job.title == "DevOps v2"
    assert job.session_ids == [first.session_id, second.session_id]


async def test_fallback_dedup_by_apply_url_when_external_id_rotates(
    db_engine: AsyncEngine,
    repository: JobRepository,
) -> None:
    """Verify rotating external IDs (e.g., volatile `job_id` -> stable `job_uid`) still dedup."""
    url = "https://www.indeed.com/viewjob?jk=2b0f6b3763135cf5"
    first = await repository.save_search_session(
        filters=SearchFilters(query="AI Engineer"),
        source="jsearch",
        jobs=[_make_job("volatile-token-day-1", title="AI Engineer", apply_url=url)],
    )
    second = await repository.save_search_session(
        filters=SearchFilters(query="AI Engineer"),
        source="jsearch",
        jobs=[
            _make_job(
                "O5gUqpy1CgD2dXnCAAAAAA==",
                title="AI Engineer (Updated)",
                apply_url=url,
            )
        ],
    )

    assert first.created_jobs_count == 1
    assert second.created_jobs_count == 0
    assert second.updated_jobs_count == 1
    assert first.job_ids == second.job_ids

    async with create_session_factory(db_engine)() as db:
        total_jobs = await db.scalar(select(func.count()).select_from(Job))
    assert total_jobs == 1

    job = await repository.get_job(first.job_ids[0])
    assert job is not None
    assert job.external_id == "O5gUqpy1CgD2dXnCAAAAAA=="
    assert job.title == "AI Engineer (Updated)"
    assert job.session_ids == [first.session_id, second.session_id]


async def test_list_sessions_get_latest_and_list_saved_jobs(repository: JobRepository) -> None:
    assert await repository.list_sessions() == []
    assert await repository.get_latest_session_id() is None

    first = await repository.save_search_session(
        filters=SearchFilters(query="First Query"),
        source="jsearch",
        jobs=[_make_job("ext-a")],
    )
    second = await repository.save_search_session(
        filters=SearchFilters(query="Second Query"),
        source="jsearch",
        jobs=[_make_job("ext-b"), _make_job("ext-c")],
    )

    sessions = await repository.list_sessions()
    assert [s.id for s in sessions] == [second.session_id, first.session_id]
    assert [s.job_count for s in sessions] == [2, 1]
    assert await repository.get_latest_session_id() == second.session_id

    saved_jobs = await repository.list_saved_jobs(limit=2)
    assert len(saved_jobs) == 2
    assert all(isinstance(job, JobSummary) for job in saved_jobs)


async def test_missing_session_and_job_return_none(repository: JobRepository) -> None:
    assert await repository.get_session(999) is None
    assert await repository.get_job(999) is None


async def test_deleting_session_cascades_join_rows_only(
    db_engine: AsyncEngine,
    repository: JobRepository,
) -> None:
    saved = await repository.save_search_session(
        filters=SearchFilters(query="Cascade Test"),
        source="jsearch",
        jobs=[_make_job("ext-cascade")],
    )

    async with create_session_factory(db_engine)() as db:
        await db.execute(delete(SearchSession).where(SearchSession.id == saved.session_id))
        await db.commit()

        remaining_links = await db.scalar(select(func.count()).select_from(session_jobs))
        remaining_jobs = await db.scalar(select(func.count()).select_from(Job))

    assert remaining_links == 0
    assert remaining_jobs == 1
