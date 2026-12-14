import socket

import httpx
import trafilatura

from readbudget.budget import (
    calc_saved_pct,
    count_tokens,
    get_tokenizer_mode,
    trim_to_budget,
    validate_max_tokens,
)
from readbudget.fetcher import Resolver, polite_get
from readbudget.schemas import ExtractedDocument, TokenStats


def extract_web_html(html: str, url: str, max_tokens: int = 2000) -> ExtractedDocument:
    raw_tokens = count_tokens(html)
    meta = trafilatura.extract_metadata(html)
    title = (meta.title if meta and meta.title else "") or url

    md = trafilatura.extract(
        html,
        output_format="markdown",
        include_comments=False,
        include_tables=True,
        favor_precision=True,
    ) or ""

    content, out_tokens, truncated = trim_to_budget(md, max_tokens=max_tokens)
    return ExtractedDocument(
        title=title,
        source_url=url,
        source_type="web",
        content=content,
        stats=TokenStats(
            raw_tokens=raw_tokens,
            output_tokens=out_tokens,
            saved_pct=calc_saved_pct(raw_tokens, out_tokens),
            truncated=truncated,
            tokenizer=get_tokenizer_mode(),
        ),
    )


def fetch_web(
    url: str,
    max_tokens: int = 2000,
    client: httpx.Client | None = None,
    resolver: Resolver = socket.getaddrinfo,
) -> ExtractedDocument:
    validate_max_tokens(max_tokens)
    html = polite_get(url, check_robots=True, client=client, resolver=resolver)
    return extract_web_html(html, url=url, max_tokens=max_tokens)
