"""Local PDF resume discovery, path-traversal protection, Markdown conversion, and caching."""

from __future__ import annotations

import asyncio
import logging
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pymupdf
import pymupdf4llm
from pydantic import BaseModel

logger = logging.getLogger(__name__)

# Route PyMuPDF diagnostic messages to stderr so MCP stdio JSON-RPC on stdout stays clean.
pymupdf.set_messages(stream=sys.stderr)


class ResumeError(Exception):
    """Base exception for resume discovery, validation, and parsing errors."""


class ResumeDirectoryNotFoundError(ResumeError):
    """Raised when the configured `RESUME_DIR` does not exist or is not a directory."""


class InvalidResumeFilenameError(ResumeError):
    """Raised when a requested resume filename fails security or `.pdf` extension checks."""


class ResumeNotFoundError(ResumeError):
    """Raised when a valid `.pdf` resume filename does not exist inside `RESUME_DIR`."""


class ResumeParseError(ResumeError):
    """Raised when converting a PDF resume to Markdown fails."""


class ResumeFileInfo(BaseModel):
    """Metadata for a single PDF resume returned by `resumes://list`."""

    filename: str
    last_modified: datetime
    size_bytes: int
    uri: str


def convert_pdf_to_markdown(pdf_path: Path) -> str:
    """Convert a local PDF file to structured Markdown using `pymupdf4llm`.

    Kept as a dedicated helper so additional formats (e.g., `.docx`) can be plugged in later.
    """
    markdown = pymupdf4llm.to_markdown(
        str(pdf_path),
        show_progress=False,
        use_ocr=False,
    )
    if not isinstance(markdown, str):
        raise ResumeParseError(f"Unexpected non-text Markdown output for '{pdf_path.name}'.")
    return markdown.strip()


def validate_resume_filename(filename: str) -> str:
    """Validate that `filename` is a flat `.pdf` filename with no path traversal components."""
    if not isinstance(filename, str) or not filename.strip():
        raise InvalidResumeFilenameError("Resume filename must not be blank.")

    cleaned = filename.strip()

    if "\x00" in cleaned:
        raise InvalidResumeFilenameError("Resume filename contains invalid null characters.")

    if "/" in cleaned or "\\" in cleaned or ".." in cleaned:
        raise InvalidResumeFilenameError(
            f"Invalid resume filename '{cleaned}': path separators and '..' are not allowed."
        )

    candidate = Path(cleaned)
    if candidate.is_absolute() or candidate.name != cleaned or candidate.drive:
        raise InvalidResumeFilenameError(
            f"Invalid resume filename '{cleaned}': must be a plain filename, not a path."
        )

    if candidate.suffix.lower() != ".pdf":
        raise InvalidResumeFilenameError(
            f"Unsupported file type for '{cleaned}': only .pdf resumes are supported."
        )

    return cleaned


class ResumeService:
    """Service for listing and reading local PDF resumes as cached structured Markdown."""

    def __init__(
        self,
        resume_dir: Path,
        *,
        parser: Callable[[Path], str] = convert_pdf_to_markdown,
    ) -> None:
        self._resume_dir = resume_dir
        self._parser = parser
        # In-memory cache keyed by `(filename, mtime_ns)` for automatic invalidation on edits.
        self._cache: dict[tuple[str, int], str] = {}

    @property
    def resume_dir(self) -> Path:
        """Return the configured resume folder path."""
        return self._resume_dir

    @property
    def cache_size(self) -> int:
        """Return the number of cached parsed resumes currently held in memory."""
        return len(self._cache)

    def clear_cache(self) -> None:
        """Clear all cached Markdown conversions."""
        self._cache.clear()

    def _require_resume_dir(self) -> Path:
        """Resolve `RESUME_DIR` and verify that it exists as a directory."""
        if not self._resume_dir.exists() or not self._resume_dir.is_dir():
            raise ResumeDirectoryNotFoundError(
                f"Resume directory does not exist: '{self._resume_dir}'. "
                "Create the folder or update RESUME_DIR in your configuration."
            )
        return self._resume_dir.resolve()

    def resolve_resume_path(self, filename: str) -> Path:
        """Validate `filename` and resolve it strictly inside `RESUME_DIR`."""
        cleaned = validate_resume_filename(filename)
        base_dir = self._require_resume_dir()
        candidate = base_dir / cleaned

        # Resolve symlinks and reject any target escaping `RESUME_DIR`.
        resolved = candidate.resolve()
        if not resolved.is_relative_to(base_dir) or resolved == base_dir:
            raise InvalidResumeFilenameError(
                f"Access denied for '{cleaned}': resolved path escapes RESUME_DIR."
            )

        if not resolved.exists() or not resolved.is_file():
            raise ResumeNotFoundError(
                f"Resume '{cleaned}' was not found in '{self._resume_dir}'."
            )

        return resolved

    def list_resumes(self) -> list[ResumeFileInfo]:
        """List all `.pdf` files directly inside `RESUME_DIR` (non-recursive)."""
        base_dir = self._require_resume_dir()
        resumes: list[ResumeFileInfo] = []

        for entry in base_dir.iterdir():
            if entry.suffix.lower() != ".pdf":
                continue

            # Ignore directories and symlinks escaping `RESUME_DIR`.
            try:
                resolved = entry.resolve()
            except OSError:
                continue

            if not resolved.is_relative_to(base_dir) or not resolved.is_file():
                continue

            stat = resolved.stat()
            resumes.append(
                ResumeFileInfo(
                    filename=entry.name,
                    last_modified=datetime.fromtimestamp(stat.st_mtime, tz=UTC),
                    size_bytes=stat.st_size,
                    uri=f"resumes://{entry.name}",
                )
            )

        resumes.sort(key=lambda item: item.filename.lower())
        return resumes

    async def read_resume(self, filename: str) -> str:
        """Return structured Markdown for `filename`, using the `(filename, mtime)` cache."""
        resolved_path = self.resolve_resume_path(filename)
        stat = resolved_path.stat()
        cache_key = (resolved_path.name, stat.st_mtime_ns)

        cached = self._cache.get(cache_key)
        if cached is not None:
            return cached

        try:
            markdown = await asyncio.to_thread(self._parser, resolved_path)
        except ResumeError:
            raise
        except Exception as exc:
            logger.exception("Failed to parse resume PDF '%s'", resolved_path.name)
            raise ResumeParseError(
                f"Failed to extract Markdown from '{resolved_path.name}': {exc}"
            ) from exc

        # Drop stale cache entries for the same filename after an on-disk edit.
        stale_keys = [key for key in self._cache if key[0] == resolved_path.name]
        for stale_key in stale_keys:
            self._cache.pop(stale_key, None)

        self._cache[cache_key] = markdown
        return markdown
