"""Unit tests for the local PDF resume service, Markdown extraction, caching, and security."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pymupdf
import pytest

from job_search_server.services.resumes import (
    InvalidResumeFilenameError,
    ResumeDirectoryNotFoundError,
    ResumeNotFoundError,
    ResumeService,
    convert_pdf_to_markdown,
)


def _create_sample_pdf(path: Path, lines: list[str]) -> None:
    """Generate a minimal valid PDF resume on disk using `pymupdf`."""
    doc = pymupdf.open()
    page = doc.new_page()
    y = 72.0
    for idx, line in enumerate(lines):
        fontsize = 18 if idx == 0 else 11
        page.insert_text((72.0, y), line, fontsize=fontsize)
        y += fontsize + 10
    doc.save(path)
    doc.close()


def test_list_resumes_flat_folder_filters_non_pdfs_and_subdirs(tmp_path: Path) -> None:
    """Verify `list_resumes` only returns flat `.pdf` files (case-insensitive) with metadata."""
    _create_sample_pdf(tmp_path / "software_engineer.pdf", ["Alex Rivera", "Python Developer"])
    _create_sample_pdf(tmp_path / "Data_Lead.PDF", ["Alex Rivera", "Data Engineering"])
    (tmp_path / "notes.txt").write_text("not a pdf", encoding="utf-8")
    (tmp_path / "draft.docx").write_text("not a pdf", encoding="utf-8")

    nested = tmp_path / "archive"
    nested.mkdir()
    _create_sample_pdf(nested / "old_resume.pdf", ["Old Resume"])

    service = ResumeService(tmp_path)
    items = service.list_resumes()

    assert [item.filename for item in items] == ["Data_Lead.PDF", "software_engineer.pdf"]
    for item in items:
        assert item.size_bytes > 0
        assert item.uri == f"resumes://{item.filename}"
        assert item.last_modified.tzinfo is not None


async def test_read_resume_extracts_structured_markdown(tmp_path: Path) -> None:
    """Verify real `pymupdf4llm` extraction converts a sample PDF resume into Markdown."""
    pdf_path = tmp_path / "alex_resume.pdf"
    _create_sample_pdf(
        pdf_path,
        [
            "Alex Rivera",
            "Summary",
            "Senior Backend Engineer specializing in Python, FastAPI, and SQLite.",
            "Experience",
            "Built distributed job search services and async APIs.",
            "Skills",
            "Python, SQLAlchemy, Pydantic, Docker, AWS",
        ],
    )

    service = ResumeService(tmp_path)
    markdown = await service.read_resume("alex_resume.pdf")

    assert "Alex Rivera" in markdown
    assert "Senior Backend Engineer" in markdown
    assert "SQLAlchemy" in markdown


async def test_read_resume_caches_by_mtime_and_invalidates_on_change(tmp_path: Path) -> None:
    """Verify repeated reads hit the cache and modifying the file invalidates it."""
    pdf_path = tmp_path / "cached.pdf"
    _create_sample_pdf(pdf_path, ["Version One", "Initial skills: Python"])

    parse_calls = 0

    def counting_parser(path: Path) -> str:
        nonlocal parse_calls
        parse_calls += 1
        return convert_pdf_to_markdown(path)

    service = ResumeService(tmp_path, parser=counting_parser)

    first = await service.read_resume("cached.pdf")
    second = await service.read_resume("cached.pdf")

    assert first == second
    assert "Version One" in first
    assert parse_calls == 1
    assert service.cache_size == 1

    # Rewrite PDF and advance mtime explicitly to guarantee a distinct timestamp on Windows.
    old_mtime_ns = pdf_path.stat().st_mtime_ns
    _create_sample_pdf(pdf_path, ["Version Two", "Updated skills: Python and Rust"])
    new_mtime_ns = old_mtime_ns + 2_000_000_000
    os.utime(pdf_path, ns=(new_mtime_ns, new_mtime_ns))

    third = await service.read_resume("cached.pdf")

    assert "Version Two" in third
    assert "Rust" in third
    assert parse_calls == 2
    # Stale cache entry for the old mtime should have been pruned.
    assert service.cache_size == 1


@pytest.mark.parametrize(
    "bad_filename",
    [
        "../secret.pdf",
        "..\\secret.pdf",
        "sub/resume.pdf",
        "sub\\resume.pdf",
        "/etc/passwd.pdf",
        "C:\\Users\\test\\resume.pdf",
        "notes.txt",
        "resume.pdf.exe",
        "",
        "   ",
        "bad\x00name.pdf",
    ],
)
async def test_path_traversal_and_invalid_filenames_rejected(
    tmp_path: Path,
    bad_filename: str,
) -> None:
    """Verify path traversal attempts, separators, absolute paths, and non-PDFs are rejected."""
    service = ResumeService(tmp_path)

    with pytest.raises(InvalidResumeFilenameError):
        await service.read_resume(bad_filename)


async def test_symlink_escaping_resume_dir_rejected(tmp_path: Path) -> None:
    """Verify symlinks pointing outside `RESUME_DIR` are rejected (when OS permits symlinks)."""
    resume_dir = tmp_path / "resumes"
    resume_dir.mkdir()
    outside_pdf = tmp_path / "outside.pdf"
    _create_sample_pdf(outside_pdf, ["Secret Outside Resume"])

    escape_link = resume_dir / "escape.pdf"
    try:
        escape_link.symlink_to(outside_pdf)
    except OSError:
        pytest.skip("OS environment does not permit creating symlinks without elevated privileges.")

    service = ResumeService(resume_dir)

    # Listing should ignore escaping symlinks, and direct read must reject them.
    assert service.list_resumes() == []
    with pytest.raises(InvalidResumeFilenameError, match="escapes RESUME_DIR"):
        await service.read_resume("escape.pdf")


async def test_resolved_path_escaping_resume_dir_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify the `is_relative_to` containment check rejects paths resolving outside `RESUME_DIR`."""
    resume_dir = tmp_path / "resumes"
    resume_dir.mkdir()
    outside_pdf = tmp_path / "outside.pdf"
    _create_sample_pdf(outside_pdf, ["Secret Outside Resume"])

    original_resolve = Path.resolve

    def fake_resolve(self: Path, strict: bool = False) -> Path:
        if self.name == "sneaky.pdf":
            return original_resolve(outside_pdf, strict=strict)
        return original_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", fake_resolve)

    service = ResumeService(resume_dir)
    with pytest.raises(InvalidResumeFilenameError, match="escapes RESUME_DIR"):
        await service.read_resume("sneaky.pdf")


