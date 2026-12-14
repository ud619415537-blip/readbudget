import ipaddress
import json
import socket

import httpx
import pytest
from typer.testing import CliRunner

import readbudget.cli as cli_module
from readbudget.budget import trim_to_budget
from readbudget.cli import _detect_source, app
from readbudget.fetcher import FetchPolicyError, polite_get
from readbudget.sources.bluesky import fetch_bluesky, parse_bluesky_thread, to_at_uri
from readbudget.sources.rss import parse_rss_xml
from readbudget.sources.web import extract_web_html

PUBLIC_IP = "93.184.216.34"


def _addrinfo(ip: str, port: int) -> list:
    if ":" in ip:
        return [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", (ip, port, 0, 0))]
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]


def fake_resolver(host: str, port: int) -> list:
    """IP 字面量原样返回，域名一律解析到公开 IP（零外网）。"""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return _addrinfo(PUBLIC_IP, port)
    return _addrinfo(host, port)


def make_client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def robots_ok_handler(main_handler):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404, headers={"Content-Type": "text/plain"})
        return main_handler(request)

    return handler


# ---------------------------------------------------------------- budget


def test_trim_to_budget_preserves_paragraph_boundary():
    text = "\n\n".join([f"Paragraph {i} " + ("word " * 30) for i in range(6)])
    out, out_tokens, truncated = trim_to_budget(text, max_tokens=80)
    assert truncated is True
    assert out_tokens <= 80  # 严格硬上限，无容差
    assert "[truncated: kept" in out


def test_trim_to_budget_chinese_paragraphs_hard_limit():
    text = "\n\n".join([f"第{i}段" + ("这是一个中文测试段落，用于验证硬上限。" * 6) for i in range(6)])
    _out, out_tokens, truncated = trim_to_budget(text, max_tokens=80)
    assert truncated is True
    assert out_tokens <= 80


def test_trim_to_budget_single_long_chinese_segment_hard_limit():
    text = "这是一个没有分段的超长中文段落。" * 80
    out, out_tokens, truncated = trim_to_budget(text, max_tokens=80)
    assert truncated is True
    assert out_tokens <= 80
    assert "[truncated: kept" in out


def test_trim_to_budget_fills_budget_past_oversized_block():
    # RSS 场景：小标题块 + 单条远超预算的大正文块 + 后续条目。
    # 大块应被二分截断填满剩余预算，而不是整块丢弃导致输出远低于预算。
    text = "\n\n".join(
        [
            "# Demo Feed",
            "## Post 1\nhttps://example.com/1",
            " ".join(f"filler{i}" for i in range(600)),
            "## Post 2\nhttps://example.com/2",
        ]
    )
    out, out_tokens, truncated = trim_to_budget(text, max_tokens=300)
    assert truncated is True
    assert out_tokens <= 300  # 严格硬上限
    assert out_tokens > 300 * 0.8  # 预算被填满，不再只输出标题
    assert "filler0" in out
    assert "[truncated: kept" in out


@pytest.mark.parametrize("max_tokens", [0, 20, 49])
def test_trim_to_budget_rejects_small_max_tokens(max_tokens):
    with pytest.raises(ValueError, match="max_tokens must be at least 50"):
        trim_to_budget("hello world", max_tokens=max_tokens)


def test_stats_tokenizer_estimated_without_tiktoken(monkeypatch):
    monkeypatch.setattr("readbudget.budget._get_encoder", lambda: None)
    doc = extract_web_html(
        "<html><head><title>T</title></head><body><article>"
        "<p>Synthetic paragraph for tokenizer mode test.</p>"
        "</article></body></html>",
        url="https://example.com/demo",
        max_tokens=500,
    )
    assert doc.stats.tokenizer == "estimated"


# ---------------------------------------------------------------- web / rss


def test_extract_web_synthetic_html():
    html = """
    <html><head><title>Synthetic Demo</title></head>
    <body>
      <nav>Home | Pricing | Login | Cookie Banner</nav>
      <main><article>
        <h1>Synthetic Demo</h1>
        <p>This is a clean synthetic article paragraph created solely for unit testing.</p>
      </article></main>
      <footer>Copyright Example</footer>
    </body></html>
    """
    doc = extract_web_html(html, url="https://example.com/demo", max_tokens=500)
    assert doc.title == "Synthetic Demo"
    assert "clean synthetic article paragraph" in doc.content
    assert "Cookie Banner" not in doc.content
    assert doc.stats.saved_pct >= 0


