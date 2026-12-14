from mcp.server.fastmcp import FastMCP

from readbudget.budget import validate_max_tokens
from readbudget.sources.bluesky import fetch_bluesky as _fetch_bluesky
from readbudget.sources.rss import fetch_rss as _fetch_rss
from readbudget.sources.web import fetch_web as _fetch_web

mcp = FastMCP("readbudget")


@mcp.tool()
def fetch_web(url: str, max_tokens: int = 2000) -> str:
    """Fetch a public web article politely (honoring robots.txt) within a token budget."""
    validate_max_tokens(max_tokens)
    doc = _fetch_web(url=url, max_tokens=max_tokens)
    return doc.model_dump_json(indent=2)


@mcp.tool()
def fetch_rss(url: str, limit: int = 5, max_tokens: int = 2000) -> str:
    """Fetch and summarize recent entries from a public RSS/Atom feed within a token budget."""
    validate_max_tokens(max_tokens)
    doc = _fetch_rss(url=url, limit=limit, max_tokens=max_tokens)
    return doc.model_dump_json(indent=2)


@mcp.tool()
def fetch_bluesky(url: str, max_tokens: int = 2000) -> str:
    """Fetch a public Bluesky post/thread via the official AT Protocol public API."""
    validate_max_tokens(max_tokens)
    doc = _fetch_bluesky(url=url, max_tokens=max_tokens)
    return doc.model_dump_json(indent=2)


def run_mcp() -> None:
    mcp.run(transport="stdio")
