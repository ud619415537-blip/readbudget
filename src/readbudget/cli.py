from typing import Literal
from urllib.parse import urlparse

import httpx
import typer

from readbudget.budget import validate_max_tokens
from readbudget.fetcher import FetchPolicyError
from readbudget.mcp_server import run_mcp
from readbudget.sources.bluesky import fetch_bluesky
from readbudget.sources.rss import fetch_rss
from readbudget.sources.web import fetch_web

app = typer.Typer(help="Polite, token-budgeted content extractor for AI workflows.")

def _detect_source(url: str) -> Literal["web", "rss", "bluesky"]:
    if "bsky.app/profile/" in url or url.startswith("at://"):
        return "bluesky"
    path = urlparse(url).path.lower()
    if path.endswith((".xml", ".rss", ".atom")):
        return "rss"
    segments = [seg for seg in path.split("/") if seg]
    if any(seg in {"feed", "rss", "atom"} for seg in segments):
        return "rss"
    return "web"


@app.command()
def fetch(
    url: str,
    source: Literal["auto", "web", "rss", "bluesky"] = typer.Option("auto", "--source", "-s"),
    max_tokens: int = typer.Option(2000, "--max-tokens", "-m"),
    limit: int = typer.Option(5, "--limit", "-l", help="Max items for RSS feeds."),
    fmt: Literal["md", "json"] = typer.Option("md", "--format", "-f"),
) -> None:
    """Fetch a single public URL and output token-budgeted Markdown or JSON."""
    try:
        validate_max_tokens(max_tokens)
        resolved = _detect_source(url) if source == "auto" else source
        if resolved == "bluesky":
            doc = fetch_bluesky(url, max_tokens=max_tokens)
        elif resolved == "rss":
            doc = fetch_rss(url, limit=limit, max_tokens=max_tokens)
        else:
            doc = fetch_web(url, max_tokens=max_tokens)
    except (FetchPolicyError, ValueError, httpx.HTTPError, httpx.InvalidURL) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    typer.echo(doc.model_dump_json(indent=2) if fmt == "json" else doc.content)


@app.command()
def mcp() -> None:
    """Start the local stdio MCP server."""
    run_mcp()