def test_parse_rss_synthetic():
    xml = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel>
      <title>Demo Feed</title>
      <item><title>Post 1</title><link>https://example.com/1</link><description>Body 1</description></item>
      <item><title>Post 2</title><link>https://example.com/2</link><description>Body 2</description></item>
    </channel></rss>"""
    doc = parse_rss_xml(xml, url="https://example.com/feed.xml", limit=1, max_tokens=500)
    assert "Post 1" in doc.content
    assert "Post 2" not in doc.content


def test_rss_prefers_content_encoded_and_strips_html():
    xml = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
    <channel>
      <title>Demo Feed</title>
      <item>
        <title>Post 1</title>
        <link>https://example.com/1</link>
        <description>SummaryOnlyText</description>
        <content:encoded><![CDATA[
          <p><a href="https://example.com/x">FullLinkText</a></p>
          <p>SecondPara</p>
          <img src="https://example.com/i.png">
          <script>alert(1)</script>
        ]]></content:encoded>
      </item>
    </channel></rss>"""
    doc = parse_rss_xml(xml, url="https://example.com/feed.xml", limit=5, max_tokens=500)
    assert "FullLinkText" in doc.content
    assert "SecondPara" in doc.content
    assert "SummaryOnlyText" not in doc.content
    assert "<p>" not in doc.content
    assert "<a " not in doc.content
    assert "<img" not in doc.content
    assert "alert(1)" not in doc.content


# ---------------------------------------------------------------- bluesky


def test_bluesky_url_and_payload():
    assert (
        to_at_uri("https://bsky.app/profile/alice.bsky.social/post/3kabc")
        == "at://alice.bsky.social/app.bsky.feed.post/3kabc"
    )
    payload = json.dumps(
        {
            "thread": {
                "post": {
                    "author": {"handle": "alice.bsky.social"},
                    "record": {"text": "Hello from synthetic test", "createdAt": "2026-01-01T00:00:00Z"},
                },
                "replies": [],
            }
        }
    )
    doc = parse_bluesky_thread(payload, url="https://bsky.app/profile/alice.bsky.social/post/3kabc")
    assert "Hello from synthetic test" in doc.content


def test_bluesky_handle_resolved_to_did_two_step():
    seen_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_paths.append(request.url.path)
        if request.url.path.endswith("com.atproto.identity.resolveHandle"):
            assert request.url.params["handle"] == "alice.bsky.social"
            return httpx.Response(
                200,
                json={"did": "did:plc:abc123"},
                headers={"Content-Type": "application/json"},
            )
        if request.url.path.endswith("app.bsky.feed.getPostThread"):
            assert request.url.params["uri"] == "at://did:plc:abc123/app.bsky.feed.post/3kabc"
            return httpx.Response(
                200,
                json={
                    "thread": {
                        "post": {
                            "author": {"handle": "alice.bsky.social"},
                            "record": {
                                "text": "Hello via DID",
                                "createdAt": "2026-01-01T00:00:00Z",
                            },
                        },
                        "replies": [],
                    }
                },
                headers={"Content-Type": "application/json"},
            )
        return httpx.Response(404)

    doc = fetch_bluesky(
        "https://bsky.app/profile/alice.bsky.social/post/3kabc",
        client=make_client(handler),
        resolver=fake_resolver,
    )
    assert "Hello via DID" in doc.content
    assert seen_paths == [
        "/xrpc/com.atproto.identity.resolveHandle",
        "/xrpc/app.bsky.feed.getPostThread",
    ]


@pytest.mark.parametrize(
    ("thread_type", "match"),
    [
        ("app.bsky.feed.defs#notFoundPost", "not found"),
        ("app.bsky.feed.defs#blockedPost", "blocked"),
    ],
)
def test_bluesky_abnormal_thread_raises(thread_type, match):
    payload = json.dumps({"thread": {"$type": thread_type, "uri": "at://did:plc:x/app.bsky.feed.post/1"}})
    with pytest.raises(ValueError, match=match):
        parse_bluesky_thread(payload, url="https://bsky.app/profile/alice.bsky.social/post/3kabc")


def test_bluesky_empty_post_raises():
    payload = json.dumps({"thread": {"replies": []}})
    with pytest.raises(ValueError, match="no post content"):
        parse_bluesky_thread(payload, url="https://bsky.app/profile/alice.bsky.social/post/3kabc")


# ---------------------------------------------------------------- fetcher: robots / rate limit


def test_robots_txt_blocks_disallowed_path():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /private/")
        return httpx.Response(200, text="<html><body>secret</body></html>")

    with pytest.raises(FetchPolicyError, match="robots.txt"):
        polite_get(
            "https://example.com/private/doc",
            client=make_client(handler),
            resolver=fake_resolver,
        )


def test_retry_after_raises_policy_error():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(429, headers={"Retry-After": "60"})

    with pytest.raises(FetchPolicyError, match="Retry-After=60"):
        polite_get(
            "https://example.com/rate-limited",
            client=make_client(handler),
            resolver=fake_resolver,
        )


# ---------------------------------------------------------------- fetcher: SSRF


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/admin",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/internal",
        "http://100.64.0.1/cgnat",
        "http://[::1]/admin",
        "http://[::ffff:127.0.0.1]/admin",
    ],
)
def test_ssrf_blocks_non_public_addresses(url):
    def handler(request: httpx.Request) -> httpx.Response:  # 不应被调用
        return httpx.Response(200, text="should not reach", headers={"Content-Type": "text/html"})

    with pytest.raises(FetchPolicyError, match="non-public"):
        polite_get(url, client=make_client(handler), resolver=fake_resolver)


