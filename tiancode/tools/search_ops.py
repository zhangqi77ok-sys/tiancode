"""Read-only web search: Tavily API when TAVILY_API_KEY is set, otherwise DuckDuckGo HTML results."""

import os
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any, List, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlparse

import httpx

DEFAULT_SEARCH_RESULTS = 5
MAX_SEARCH_RESULTS = 10
MAX_QUERY_CHARS = 400
SEARCH_TIMEOUT_SECONDS = 15
MAX_SNIPPET_CHARS = 300
TAVILY_ENDPOINT = "https://api.tavily.com/search"
DDG_ENDPOINT = "https://html.duckduckgo.com/html/"
_USER_AGENT = "Mozilla/5.0 (compatible; TianCode/0.1; +read-only search)"
_CHALLENGE_MARKERS = ("anomaly-modal", "challenge-form", "detected unusual", "captcha")


@dataclass(frozen=True)
class SearchHit:
    """One normalized search result."""

    title: str
    url: str
    snippet: str


class SearchBlockedError(RuntimeError):
    """The search provider answered with a human-verification page; it is reported, never bypassed."""


class _DdgResultParser(HTMLParser):
    """Collect result__a titles/links and result__snippet texts from DuckDuckGo HTML."""

    def __init__(self) -> None:
        super().__init__()
        self.hits: List[List[str]] = []
        self._mode: Optional[str] = None
        self._buf: List[str] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        if tag != "a":
            return
        attr = dict(attrs)
        classes = (attr.get("class") or "").split()
        if "result__a" in classes:
            self.hits.append([attr.get("href") or "", "", ""])
            self._mode, self._buf = "title", []
        elif "result__snippet" in classes and self.hits:
            self._mode, self._buf = "snippet", []

    def handle_data(self, data: str) -> None:
        if self._mode:
            self._buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag != "a" or not self._mode or not self.hits:
            return
        text = " ".join("".join(self._buf).split())
        self.hits[-1][1 if self._mode == "title" else 2] = text
        self._mode = None


def _decode_ddg_url(href: str) -> str:
    """Unwrap DuckDuckGo /l/?uddg= redirect links into the real target URL."""
    url = f"https:{href}" if href.startswith("//") else href
    parsed = urlparse(url)
    if parsed.netloc.endswith("duckduckgo.com") and parsed.path.startswith("/l/"):
        target = parse_qs(parsed.query).get("uddg", [""])[0]
        return unquote(target) if target else url
    return url


def parse_ddg_html(page: str, max_results: int) -> List[SearchHit]:
    """Parse DuckDuckGo HTML; raise SearchBlockedError on a verification page."""
    lowered = page.lower()
    if any(marker in lowered for marker in _CHALLENGE_MARKERS) and "result__a" not in lowered:
        raise SearchBlockedError("DuckDuckGo 返回了人机验证页面")
    parser = _DdgResultParser()
    parser.feed(page)
    hits: List[SearchHit] = []
    for href, title, snippet in parser.hits:
        url = _decode_ddg_url(href)
        # 过滤广告跳转链接，只保留真实结果
        if not url.startswith(("http://", "https://")) or "duckduckgo.com/y.js" in url:
            continue
        hits.append(SearchHit(title or url, url, snippet[:MAX_SNIPPET_CHARS]))
        if len(hits) >= max_results:
            break
    return hits


def search_duckduckgo(query: str, max_results: int, client: Any) -> List[SearchHit]:
    resp = client.post(DDG_ENDPOINT, data={"q": query}, headers={"User-Agent": _USER_AGENT})
    if resp.status_code in (202, 403, 429):
        raise SearchBlockedError(f"DuckDuckGo 拒绝了请求 (HTTP {resp.status_code})")
    resp.raise_for_status()
    return parse_ddg_html(resp.text, max_results)


def search_tavily(query: str, max_results: int, api_key: str, client: Any) -> List[SearchHit]:
    resp = client.post(
        TAVILY_ENDPOINT,
        json={"api_key": api_key, "query": query, "max_results": max_results, "search_depth": "basic"},
        headers={"Authorization": f"Bearer {api_key}", "User-Agent": _USER_AGENT},
    )
    resp.raise_for_status()
    items = resp.json().get("results") or []
    return [
        SearchHit(str(it.get("title") or it.get("url")), str(it.get("url")), str(it.get("content") or "")[:MAX_SNIPPET_CHARS])
        for it in items[:max_results]
        if isinstance(it, dict) and it.get("url")
    ]


def format_hits(query: str, hits: List[SearchHit], provider: str) -> str:
    if not hits:
        return f"🔎 [{provider}] 未搜索到与 '{query}' 相关的结果。"
    lines = [f"🔎 [{provider}] '{query}' 共 {len(hits)} 条结果（可用 web_fetch 打开链接阅读全文）："]
    for i, hit in enumerate(hits, start=1):
        lines.append(f"{i}. {hit.title}\n   {hit.url}" + (f"\n   {hit.snippet}" if hit.snippet else ""))
    return "\n".join(lines)


def _env_proxy() -> Optional[str]:
    """Read the outbound proxy from standard environment variables."""
    for key in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy"):
        value = os.environ.get(key, "").strip()
        if value:
            return value
    return None


def _build_search_client() -> httpx.Client:
    """Search targets are fixed public hosts: honor the proxy explicitly but skip NO_PROXY parsing,
    which crashes httpx on IPv6 entries such as '::1'."""
    return httpx.Client(timeout=SEARCH_TIMEOUT_SECONDS, follow_redirects=True, trust_env=False, proxy=_env_proxy())


def web_search_text(query: str, max_results: int = DEFAULT_SEARCH_RESULTS, http_client: Any = None) -> str:
    """Run a search with the configured provider and return formatted, model-ready text."""
    q = (query or "").strip()
    if not q:
        return "❌ 搜索关键词不能为空。"
    if len(q) > MAX_QUERY_CHARS:
        return f"❌ 搜索关键词过长（上限 {MAX_QUERY_CHARS} 字符），请精简后重试。"
    count = max(1, min(int(max_results), MAX_SEARCH_RESULTS))
    api_key = os.environ.get("TAVILY_API_KEY", "").strip()
    provider = "Tavily" if api_key else "DuckDuckGo"
    try:
        client_cm = http_client if http_client is not None else _build_search_client()
        with client_cm as client:
            hits = search_tavily(q, count, api_key, client) if api_key else search_duckduckgo(q, count, client)
    except SearchBlockedError as exc:
        return f"❌ {exc}（未尝试绕过）。请稍后重试，或配置环境变量 TAVILY_API_KEY 改用 Tavily 搜索。"
    except Exception as exc:
        return f"❌ {provider} 搜索失败: {type(exc).__name__}: {exc}"
    return format_hits(q, hits, provider)
