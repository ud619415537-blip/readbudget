# readbudget

Polite, token-budgeted content extractor (CLI + MCP Server) for AI workflows.
礼貌抓取、按 token 预算裁剪的内容提取器（CLI + MCP Server），为 AI 工作流省 token。

Fetch a single public URL — web article, RSS/Atom feed, or Bluesky post — and get
clean Markdown/JSON trimmed to a token budget, with stats on how much was saved.
输入单个公开链接（网页文章 / RSS / Bluesky 帖子），输出裁剪到 token 预算内的
干净 Markdown/JSON，并附节省统计。

Real-world check (one measured example): a public Bluesky post by
@alexbenzer.com (custom-domain handle, resolved via the official API) went
from 43,283 raw tokens to 237 output tokens — 99.5% saved.
实测一例：Bluesky 公开帖（作者 @alexbenzer.com，自定义域名 handle，
经官方 API 解析）由 43,283 raw tokens 压到 237 output tokens，省 99.5%。

## Install / 安装

Requires Python >= 3.11. With [uv](https://docs.astral.sh/uv/):

```bash
uv sync
uv run readbudget --help
```

Or with pip:

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e .
readbudget --help
```

## Usage / 用法

```bash
# Web article (auto-detected), Markdown out, 2000-token budget
readbudget fetch https://example.com/article --max-tokens 2000

# RSS feed, latest 5 entries, JSON out (includes token stats)
readbudget fetch https://example.com/feed.xml --limit 5 --format json

# Bluesky post via the official AT Protocol public API
readbudget fetch https://bsky.app/profile/alice.bsky.social/post/3kabc

# Force a source type
readbudget fetch <url> --source web|rss|bluesky
```

Output JSON shape: `{title, source_url, source_type, content, stats:{raw_tokens,
output_tokens, saved_pct, truncated, tokenizer}}`.

## MCP Server

`readbudget mcp` starts a local stdio MCP server exposing three tools:
`fetch_web`, `fetch_rss`, `fetch_bluesky` (each takes `url` and `max_tokens`;
`fetch_rss` also takes `limit`).

Example client config (Claude Code / Codex style):

```json
{
  "mcpServers": {
    "readbudget": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/readbudget", "readbudget", "mcp"]
    }
  }
}
```

Or, if installed in a venv: `"command": "/path/to/.venv/bin/readbudget", "args": ["mcp"]`.

## Compliance / 合规说明

- Only fetches a single user-supplied public URL. No crawling, no search,
  no timelines, no login, no cookies, no paywall or access-control bypass.
  只抓取用户提供的单个公开链接；不爬站、不搜索、不带登录态、不绕付费墙或访问控制。
- Web/RSS fetches check `robots.txt` first and refuse disallowed paths;
  HTTP 429/503 responses abort immediately, honoring `Retry-After`.
  网页/RSS 先查 robots.txt，被禁路径直接拒绝；遇 429/503 立即退出并尊重 Retry-After。
- Bluesky goes through the official AT Protocol public API
  (`public.api.bsky.app`), no third-party unofficial endpoints.
  Bluesky 走官方 AT Protocol 公开 API，不用第三方非官方接口。
- Extracted content belongs to its original authors. This tool is for
  personal research and AI summarization; keep attribution and the source
  URL, and do not republish full text or media without permission.
  提取内容版权归原作者；本工具供个人研究与 AI 摘要，请保留出处与原链接，
  未经许可不要转载全文或媒体。
- Blocks private/loopback/link-local IPs at resolution time (checked again
  on every redirect hop), caps response size, and only accepts text-like
  content types. This reduces SSRF risk for a local CLI/MCP tool; it is not
  a guarantee against DNS-rebinding (TOCTOU) attacks.
  解析时拦截私网/回环/链路本地 IP（每跳重定向复检），并限制响应体积与
  内容类型。这能降低本地 CLI/MCP 工具的 SSRF 风险，但不保证抵御
  DNS rebinding（TOCTOU）攻击。
- Note: in Fake-IP proxy environments (DNS answers in 198.18.0.0/15),
  fetches will be refused by the SSRF guard above. That is expected safe
  behavior, not a bug — use a network/proxy mode that returns real IPs.
  提示：Fake-IP 代理环境（DNS 返回 198.18.0.0/15）下抓取会被上述 SSRF
  防护拦截，属预期安全行为，不是 bug；请改用返回真实 IP 的网络/代理模式。
- Identifies itself honestly via
  `User-Agent: readbudget/0.1.1 (+https://github.com/ud619415537-blip/readbudget)`.

## Development / 开发

```bash
uv sync
uv run ruff check .
uv run pytest -v   # fully offline: synthetic fixtures + httpx.MockTransport
```

## License

MIT. See [LICENSE](LICENSE).