def test_ssrf_dns_failure_fails_closed():
    def bad_resolver(host: str, port: int) -> list:
        raise socket.gaierror("Name or service not known")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="should not reach", headers={"Content-Type": "text/html"})

    with pytest.raises(FetchPolicyError, match="DNS resolution failed"):
        polite_get("https://example.com/", client=make_client(handler), resolver=bad_resolver)


@pytest.mark.parametrize("target", ["http://127.0.0.1/secret", "http://169.254.169.254/latest/"])
def test_redirect_to_private_address_blocked(target):
    def main(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": target})

    with pytest.raises(FetchPolicyError, match="non-public"):
        polite_get(
            "https://example.com/start",
            client=make_client(robots_ok_handler(main)),
            resolver=fake_resolver,
        )


def test_redirect_loop_exceeds_max_hops():
    def main(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "/loop"})

    with pytest.raises(FetchPolicyError, match="Too many redirects"):
        polite_get(
            "https://example.com/loop",
            client=make_client(robots_ok_handler(main)),
            resolver=fake_resolver,
        )


def test_redirect_to_public_url_succeeds():
    def main(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/start":
            return httpx.Response(302, headers={"Location": "/final"})
        return httpx.Response(
            200, text="<html><body>done</body></html>", headers={"Content-Type": "text/html"}
        )

    body = polite_get(
        "https://example.com/start",
        client=make_client(robots_ok_handler(main)),
        resolver=fake_resolver,
    )
    assert "done" in body


# ---------------------------------------------------------------- fetcher: type / size


@pytest.mark.parametrize("content_type", ["application/pdf", "image/png"])
def test_content_type_whitelist_rejects_binary(content_type):
    def main(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"binary", headers={"Content-Type": content_type})

    with pytest.raises(FetchPolicyError, match="Content-Type"):
        polite_get(
            "https://example.com/file",
            client=make_client(robots_ok_handler(main)),
            resolver=fake_resolver,
        )


def test_max_bytes_streaming_abort():
    def chunks():
        yield b"x" * 512
        yield b"y" * 512
        yield b"z" * 512

    def main(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=chunks(), headers={"Content-Type": "text/html"})

    with pytest.raises(FetchPolicyError, match="max_bytes"):
        polite_get(
            "https://example.com/big",
            client=make_client(robots_ok_handler(main)),
            resolver=fake_resolver,
            max_bytes=1024,
        )


def test_max_bytes_content_length_rejected_early():
    def main(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b"x" * 2048,
            headers={"Content-Type": "text/html", "Content-Length": "2048"},
        )

    with pytest.raises(FetchPolicyError, match="too large"):
        polite_get(
            "https://example.com/big",
            client=make_client(robots_ok_handler(main)),
            resolver=fake_resolver,
            max_bytes=1024,
        )


# ---------------------------------------------------------------- CLI


def test_cli_auto_detect_source():
    assert _detect_source("https://example.com/feed.xml?token=1") == "rss"
    assert _detect_source("https://example.com/feedback") == "web"
    assert _detect_source("https://example.com/blog/feed/") == "rss"
    assert _detect_source("https://example.com/blog/rss") == "rss"
    assert _detect_source("https://example.com/atom/everything/") == "rss"
    assert _detect_source("https://example.com/article") == "web"
    assert _detect_source("https://bsky.app/profile/alice.bsky.social/post/3kabc") == "bluesky"


def _result_text(result) -> str:
    text = result.output or ""
    try:
        stderr = result.stderr or ""
    except Exception:  # noqa: BLE001 - older click mixes stderr into output
        stderr = ""
    return text + stderr


def test_cli_fetch_policy_error_no_traceback(monkeypatch):
    def boom(url, max_tokens=2000):
        raise FetchPolicyError("Blocked by robots.txt: https://example.com/x")

    monkeypatch.setattr(cli_module, "fetch_web", boom)
    result = CliRunner().invoke(app, ["fetch", "https://example.com/x"])
    assert result.exit_code == 1
    output = _result_text(result)
    assert "Error:" in output
    assert "Traceback" not in output


def test_cli_small_max_tokens_no_traceback():
    result = CliRunner().invoke(
        app, ["fetch", "https://example.com/x", "--max-tokens", "20"]
    )
    assert result.exit_code == 1
    output = _result_text(result)
    assert "max_tokens must be at least 50" in output
    assert "Traceback" not in output


def test_cli_invalid_url_no_traceback(monkeypatch):
    # 畸形代理环境变量等场景下 httpx 抛 InvalidURL（非 HTTPError 子类），
    # CLI 应同样收敛为单行 Error + 退出码 1。
    def boom(url, max_tokens=2000):
        raise httpx.InvalidURL("Invalid port: ':1]'")

    monkeypatch.setattr(cli_module, "fetch_web", boom)
    result = CliRunner().invoke(app, ["fetch", "https://example.com/x"])
    assert result.exit_code == 1
    output = _result_text(result)
    assert "Error:" in output
    assert "Traceback" not in output
