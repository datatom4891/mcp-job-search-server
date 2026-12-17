"""MCP prompt registrations."""

from job_search_server.prompts.market_analysis import register_market_analysis_prompt
from job_search_server.prompts.match_report import register_match_report_prompt
from job_search_server.prompts.recommender import register_recommender_prompt

__all__ = [
    "register_market_analysis_prompt",
    "register_match_report_prompt",
    "register_recommender_prompt",
]
