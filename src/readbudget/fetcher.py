import ipaddress
import socket
from collections.abc import Callable
from urllib.parse import ParseResult, urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx

USER_AGENT = "readbudget/0.1.1 (+https://github.com/ud619415537-blip/readbudget)"

MAX_REDIRECTS = 5
DEFAULT_MAX_BYTES = 5 * 1024 * 1024
REDIRECT_STATUS_CODES = {301, 302, 303, 307, 308}
ALLOWED_CONTENT_TYPES = {
    "application/xhtml+xml",
    "application/xml",
    "application/rss+xml",
    "application/atom+xml",
    "application/json",
}
_CGNAT_NETWORK = ipaddress.ip_network("100.64.0.0/10")

Resolver = Callable[[str, int], list]


class FetchPolicyError(RuntimeError):
    """因合规策略（协议、SSRF、robots.txt、限流、体积/类型）拒绝抓取时抛出。"""


def _validate_url(url: str) -> ParseResult:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise FetchPolicyError(f"Unsupported URL: {url}")
    return parsed


def _ip_is_blocked(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    candidates: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [ip]
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        candidates.append(ip.ipv4_mapped)
    for candidate in candidates:
        if (
            candidate.is_private
            or candidate.is_loopback
            or candidate.is_link_local
            or candidate.is_multicast
            or candidate.is_reserved
            or candidate.is_unspecified
        ):
            return True
        if isinstance(candidate, ipaddress.IPv4Address) and candidate in _CGNAT_NETWORK:
            return True
    return False


def _check_ssrf(parsed: ParseResult, resolver: Resolver) -> None:
    """解析主机名并拦截任何指向非公开地址的结果（防 SSRF）。"""
    host = parsed.hostname or ""
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        infos = resolver(host, port)
    except Exception as exc:  # any resolver failure must fail closed
        raise FetchPolicyError(f"DNS resolution failed for {host}: {exc}") from exc
    if not infos:
        raise FetchPolicyError(f"DNS resolution returned no addresses for {host}")
    for info in infos:
        sockaddr = info[4]
        ip_text = str(sockaddr[0]).split("%", 1)[0]  # 去掉 IPv6 zone id
        try:
            ip = ipaddress.ip_address(ip_text)
        except ValueError as exc:
            raise FetchPolicyError(f"Unparseable resolved address for {host}: {ip_text}") from exc
        if _ip_is_blocked(ip):
            raise FetchPolicyError(f"Blocked non-public address {ip} for host {host}")


def is_allowed_by_robots(
    url: str,
    client: httpx.Client,
    resolver: Resolver = socket.getaddrinfo,
) -> bool:
    parsed = _validate_url(url)
    _check_ssrf(parsed, resolver)
    robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
    try:
        resp = client.get(
            robots_url,
            headers={"User-Agent": USER_AGENT},
            timeout=10.0,
            follow_redirects=False,
        )
    except httpx.HTTPError:
        # 网络异常时保守放行仅针对 robots.txt 缺失；若需更严格可改为 False
        return True

    if resp.status_code in {401, 403}:
        return False
    if resp.status_code >= 400:
        return True
    if resp.status_code in REDIRECT_STATUS_CODES:
        # 不跟随 robots.txt 重定向（避免绕过 SSRF 复检），按无规则处理
        return True

    rp = RobotFileParser()
    rp.parse(resp.text.splitlines())
    return rp.can_fetch(USER_AGENT, url)


def _check_content_type(resp: httpx.Response, url: str) -> None:
    raw = resp.headers.get("Content-Type", "")
    content_type = raw.split(";", 1)[0].strip().lower()
    if content_type.startswith("text/") or content_type in ALLOWED_CONTENT_TYPES:
        return
    raise FetchPolicyError(f"Blocked Content-Type {content_type or '(missing)'}: {url}")


def polite_get(
    url: str,
    *,
    check_robots: bool = True,
    client: httpx.Client | None = None,
    max_bytes: int = DEFAULT_MAX_BYTES,
    resolver: Resolver = socket.getaddrinfo,
) -> str:
    owns_client = client is None
    http = client or httpx.Client(follow_redirects=False, timeout=15.0)
    current_url = url
    try:
        for hop in range(MAX_REDIRECTS + 1):
            parsed = _validate_url(current_url)
            _check_ssrf(parsed, resolver)
            if check_robots and not is_allowed_by_robots(current_url, http, resolver=resolver):
                raise FetchPolicyError(f"Blocked by robots.txt: {current_url}")

            with http.stream(
                "GET",
                current_url,
                headers={"User-Agent": USER_AGENT},
                follow_redirects=False,
            ) as resp:
                if resp.status_code in REDIRECT_STATUS_CODES:
                    location = resp.headers.get("Location")
                    if not location:
                        raise FetchPolicyError(
                            f"Redirect without Location (HTTP {resp.status_code}): {current_url}"
                        )
                    if hop >= MAX_REDIRECTS:
                        raise FetchPolicyError(f"Too many redirects (>{MAX_REDIRECTS}): {url}")
                    current_url = urljoin(current_url, location)
                    continue

                if resp.status_code in {429, 503}:
                    retry_after = resp.headers.get("Retry-After", "unknown")
                    raise FetchPolicyError(
                        f"Rate limited (HTTP {resp.status_code}, "
                        f"Retry-After={retry_after}): {current_url}"
                    )
                resp.raise_for_status()
                _check_content_type(resp, current_url)

                content_length = resp.headers.get("Content-Length")
                if content_length is not None:
                    try:
                        declared = int(content_length)
                    except ValueError:
                        declared = None
                    if declared is not None and declared > max_bytes:
                        raise FetchPolicyError(
                            f"Response too large (Content-Length={declared} "
                            f"> max_bytes={max_bytes}): {current_url}"
                        )

                body = bytearray()
                for chunk in resp.iter_bytes():
                    body.extend(chunk)
                    if len(body) > max_bytes:
                        raise FetchPolicyError(
                            f"Response exceeded max_bytes={max_bytes} while streaming: "
                            f"{current_url}"
                        )
                encoding = resp.encoding or "utf-8"
                return bytes(body).decode(encoding, errors="replace")

        # 理论上不可达：循环内要么 return 要么 raise
        raise FetchPolicyError(f"Too many redirects (>{MAX_REDIRECTS}): {url}")
    finally:
        if owns_client:
            http.close()
