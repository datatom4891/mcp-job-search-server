"""Canonical Pydantic DTOs shared across providers, database, tools, resources, and prompts."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

# Allowed JSearch / canonical filter values.
DatePosted = Literal["all", "today", "3days", "week", "month"]
EmploymentType = Literal["FULLTIME", "CONTRACTOR", "PARTTIME", "INTERN"]

DEFAULT_SNIPPET_CHARS = 300


def make_description_snippet(text: str, max_chars: int = DEFAULT_SNIPPET_CHARS) -> str:
    """Return a whitespace-normalized snippet truncated to `max_chars`."""
    cleaned = " ".join(text.split())
    if len(cleaned) <= max_chars:
        return cleaned
    if max_chars <= 3:
        return cleaned[:max_chars]
    return f"{cleaned[: max_chars - 3].rstrip()}..."


class SearchFilters(BaseModel):
    """Normalized parameters for a job search request."""

    query: str = Field(..., min_length=1, description="Role, keywords, or job title to search.")
    location: str | None = Field(default=None, description="Optional city, state, or region.")
    country: str = Field(
        default="us",
        min_length=2,
        max_length=2,
        description="Two-letter ISO country code.",
    )
    date_posted: DatePosted = Field(default="all", description="Recency filter for postings.")
    remote_only: bool = Field(default=False, description="Restrict results to remote jobs.")
    employment_types: list[EmploymentType] | None = Field(
        default=None,
        description="Optional employment type filters (e.g., FULLTIME, CONTRACTOR).",
    )
    page: int = Field(default=1, ge=1, description="1-based results page number.")
    # Cap num_pages at 3 to protect RapidAPI quota and Claude's context window.
    num_pages: int = Field(default=1, ge=1, le=3, description="Number of pages to fetch (1-3).")

    @field_validator("query", mode="before")
    @classmethod
    def strip_query(cls, v: object) -> object:
        if isinstance(v, str):
            return v.strip()
        return v

    @field_validator("location", mode="before")
    @classmethod
    def normalize_location(cls, v: object) -> object:
        if isinstance(v, str):
            stripped = v.strip()
            return stripped or None
        return v

    @field_validator("country", mode="before")
    @classmethod
    def normalize_country(cls, v: object) -> object:
        if isinstance(v, str):
            return v.strip().lower()
        return v

    @field_validator("date_posted", mode="before")
    @classmethod
    def normalize_date_posted(cls, v: object) -> object:
        if isinstance(v, str):
            return v.strip().lower()
        return v

    @field_validator("employment_types", mode="before")
    @classmethod
    def normalize_employment_types(cls, v: object) -> object:
        if v is None:
            return None
        if isinstance(v, str):
            items = [part.strip().upper() for part in v.split(",") if part.strip()]
            return list(dict.fromkeys(items)) or None
        if isinstance(v, list):
            items = [
                item.strip().upper() if isinstance(item, str) else item
                for item in v
                if not (isinstance(item, str) and not item.strip())
            ]
            return list(dict.fromkeys(items)) or None
        return v


class JobSummary(BaseModel):
    """Concise job projection returned by `search_jobs` and list resources."""

    model_config = ConfigDict(from_attributes=True)

    # DB primary key (`None` for live unsaved search results).
    id: int | None = None
    # Provider-specific listing identifier (used as `job_ids` when calling `save_jobs`).
    external_id: str
    source: str
    title: str
    company: str
    location: str | None = None
    is_remote: bool = False
    employment_type: str | None = None
    salary_min: float | None = None
    salary_max: float | None = None
    salary_currency: str | None = None
    salary_period: str | None = None
    apply_url: str | None = None
    publisher: str | None = None
    posted_at: datetime | None = None
    description_snippet: str = ""


class JobRecord(BaseModel):
    """Canonical normalized job listing with full unclipped description."""

    model_config = ConfigDict(from_attributes=True)

    id: int | None = None
    source: str
    external_id: str
    title: str
    company: str
    location: str | None = None
    is_remote: bool = False
    employment_type: str | None = None
    salary_min: float | None = None
    salary_max: float | None = None
    salary_currency: str | None = None
    salary_period: str | None = None
    description: str = ""
    apply_url: str | None = None
    publisher: str | None = None
    posted_at: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    # Populated for detail views (`jobs://saved/{job_id}`) to show linked sessions.
    session_ids: list[int] = Field(default_factory=list)

    def to_summary(self, max_snippet_chars: int = DEFAULT_SNIPPET_CHARS) -> JobSummary:
        """Project this full job record into a context-friendly `JobSummary`."""
        return JobSummary(
            id=self.id,
            external_id=self.external_id,
            source=self.source,
            title=self.title,
            company=self.company,
            location=self.location,
            is_remote=self.is_remote,
            employment_type=self.employment_type,
            salary_min=self.salary_min,
            salary_max=self.salary_max,
            salary_currency=self.salary_currency,
            salary_period=self.salary_period,
            apply_url=self.apply_url,
            publisher=self.publisher,
            posted_at=self.posted_at,
            description_snippet=make_description_snippet(self.description, max_snippet_chars),
        )


class SearchSessionSummary(BaseModel):
    """Lightweight metadata for a saved search session (`jobs://sessions`)."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    query: str
    location: str | None = None
    filters: dict[str, Any] = Field(default_factory=dict)
    source: str
    notes: str | None = None
    created_at: datetime
    job_count: int = Field(default=0, ge=0)


class SearchSessionDetail(SearchSessionSummary):
    """Saved search session with either concise job summaries or full job records."""

    jobs: list[JobSummary] | list[JobRecord] = Field(default_factory=list)


class SearchJobsResponse(BaseModel):
    """Concise response returned by the `search_jobs` MCP tool."""

    search_id: str
    source: str
    query: str
    location: str | None = None
    filters: SearchFilters
    total_results: int = Field(ge=0)
    jobs: list[JobSummary] = Field(default_factory=list)


class SaveJobsResult(BaseModel):
    """Response returned by the `save_jobs` MCP tool after persisting a session."""

    session_id: int
    saved_count: int = Field(ge=0)
    created_jobs_count: int = Field(ge=0)
    updated_jobs_count: int = Field(ge=0)
    job_ids: list[int] = Field(default_factory=list)
    unknown_job_ids: list[str] = Field(default_factory=list)