async def test_missing_directory_and_missing_file_raise_clear_errors(tmp_path: Path) -> None:
    """Verify clear domain errors when `RESUME_DIR` or a requested `.pdf` does not exist."""
    missing_dir = tmp_path / "does_not_exist"
    missing_dir_service = ResumeService(missing_dir)

    with pytest.raises(ResumeDirectoryNotFoundError, match="does not exist"):
        missing_dir_service.list_resumes()

    with pytest.raises(ResumeDirectoryNotFoundError, match="does not exist"):
        await missing_dir_service.read_resume("resume.pdf")

    existing_service = ResumeService(tmp_path)
    with pytest.raises(ResumeNotFoundError, match="not found"):
        await existing_service.read_resume("nonexistent.pdf")


def test_resume_conversion_emits_zero_stdout(tmp_path: Path) -> None:
    """Ensure importing and running `ResumeService` never writes to stdout (MCP stdio safety)."""
    pdf_path = tmp_path / "stdio_safe.pdf"
    _create_sample_pdf(pdf_path, ["Jordan Lee", "Staff Engineer"])

    script = (
        "import asyncio\n"
        "from pathlib import Path\n"
        "from job_search_server.services.resumes import ResumeService\n"
        f"svc = ResumeService(Path({str(tmp_path)!r}))\n"
        "md = asyncio.run(svc.read_resume('stdio_safe.pdf'))\n"
        "assert 'Jordan Lee' in md\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=True,
    )

    assert proc.stdout == ""
