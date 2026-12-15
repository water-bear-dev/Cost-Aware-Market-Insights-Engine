"""Deep Research MCP server providing DuckDuckGo, SEC EDGAR, ASX, and financial tools."""

from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET
from typing import Any
from urllib.parse import parse_qs, quote_plus, unquote, urlparse

import httpx
import structlog
import yfinance as yf
from lxml import html as lxml_html

from src.config import settings

try:
    from mcp.server.mcpserver import MCPServer as _MCPServerClass
    _IS_MCP_V2 = True
except ImportError:
    from mcp.server.fastmcp import FastMCP as _MCPServerClass
    _IS_MCP_V2 = False

logger = structlog.get_logger(__name__)

mcp = _MCPServerClass("Deep Research")

_BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)

_SEC_CIK_CACHE: dict[str, str] = {}


def unwrap_ddg_url(raw_url: str) -> str:
    """Unwrap DuckDuckGo `/l/?uddg=...` redirect links into clean target URLs."""
    if not raw_url:
        return ""
    if raw_url.startswith("//"):
        raw_url = "https:" + raw_url
    parsed = urlparse(raw_url)
    if "duckduckgo.com" in parsed.netloc and parsed.path.startswith("/l/"):
        qs = parse_qs(parsed.query)
        uddg = qs.get("uddg")
        if uddg and uddg[0]:
            return unquote(uddg[0])
    return raw_url


def parse_ddg_html(html_text: str, max_results: int = 5, source: str = "duckduckgo_web") -> list[dict]:
    """Parse DuckDuckGo HTML search page into structured result dicts."""
    if not html_text:
        return []
    tree = lxml_html.fromstring(html_text)
    results: list[dict] = []
    seen_urls: set[str] = set()

    for node in tree.xpath("//*[contains(concat(' ', normalize-space(@class), ' '), ' result ')]"):
        classes = set((node.get("class") or "").split())
        if "result--ad" in classes:
            continue
        link_els = node.xpath(".//a[contains(concat(' ', normalize-space(@class), ' '), ' result__a ')]")
        if not link_els:
            continue
        link_el = link_els[0]
        title = " ".join(link_el.text_content().split()).strip()
        url = unwrap_ddg_url((link_el.get("href") or "").strip())
        if not title or not url or url in seen_urls:
            continue
        snippet_els = node.xpath(".//*[contains(concat(' ', normalize-space(@class), ' '), ' result__snippet ')]")
        snippet = " ".join(snippet_els[0].text_content().split()).strip() if snippet_els else ""
        seen_urls.add(url)
        results.append({
            "title": title,
            "url": url,
            "snippet": snippet,
            "source": source,
        })
        if len(results) >= max_results:
            break
    return results


def parse_google_news_rss(xml_text: str, max_results: int = 5) -> list[dict]:
    """Parse Google News RSS XML into structured news items."""
    if not xml_text:
        return []
    root = ET.fromstring(xml_text)
    results: list[dict] = []
    for item in root.findall(".//item"):
        title_el = item.find("title")
        link_el = item.find("link")
        pub_el = item.find("pubDate")
        source_el = item.find("source")
        title = (title_el.text or "").strip() if title_el is not None else ""
        url = (link_el.text or "").strip() if link_el is not None else ""
        if not title or not url:
            continue
        source_name = (source_el.text or "").strip() if source_el is not None else ""
        results.append({
            "title": title,
            "url": url,
            "snippet": f"Source: {source_name}" if source_name else "",
            "published": (pub_el.text or "").strip() if pub_el is not None else "",
            "source": "news",
        })
        if len(results) >= max_results:
            break
    return results


