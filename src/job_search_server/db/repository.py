"""Repository layer for persisting and querying search sessions and deduplicated jobs."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import desc, func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from job_search_server.db.models import Job, SearchSession, session_jobs
from job_search_server.schemas import (
    JobRecord,
    JobSummary,
    SaveJobsResult,
    SearchFilters,
    SearchSessionDetail,
    SearchSessionSummary,
)


def _utc_now() -> datetime:
    """Return the current timezone-aware UTC timestamp."""
    return datetime.now(UTC)


def _parse_filters_json(raw: str) -> dict[str, Any]:
    """Safely deserialize stored session filters JSON."""
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _orm_job_to_record(job: Job, *, include_sessions: bool = False) -> JobRecord:
    """Convert a SQLAlchemy `Job` ORM instance into a canonical `JobRecord` DTO."""
    session_ids = sorted(session.id for session in job.sessions) if include_sessions else []
    return JobRecord(
        id=job.id,
        source=job.source,
        external_id=job.external_id,
        title=job.title,
        company=job.company,
        location=job.location,
        is_remote=job.is_remote,
        employment_type=job.employment_type,
        salary_min=job.salary_min,
        salary_max=job.salary_max,
        salary_currency=job.salary_currency,
        salary_period=job.salary_period,
        description=job.description,
        apply_url=job.apply_url,
        publisher=job.publisher,
        posted_at=job.posted_at,
        created_at=job.created_at,
        updated_at=job.updated_at,
        session_ids=session_ids,
    )


class JobRepository:
    """Async data-access repository for search sessions and saved job listings."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def save_search_session(
        self,
        filters: SearchFilters,
        source: str,
        jobs: list[JobRecord],
        *,
        notes: str | None = None,
        unknown_job_ids: list[str] | None = None,
    ) -> SaveJobsResult:
        """Create a search session, upsert each job, and link them via `session_jobs`.

        Deduplicates jobs by `(source, external_id)` with fallback to `(source, apply_url)`
        when `external_id` is blank.
        """
        now = _utc_now()
        created_count = 0
        updated_count = 0
        persisted_job_ids: list[int] = []
        linked_job_ids: set[int] = set()

        async with self._session_factory() as db:
            search_session = SearchSession(
                query=filters.query,
                location=filters.location,
                filters_json=filters.model_dump_json(),
                source=source,
                notes=notes,
                created_at=now,
            )
            db.add(search_session)
            await db.flush()  # Populate `search_session.id` before linking jobs.

            for job_data in jobs:
                job_source = job_data.source or source
                ext_id = job_data.external_id.strip()
                existing = await self._find_existing_job(
                    db,
                    source=job_source,
                    external_id=ext_id,
                    apply_url=job_data.apply_url,
                )

                if existing is not None:
                    # Refresh mutable fields so repeated saves keep job details up to date.
                    # If matched via `apply_url` fallback after an external ID rotation
                    # (e.g., volatile `job_id` -> stable `job_uid`), upgrade `external_id`.
                    if ext_id and existing.external_id != ext_id:
                        existing.external_id = ext_id
                    existing.title = job_data.title
                    existing.company = job_data.company
                    existing.location = job_data.location
                    existing.is_remote = job_data.is_remote
                    existing.employment_type = job_data.employment_type
                    existing.salary_min = job_data.salary_min
                    existing.salary_max = job_data.salary_max
                    existing.salary_currency = job_data.salary_currency
                    existing.salary_period = job_data.salary_period
                    existing.description = job_data.description
                    existing.apply_url = job_data.apply_url
                    existing.publisher = job_data.publisher
                    existing.posted_at = job_data.posted_at
                    existing.updated_at = now
                    await db.flush()
                    job_row = existing
                    if job_row.id not in linked_job_ids:
                        updated_count += 1
                else:
                    # Fallback key preserves `(source, external_id)` uniqueness when ID is blank.
                    stored_external_id = ext_id or (job_data.apply_url or f"job-{now.timestamp()}")
                    job_row = Job(
                        source=job_source,
                        external_id=stored_external_id,
                        title=job_data.title,
                        company=job_data.company,
                        location=job_data.location,
                        is_remote=job_data.is_remote,
                        employment_type=job_data.employment_type,
                        salary_min=job_data.salary_min,
                        salary_max=job_data.salary_max,
                        salary_currency=job_data.salary_currency,
                        salary_period=job_data.salary_period,
                        description=job_data.description,
                        apply_url=job_data.apply_url,
                        publisher=job_data.publisher,
                        posted_at=job_data.posted_at,
                        created_at=now,
                        updated_at=now,
                    )
                    db.add(job_row)
                    await db.flush()
                    created_count += 1

                if job_row.id not in linked_job_ids:
                    link_stmt = (
                        sqlite_insert(session_jobs)
                        .values(
                            session_id=search_session.id,
                            job_id=job_row.id,
                            saved_at=now,
                        )
                        .on_conflict_do_nothing(index_elements=["session_id", "job_id"])
                    )
                    await db.execute(link_stmt)
                    linked_job_ids.add(job_row.id)
                    persisted_job_ids.append(job_row.id)

            await db.commit()

            return SaveJobsResult(
                session_id=search_session.id,
                saved_count=len(persisted_job_ids),
                created_jobs_count=created_count,
                updated_jobs_count=updated_count,
                job_ids=persisted_job_ids,
                unknown_job_ids=list(unknown_job_ids or []),
            )

    async def list_sessions(self) -> list[SearchSessionSummary]:
        """Return all saved search sessions ordered newest-first with job counts."""
        stmt = (
            select(SearchSession, func.count(session_jobs.c.job_id).label("job_count"))
            .outerjoin(session_jobs, SearchSession.id == session_jobs.c.session_id)
            .group_by(SearchSession.id)
            .order_by(desc(SearchSession.created_at), desc(SearchSession.id))
        )

        async with self._session_factory() as db:
            rows = (await db.execute(stmt)).all()

        return [
            SearchSessionSummary(
                id=session.id,
                query=session.query,
                location=session.location,
                filters=_parse_filters_json(session.filters_json),
                source=session.source,
                notes=session.notes,
                created_at=session.created_at,
                job_count=int(job_count),
            )
            for session, job_count in rows
        ]

    async def get_latest_session_id(self) -> int | None:
        """Return the ID of the most recent search session, or `None` if none exist."""
        stmt = (
            select(SearchSession.id)
            .order_by(desc(SearchSession.created_at), desc(SearchSession.id))
            .limit(1)
        )
        async with self._session_factory() as db:
            return await db.scalar(stmt)

    async def get_session(
        self,
        session_id: int,
        *,
        include_full_descriptions: bool = False,
    ) -> SearchSessionDetail | None:
        """Fetch a saved search session with either concise summaries or full job records."""
        stmt = (
            select(SearchSession)
            .where(SearchSession.id == session_id)
            .options(selectinload(SearchSession.jobs))
        )
        async with self._session_factory() as db:
            session = await db.scalar(stmt)

        if session is None:
            return None

        ordered_jobs = sorted(session.jobs, key=lambda j: j.id)
        records = [_orm_job_to_record(job) for job in ordered_jobs]
        payload_jobs: list[JobRecord] | list[JobSummary] = (
            records if include_full_descriptions else [record.to_summary() for record in records]
        )

        return SearchSessionDetail(
            id=session.id,
            query=session.query,
            location=session.location,
            filters=_parse_filters_json(session.filters_json),
            source=session.source,
            notes=session.notes,
            created_at=session.created_at,
            job_count=len(records),
            jobs=payload_jobs,
        )

    async def list_saved_jobs(self, *, limit: int = 50) -> list[JobSummary]:
        """Return unique saved jobs ordered newest-first as concise summaries."""
        stmt = select(Job).order_by(desc(Job.updated_at), desc(Job.id)).limit(limit)
        async with self._session_factory() as db:
            jobs = (await db.scalars(stmt)).all()

        return [_orm_job_to_record(job).to_summary() for job in jobs]

    async def get_job(self, job_id: int) -> JobRecord | None:
        """Fetch a single saved job with full description and linked session IDs."""
        stmt = (
            select(Job)
            .where(Job.id == job_id)
            .options(selectinload(Job.sessions))
        )
        async with self._session_factory() as db:
            job = await db.scalar(stmt)

        if job is None:
            return None
        return _orm_job_to_record(job, include_sessions=True)

    @staticmethod
    async def _find_existing_job(
        db: AsyncSession,
        *,
        source: str,
        external_id: str,
        apply_url: str | None,
    ) -> Job | None:
        """Look up an existing job by `(source, external_id)` with fallback to `(source, apply_url)`."""
        if external_id:
            stmt = select(Job).where(Job.source == source, Job.external_id == external_id)
            match = await db.scalar(stmt)
            if match is not None:
                return match

        if apply_url:
            stmt = (
                select(Job)
                .where(Job.source == source, Job.apply_url == apply_url)
                .order_by(Job.id)
                .limit(1)
            )
            return await db.scalar(stmt)

        return None
