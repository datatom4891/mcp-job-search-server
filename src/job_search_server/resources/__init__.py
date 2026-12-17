"""MCP resource registrations."""

from job_search_server.resources.jobs import register_job_resources
from job_search_server.resources.resumes import register_resume_resources

__all__ = ["register_job_resources", "register_resume_resources"]