def extract_clean_text(html_text: str, max_chars: int = 2500) -> tuple[str, str]:
    """Extract (title, clean_body_excerpt) from an HTML document."""
    if not html_text:
        return "", ""
    tree = lxml_html.fromstring(html_text)
    title_els = tree.xpath("//title")
    title = " ".join(title_els[0].text_content().split()).strip() if title_els else ""
    for tag in tree.xpath("//script | //style | //nav | //footer | //noscript"):
        parent = tag.getparent()
        if parent is not None:
            parent.remove(tag)
    body_els = tree.xpath("//body")
    target = body_els[0] if body_els else tree
    text = re.sub(r"\s+", " ", target.text_content()).strip()
    if len(text) > max_chars:
        text = text[:max_chars].rstrip() + "..."
    return title, text


def extract_sec_filings_from_submissions(
    ticker: str,
    cik_str: str,
    submissions: dict[str, Any],
    forms: list[str],
    limit: int = 5,
) -> list[dict]:
    """Extract matching SEC filings from a data.sec.gov submissions JSON payload."""
    recent = (submissions.get("filings") or {}).get("recent") or {}
    form_list = recent.get("form") or []
    filing_dates = recent.get("filingDate") or []
    report_dates = recent.get("reportDate") or []
    accession_numbers = recent.get("accessionNumber") or []
    primary_docs = recent.get("primaryDocument") or []
    descriptions = recent.get("primaryDocDescription") or []

    allowed = {f.upper() for f in forms}
    cik_int = str(int(cik_str))
    results: list[dict] = []

    for idx, form_val in enumerate(form_list):
        if str(form_val).upper() not in allowed:
            continue
        acc = accession_numbers[idx] if idx < len(accession_numbers) else ""
        doc = primary_docs[idx] if idx < len(primary_docs) else ""
        acc_clean = acc.replace("-", "")
        filing_url = (
            f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{acc_clean}/{doc}"
            if acc_clean and doc
            else f"https://www.sec.gov/edgar/browse/?CIK={cik_str}"
        )
        results.append({
            "ticker": ticker.upper(),
            "form": str(form_val),
            "filing_date": filing_dates[idx] if idx < len(filing_dates) else "",
            "report_date": report_dates[idx] if idx < len(report_dates) else "",
            "description": descriptions[idx] if idx < len(descriptions) else "",
            "url": filing_url,
            "source": "sec_edgar",
        })
        if len(results) >= limit:
            break
    return results


def parse_asx_announcements_json(code: str, payload: Any, limit: int = 5) -> list[dict]:
    """Normalize ASX announcements endpoint payload into structured dicts."""
    items = payload.get("data", []) if isinstance(payload, dict) else (payload if isinstance(payload, list) else [])
    results: list[dict] = []
    for item in items[:limit]:
        if not isinstance(item, dict):
            continue
        title = str(item.get("header") or item.get("title") or "").strip()
        url = str(item.get("url") or "").strip()
        if not url and item.get("document_release_id"):
            url = f"https://www.asx.com.au/asx/statistics/displayAnnouncement.do?display=pdf&idsId={item['document_release_id']}"
        if not url:
            url = f"https://www.asx.com.au/markets/company/{code.lower()}"
        if not title:
            continue
        results.append({
            "ticker": f"{code}.AX",
            "title": title,
            "published": str(item.get("document_date") or item.get("release_date") or ""),
            "market_sensitive": bool(item.get("market_sensitive", False)),
            "url": url,
            "source": "asx",
        })
    return results


@mcp.tool()
def search_web_ddg(query: str, max_results: int = 5) -> list[dict]:
    """Search the web via DuckDuckGo HTML and return titles, URLs, and snippets."""
    try:
        resp = httpx.get(
            "https://html.duckduckgo.com/html/",
            params={"q": query},
            headers={"User-Agent": _BROWSER_USER_AGENT},
            timeout=10.0,
            follow_redirects=True,
        )
        resp.raise_for_status()
        return parse_ddg_html(resp.text, max_results=max_results, source="duckduckgo_web")
    except Exception as exc:
        logger.warning("DuckDuckGo web search failed", query=query, error=str(exc))
        return []


