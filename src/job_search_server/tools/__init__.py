"""MCP tool registrations."""

from job_search_server.tools.jobs import register_job_tools
from job_search_server.tools.resumes import register_resume_tools
from job_search_server.tools.save import register_save_tools
from job_search_server.tools.search import register_search_tools

__all__ = [
    "register_job_tools",
    "register_resume_tools",
    "register_save_tools",
    "register_search_tools",
]
