import json
import re
import socket
from urllib.parse import quote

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

BSKY_POST_RE = re.compile(r"^https?://bsky\.app/profile/([^/]+)/post/([^/?#]+)")
AT_URI_RE = re.compile(r"^at://([^/]+)/([^/]+)/([^/?#]+)")

_NOT_FOUND_TYPE = "app.bsky.feed.defs#notFoundPost"
_BLOCKED_TYPE = "app.bsky.feed.defs#blockedPost"


def to_at_uri(url: str) -> str:
    """纯函数：URL -> at:// URI（actor 可能是 handle 或 DID，不做网络解析）。"""
    if url.startswith("at://"):
        return url
    match = BSKY_POST_RE.match(url.strip())
    if not match:
        raise ValueError(f"Not a valid Bluesky post URL or AT URI: {url}")
    actor, rkey = match.groups()
    return f"at://{actor}/app.bsky.feed.post/{rkey}"


def resolve_handle_to_did(
    actor: str,
    client: httpx.Client | None = None,
    resolver: Resolver = socket.getaddrinfo,
) -> str:
    api_url = (
        "https://public.api.bsky.app/xrpc/com.atproto.identity.resolveHandle"
        f"?handle={quote(actor, safe='')}"
    )
    payload_text = polite_get(api_url, check_robots=False, client=client, resolver=resolver)
    data = json.loads(payload_text)
    did = data.get("did")
    if not did:
        raise ValueError(f"resolveHandle returned no did for handle: {actor}")
    return did


def _resolve_at_uri(
    url: str,
    client: httpx.Client | None = None,
    resolver: Resolver = socket.getaddrinfo,
) -> str:
    at_uri = to_at_uri(url)
    match = AT_URI_RE.match(at_uri)
    if not match:
        raise ValueError(f"Not a valid Bluesky post URL or AT URI: {url}")
    actor, collection, rkey = match.groups()
    if actor.startswith("did:"):
        return at_uri
    did = resolve_handle_to_did(actor, client=client, resolver=resolver)
    return f"at://{did}/{collection}/{rkey}"


def parse_bluesky_thread(payload_text: str, url: str, max_tokens: int = 2000) -> ExtractedDocument:
    raw_tokens = count_tokens(payload_text)
    data = json.loads(payload_text)
    thread = data.get("thread") or {}
    thread_type = thread.get("$type")
    if thread_type == _NOT_FOUND_TYPE:
        raise ValueError(f"Bluesky post not found: {url}")
    if thread_type == _BLOCKED_TYPE:
        raise ValueError(f"Bluesky post is blocked: {url}")
    post = thread.get("post") or {}
    if not post:
        raise ValueError(f"Bluesky thread has no post content (type={thread_type}): {url}")
    author = post.get("author", {}).get("handle", "unknown")
    record = post.get("record", {})
    text = record.get("text", "")
    created = record.get("createdAt", "")

    blocks = [f"@{author} ({created})\n\n{text}"]
    for reply in thread.get("replies", [])[:5]:
        r_post = reply.get("post", {})
        r_author = r_post.get("author", {}).get("handle", "unknown")
        r_text = r_post.get("record", {}).get("text", "")
        if r_text:
            blocks.append(f"Reply @{r_author}:\n{r_text}")

    md = "\n\n".join(blocks)
    content, out_tokens, truncated = trim_to_budget(md, max_tokens=max_tokens)
    return ExtractedDocument(
        title=f"Bluesky post by @{author}",
        source_url=url,
        source_type="bluesky",
        content=content,
        stats=TokenStats(
            raw_tokens=raw_tokens,
            output_tokens=out_tokens,
            saved_pct=calc_saved_pct(raw_tokens, out_tokens),
            truncated=truncated,
            tokenizer=get_tokenizer_mode(),
        ),
    )


def fetch_bluesky(
    url: str,
    max_tokens: int = 2000,
    client: httpx.Client | None = None,
    resolver: Resolver = socket.getaddrinfo,
) -> ExtractedDocument:
    validate_max_tokens(max_tokens)
    at_uri = _resolve_at_uri(url, client=client, resolver=resolver)
    api_url = (
        "https://public.api.bsky.app/xrpc/app.bsky.feed.getPostThread"
        f"?uri={quote(at_uri, safe='')}&depth=1"
    )
    # 官方公开 API 端点，直接走 polite_get（跳过网页 robots.txt）
    payload_text = polite_get(api_url, check_robots=False, client=client, resolver=resolver)
    return parse_bluesky_thread(payload_text, url=url, max_tokens=max_tokens)