@mcp.tool()
def search_news_ddg(query: str, max_results: int = 5) -> list[dict]:
    """Search recent news via DuckDuckGo and Google News RSS, deduplicated by URL."""
    combined: list[dict] = []
    seen_urls: set[str] = set()

    try:
        ddg_resp = httpx.get(
            "https://html.duckduckgo.com/html/",
            params={"q": f"{query} news"},
            headers={"User-Agent": _BROWSER_USER_AGENT},
            timeout=10.0,
            follow_redirects=True,
        )
        ddg_resp.raise_for_status()
        for item in parse_ddg_html(ddg_resp.text, max_results=max_results, source="news"):
            if item["url"] not in seen_urls:
                seen_urls.add(item["url"])
                item["published"] = ""
                combined.append(item)
    except Exception as exc:
        logger.warning("DuckDuckGo news query failed", query=query, error=str(exc))

    if len(combined) < max_results:
        try:
            rss_url = f"https://news.google.com/rss/search?q={quote_plus(query)}&hl=en-US&gl=US&ceid=US:en"
            rss_resp = httpx.get(
                rss_url,
                headers={"User-Agent": _BROWSER_USER_AGENT},
                timeout=10.0,
                follow_redirects=True,
            )
            rss_resp.raise_for_status()
            for item in parse_google_news_rss(rss_resp.text, max_results=max_results):
                if item["url"] not in seen_urls:
                    seen_urls.add(item["url"])
                    combined.append(item)
                if len(combined) >= max_results:
                    break
        except Exception as exc:
            logger.warning("Google News RSS fallback failed", query=query, error=str(exc))

    return combined[:max_results]


@mcp.tool()
def fetch_page_excerpt(url: str, max_chars: int = 2500) -> dict:
    """Fetch a web page and extract clean readable text up to max_chars."""
    try:
        resp = httpx.get(
            url,
            headers={"User-Agent": _BROWSER_USER_AGENT},
            timeout=10.0,
            follow_redirects=True,
        )
        resp.raise_for_status()
        content_type = (resp.headers.get("content-type") or "").lower()
        if content_type and "html" not in content_type and "text/" not in content_type:
            return {"url": url, "title": "", "excerpt": "", "status": "unsupported_content_type"}
        title, excerpt = extract_clean_text(resp.text, max_chars=max_chars)
        return {"url": url, "title": title, "excerpt": excerpt, "status": "success"}
    except Exception as exc:
        logger.warning("Failed to fetch page excerpt", url=url, error=str(exc))
        return {"url": url, "title": "", "excerpt": "", "status": f"error: {exc}"}


def _resolve_sec_cik(ticker: str) -> str:
    clean = ticker.upper().strip()
    if clean in _SEC_CIK_CACHE:
        return _SEC_CIK_CACHE[clean]

    resp = httpx.get(
        "https://www.sec.gov/files/company_tickers.json",
        headers={"User-Agent": settings.sec_user_agent},
        timeout=10.0,
    )
    resp.raise_for_status()
    data = resp.json()
    for entry in data.values():
        t_sym = str(entry.get("ticker", "")).upper().strip()
        cik_val = entry.get("cik_str")
        if t_sym and cik_val is not None:
            _SEC_CIK_CACHE[t_sym] = f"{int(cik_val):010d}"
    return _SEC_CIK_CACHE.get(clean, "")


@mcp.tool()
def fetch_sec_filings(ticker: str, forms: list[str] | None = None, limit: int = 5) -> list[dict]:
    """Fetch recent SEC EDGAR filings (10-K, 10-Q, 8-K) for a US ticker."""
    target_forms = forms or ["10-K", "10-Q", "8-K"]
    clean_ticker = ticker.upper().strip()
    if clean_ticker.endswith(".AX"):
        return []
    try:
        cik_padded = _resolve_sec_cik(clean_ticker)
        if not cik_padded:
            return []
        resp = httpx.get(
            f"https://data.sec.gov/submissions/CIK{cik_padded}.json",
            headers={"User-Agent": settings.sec_user_agent},
            timeout=10.0,
        )
        resp.raise_for_status()
        return extract_sec_filings_from_submissions(
            clean_ticker,
            cik_padded,
            resp.json(),
            target_forms,
            limit=limit,
        )
    except Exception as exc:
        logger.warning("SEC EDGAR lookup failed", ticker=clean_ticker, error=str(exc))
        return []


