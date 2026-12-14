import re
import socket
from html.parser import HTMLParser

import feedparser
import httpx

from readbudget.budget import (
    calc_saved_pct,
    count_tokens,
    get_tokenizer_mode,
    trim_to_budget,
    validate_max_tokens,
)
from readbudget.fetcher import Resolver, polite_get
from readbudget.schemas import ExtractedDocument, TokenStats

_BLOCK_TAGS = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote"}
_SKIP_TAGS = {"script", "style"}


class _HTMLTextExtractor(HTMLParser):
    """极简 HTML -> 纯文本清洗器：剥标签、块级元素转换行、跳过 script/style。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in _SKIP_TAGS:
            self._skip_depth += 1
        elif tag in _BLOCK_TAGS:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif tag in _BLOCK_TAGS:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            self._parts.append(data)

    def text(self) -> str:
        raw = "".join(self._parts)
        lines = [re.sub(r"[ \t]+", " ", line).strip() for line in raw.splitlines()]
        cleaned = "\n".join(line for line in lines if line)
        return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


def strip_html(value: str) -> str:
    if not value:
        return ""
    parser = _HTMLTextExtractor()
    parser.feed(value)
    parser.close()
    return parser.text()


def _entry_body(entry) -> str:
    contents = entry.get("content") or []
    if contents:
        value = (contents[0].get("value") or "").strip()
        if value:
            return strip_html(value)
    return strip_html(entry.get("summary", "").strip())


def parse_rss_xml(
    xml_text: str,
    url: str,
    limit: int = 5,
    max_tokens: int = 2000,
) -> ExtractedDocument:
    raw_tokens = count_tokens(xml_text)
    feed = feedparser.parse(xml_text)
    title = feed.feed.get("title", url)

    lines: list[str] = [f"# {title}"]
    for entry in feed.entries[: max(1, limit)]:
        entry_title = strip_html(entry.get("title", "Untitled")) or "Untitled"
        link = entry.get("link", "")
        body = _entry_body(entry)
        lines.append(f"## {entry_title}\n{link}\n\n{body}")

    md = "\n\n".join(lines)
    content, out_tokens, truncated = trim_to_budget(md, max_tokens=max_tokens)
    return ExtractedDocument(
        title=title,
        source_url=url,
        source_type="rss",
        content=content,
        stats=TokenStats(
            raw_tokens=raw_tokens,
            output_tokens=out_tokens,
            saved_pct=calc_saved_pct(raw_tokens, out_tokens),
            truncated=truncated,
            tokenizer=get_tokenizer_mode(),
        ),
    )


def fetch_rss(
    url: str,
    limit: int = 5,
    max_tokens: int = 2000,
    client: httpx.Client | None = None,
    resolver: Resolver = socket.getaddrinfo,
) -> ExtractedDocument:
    validate_max_tokens(max_tokens)
    xml_text = polite_get(url, check_robots=True, client=client, resolver=resolver)
    return parse_rss_xml(xml_text, url=url, limit=limit, max_tokens=max_tokens)
