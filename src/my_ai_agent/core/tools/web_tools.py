"""Web search and URL fetch tools with SSRF protection and prompt-injection isolation."""
from __future__ import annotations

import html
import ipaddress
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from my_ai_agent.core.security.permissions import ActionRisk
from my_ai_agent.core.tools.base import ToolResult, ToolSpec
from my_ai_agent.core.tools.desktop_tools import wrap_untrusted_data

DEFAULT_FETCH_CHARS = 12_000
MAX_FETCH_BYTES = 1_500_000
_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"


def validate_public_http_url(raw_url: str) -> str:
    """Validate an http(s) URL and block loopback, private, link-local, and reserved IPs (SSRF guard)."""
    url = str(raw_url or "").strip()
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme.casefold() not in {"http", "https"} or not parsed.netloc:
        raise ValueError("Only valid http:// or https:// URLs are allowed.")
    host = (parsed.hostname or "").strip()
    if not host:
        raise ValueError("URL is missing a hostname.")
    if host.casefold() in {"localhost", "localhost.localdomain"}:
        raise ValueError(f"Blocked local/private host: {host}")
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError as exc:
        raise ValueError(f"Could not resolve host '{host}': {exc}") from exc
    for info in infos:
        ip_str = info[4][0].split("%", 1)[0]
        try:
            ip = ipaddress.ip_address(ip_str)
        except ValueError:
            continue
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
            raise ValueError(f"Blocked private or non-public IP address ({ip}) for host '{host}'.")
    return url


def _html_to_text(raw_html: str) -> str:
    cleaned = re.sub(r"(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", raw_html)
    cleaned = re.sub(r"(?is)<br\s*/?>|</(p|div|li|tr|h[1-6])>", "\n", cleaned)
    cleaned = re.sub(r"(?is)<[^>]+>", " ", cleaned)
    cleaned = html.unescape(cleaned)
    lines = [" ".join(line.split()) for line in cleaned.splitlines()]
    return "\n".join(line for line in lines if line)


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate_public_http_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _fetch_text(url: str, timeout: float = 15.0) -> tuple[str, str]:
    validate_public_http_url(url)
    opener = urllib.request.build_opener(_SafeRedirectHandler())
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT, "Accept": "text/html,application/json,text/plain,*/*"})
    with opener.open(req, timeout=timeout) as resp:
        ctype = str(resp.headers.get("Content-Type", ""))
        raw = resp.read(MAX_FETCH_BYTES)
    return raw.decode("utf-8", errors="replace"), ctype


class WebSearchTool:
    """Search the web via DuckDuckGo HTML without an API key."""

    def __init__(self, fetch_fn=None) -> None:
        self._fetch_fn = fetch_fn or _fetch_text

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            "web_search",
            "Search the web for documentation, errors, libraries, or current info. Returns untrusted titles, URLs, and snippets.",
            ActionRisk.READ,
        )

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        query = str(arguments.get("query", "")).strip()
        if not query:
            return ToolResult(False, "query is required.")
        try:
            limit = max(1, min(10, int(arguments.get("max_results", 5))))
        except (TypeError, ValueError):
            limit = 5
        search_url = "https://lite.duckduckgo.com/lite/?q=" + urllib.parse.quote_plus(query)
        try:
            body, _ = self._fetch_fn(search_url)
        except Exception as exc:
            return ToolResult(False, f"Web search failed: {type(exc).__name__}: {exc}")

        results: list[str] = []
        link_re = re.compile(
            r'<a\b([^>]*\bclass=["\'][^"\']*(?:result-link|result__a)[^"\']*["\'][^>]*)>(.*?)</a>',
            re.I | re.S,
        )
        href_re = re.compile(r'\bhref=["\']([^"\']+)["\']', re.I)
        for idx, match in enumerate(link_re.finditer(body), 1):
            if idx > limit:
                break
            attrs, inner = match.group(1), match.group(2)
            href_m = href_re.search(attrs)
            if not href_m:
                continue
            raw_href = html.unescape(href_m.group(1))
            if raw_href.startswith("//"):
                raw_href = "https:" + raw_href
            if "uddg=" in raw_href:
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(raw_href).query)
                raw_href = qs.get("uddg", [raw_href])[0]
            title = " ".join(_html_to_text(inner).split())
            results.append(f"{idx}. {title}\n   URL: {raw_href}")

        if not results:
            return ToolResult(True, f"No web results found for: {query}", {"query": query, "count": 0})
        return ToolResult(
            True,
            wrap_untrusted_data(f"web_search:{query}", "\n\n".join(results)),
            {"query": query, "count": len(results)},
        )


class FetchUrlTool:
    """Fetch a public http(s) web page and extract readable text (SSRF-safe, wrapped as untrusted data)."""

    def __init__(self, fetch_fn=None) -> None:
        self._fetch_fn = fetch_fn or _fetch_text

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            "fetch_url",
            "Fetch and read text content from a public http(s) URL (documentation, GitHub README, API reference).",
            ActionRisk.READ,
        )

    def execute(self, arguments: dict[str, Any]) -> ToolResult:
        url = str(arguments.get("url", "")).strip()
        if not url:
            return ToolResult(False, "url is required.")
        try:
            max_chars = max(500, min(40_000, int(arguments.get("max_chars", DEFAULT_FETCH_CHARS))))
        except (TypeError, ValueError):
            max_chars = DEFAULT_FETCH_CHARS
        try:
            validate_public_http_url(url)
            body, ctype = self._fetch_fn(url)
        except Exception as exc:
            return ToolResult(False, f"Could not fetch URL: {type(exc).__name__}: {exc}")

        text = _html_to_text(body) if "html" in ctype.casefold() or "<html" in body[:500].casefold() else body
        if len(text) > max_chars:
            text = text[:max_chars] + f"\n\n… [truncated at {max_chars} chars]"
        return ToolResult(True, wrap_untrusted_data(url, text), {"url": url, "chars": len(text)})