@mcp.tool()
def fetch_asx_announcements(ticker: str, limit: int = 5) -> list[dict]:
    """Fetch recent ASX company announcements with DuckDuckGo fallback."""
    code = ticker.upper().strip()
    if code.endswith(".AX"):
        code = code[:-3]
    try:
        resp = httpx.get(
            f"https://www.asx.com.au/asx/1/company/{code}/announcements",
            params={"count": limit, "market_sensitive": "false"},
            headers={
                "User-Agent": _BROWSER_USER_AGENT,
                "Accept": "application/json",
            },
            timeout=10.0,
            follow_redirects=True,
        )
        if resp.status_code == 200:
            parsed = parse_asx_announcements_json(code, resp.json(), limit=limit)
            if parsed:
                return parsed
    except Exception as exc:
        logger.warning("ASX announcements API failed, falling back to DDG", code=code, error=str(exc))

    ddg_results = search_web_ddg(f"site:asx.com.au {code} announcement", max_results=limit)
    return [
        {
            "ticker": f"{code}.AX",
            "title": item["title"],
            "published": "",
            "market_sensitive": False,
            "url": item["url"],
            "source": "asx",
            "snippet": item.get("snippet", ""),
        }
        for item in ddg_results
    ]


@mcp.tool()
def fetch_financial_snapshot(ticker: str) -> dict:
    """Fetch fundamental valuation, profitability, and price snapshot via yfinance."""
    clean = ticker.upper().strip()
    try:
        t = yf.Ticker(clean)
        info = t.info or {}
        fast = getattr(t, "fast_info", None)
        current_price = (
            info.get("currentPrice")
            or info.get("regularMarketPrice")
            or (getattr(fast, "last_price", None) if fast else None)
        )
        return {
            "ticker": clean,
            "company_name": info.get("shortName") or info.get("longName") or clean,
            "currency": info.get("currency") or "USD",
            "current_price": current_price,
            "market_cap": info.get("marketCap"),
            "pe_ratio": info.get("trailingPE"),
            "forward_pe": info.get("forwardPE"),
            "eps_ttm": info.get("trailingEps"),
            "revenue_growth": info.get("revenueGrowth"),
            "profit_margins": info.get("profitMargins"),
            "operating_margins": info.get("operatingMargins"),
            "debt_to_equity": info.get("debtToEquity"),
            "fifty_two_week_high": info.get("fiftyTwoWeekHigh"),
            "fifty_two_week_low": info.get("fiftyTwoWeekLow"),
            "sector": info.get("sector"),
            "industry": info.get("industry"),
            "source": "yfinance",
        }
    except Exception as exc:
        logger.warning("Financial snapshot fetch failed", ticker=clean, error=str(exc))
        return {"ticker": clean, "error": str(exc), "source": "yfinance"}


TOOL_REGISTRY = {
    "search_web_ddg": search_web_ddg,
    "search_news_ddg": search_news_ddg,
    "fetch_page_excerpt": fetch_page_excerpt,
    "fetch_sec_filings": fetch_sec_filings,
    "fetch_asx_announcements": fetch_asx_announcements,
    "fetch_financial_snapshot": fetch_financial_snapshot,
}


if __name__ == "__main__":
    transport = os.getenv("FASTMCP_TRANSPORT", "stdio")
    host = os.getenv("FASTMCP_HOST", "0.0.0.0")
    port = int(os.getenv("FASTMCP_PORT", "8011"))
    if transport == "sse":
        if _IS_MCP_V2:
            mcp.run(transport="sse", host=host, port=port)
        else:
            mcp.settings.host = host
            mcp.settings.port = port
            mcp.run(transport="sse")
    else:
        mcp.run(transport=transport)
