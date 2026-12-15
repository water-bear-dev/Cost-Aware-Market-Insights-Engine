import yfinance as yf
from datetime import datetime
import hashlib
import structlog
from decimal import Decimal
import json
import httpx
import xml.etree.ElementTree as ET

"""
Real-time Market Data Ingestion Service.

This module manages high-frequency data retrieval for active portfolio tracking.
It is optimized for low-latency updates and enforces a decoupled architecture 
to separate active watchlist assets from the broader analytical universe.
"""

from src.config import settings
from src.clients.dynamo import get_table

logger = structlog.get_logger(__name__)

_HEADLINES_CACHE_TTL_SECONDS = 1200  # 20 minutes
_GOOGLE_NEWS_COOLDOWN_SECONDS = 900  # 15 minutes backoff on 429
_headlines_cache: dict[tuple[str, int], tuple[float, list[dict]]] = {}
_google_news_cooldown_until: float = 0.0

def fetch_headlines(ticker: str, max_count: int = 5) -> list[dict]:
    """
    Fetches the latest news headlines for a specific ticker.

    Aggregates news from Google News RSS with a fallback to Yahoo Finance News.
    Ensures that investment theses are grounded in real-time market catalysts.

    Args:
        ticker (str): The ticker symbol.
        max_count (int): Maximum number of headlines to retrieve.

    Returns:
        list[dict]: A list of headline objects containing titles, URLs, and source info.
    """
    import time as _time
    global _google_news_cooldown_until

    cache_key = (ticker.upper(), max_count)
    now = _time.time()
    cached = _headlines_cache.get(cache_key)
    if cached and (now - cached[0]) < _HEADLINES_CACHE_TTL_SECONDS:
        return list(cached[1])

    results = []

    try:
        import urllib.parse
        
        # Search query optimization for regional indices, commodities, and global tickers
        search_term = ticker
        t_upper = ticker.upper()
        
        # Translation map for international tickers
        global_search_terms = {
            "9984.T": "SoftBank Group",
            "7203.T": "Toyota",
            "6758.T": "Sony Group",
            "0700.HK": "Tencent",
            "9988.HK": "Alibaba",
            "3690.HK": "Meituan",
            "1299.HK": "AIA Group",
            "2318.HK": "Ping An",
            "1810.HK": "Xiaomi",
            "CBA.AX": "Commonwealth Bank Australia",
            "BHP.AX": "BHP Group",
            "CSL.AX": "CSL Limited",
            "NAB.AX": "National Australia Bank",
            "ANZ.AX": "ANZ Bank",
            "WBC.AX": "Westpac",
            "RIO.AX": "Rio Tinto",
            "WES.AX": "Wesfarmers",
            "MQG.AX": "Macquarie Group",
            "WOW.AX": "Woolworths Group",
            "FMG.AX": "Fortescue",
            "TLS.AX": "Telstra",
            "WDS.AX": "Woodside Energy",
            "XRO.AX": "Xero",
            "REH.AX": "Reece Group",
            "RELIANCE.NS": "Reliance Industries",
            "TCS.NS": "TCS Tata Consultancy",
            "HDFCBANK.NS": "HDFC Bank",
            "INFY.NS": "Infosys",
            "ICICIBANK.NS": "ICICI Bank",
            "RY.TO": "Royal Bank of Canada",
            "TD.TO": "TD Bank",
            "SHOP.TO": "Shopify",
            "CP.TO": "Canadian Pacific",
            "CNQ.TO": "Canadian Natural",
            "VOD.L": "Vodafone",
            "HSBA.L": "HSBC",
            "BP.L": "BP Energy",
            "SHEL.L": "Shell oil",
            "AZN.L": "AstraZeneca",
            "GSK.L": "GSK Pharma",
            "MC.PA": "LVMH",
            "OR.PA": "LOreal",
            "ASML.AS": "ASML",
            "SAP.DE": "SAP software"
        }
        
        if t_upper in global_search_terms:
            search_term = urllib.parse.quote_plus(global_search_terms[t_upper])
        elif t_upper == "^GSPC": search_term = "S%26P+500"
        elif t_upper == "^IXIC": search_term = "Nasdaq+Composite"
        elif t_upper == "^AXJO": search_term = "ASX+200"
        elif t_upper == "^N225": search_term = "Nikkei+225"
        elif t_upper == "^HSI": search_term = "Hang+Seng+Index"
        elif t_upper == "^STOXX50E": search_term = "Euro+Stoxx+50"
        elif t_upper == "^FTSE": search_term = "FTSE+100"
        elif t_upper == "^GDAXI": search_term = "DAX+Index"
        elif t_upper == "^GSPTSE": search_term = "TSX+Composite"
        elif t_upper == "GC=F": search_term = "Gold+price"
        elif t_upper == "SI=F": search_term = "Silver+price"
        elif t_upper == "HG=F": search_term = "Copper+price"
        elif t_upper == "PL=F": search_term = "Platinum+price"
        elif t_upper == "PA=F": search_term = "Palladium+price"
        elif t_upper == "CL=F": search_term = "Crude+Oil+price"
        else:
            if "." in ticker:
                parts = ticker.split(".")
                prefix = parts[0]
                if not prefix.isdigit():
                    search_term = urllib.parse.quote_plus(f"{prefix} stock")
                else:
                    search_term = urllib.parse.quote_plus(f"{ticker} stock")
            else:
                search_term = f"{ticker}+stock"

        if now >= _google_news_cooldown_until:
            url = f"https://news.google.com/rss/search?q={search_term}&hl=en-US&gl=US&ceid=US:en"
            response = httpx.get(
                url,
                headers={"User-Agent": "Mozilla/5.0 (compatible; MarketInsightsEngine/1.0)"},
                timeout=5.0,
            )
            if response.status_code == 429:
                _google_news_cooldown_until = _time.time() + _GOOGLE_NEWS_COOLDOWN_SECONDS
                logger.warning("Google News RSS rate-limited (429); cooling down", cooldown_seconds=_GOOGLE_NEWS_COOLDOWN_SECONDS)
            else:
                response.raise_for_status()

                root = ET.fromstring(response.text)
                items = root.findall('.//item')
                
                for item in items[:max_count]:
                    title_el = item.find('title')
                    link_el = item.find('link')
                    source_el = item.find('source')
                    pubdate_el = item.find('pubDate')
                    
                    title = title_el.text if title_el is not None else ''
                    link = link_el.text if link_el is not None else ''
                    source = source_el.text if source_el is not None else ''
                    pubdate = pubdate_el.text if pubdate_el is not None else ''
                    
                    if title:
                        results.append({
                            'title': title,
                            'url': link,
                            'source': source,
                            'published': pubdate
                        })
                # Explicitly sort by publication date (newest first)
                from email.utils import parsedate_to_datetime
                def parse_date(art):
                    try:
                        # Standard RSS date format
                        return parsedate_to_datetime(art["published"])
                    except:
                        return datetime.min
                
                results.sort(key=parse_date, reverse=True)

    except Exception as e:
        logger.error("Failed to fetch Google News RSS", ticker=ticker, error=str(e))
    
    # Fallback to yfinance news if Google News returned nothing or is in cooldown
    if not results:
        try:
            t = yf.Ticker(ticker)
            news = t.news or []
            for n in news[:max_count]:
                # Support both newer yfinance (>=0.2.50 nested 'content') and legacy flat schemas
                content = n.get('content') if isinstance(n.get('content'), dict) else None
                if content:
                    title = content.get('title', '')
                    url_obj = content.get('canonicalUrl') or content.get('clickThroughUrl') or {}
                    link = url_obj.get('url', '') if isinstance(url_obj, dict) else ''
                    provider = content.get('provider') or {}
                    source = provider.get('displayName', '') if isinstance(provider, dict) else ''
                    pubdate = content.get('pubDate', '')
                else:
                    title = n.get('title', '')
                    link = n.get('link', '')
                    source = n.get('publisher', '')
                    pubdate = ''
                if title:
                    results.append({
                        'title': title,
                        'url': link,
                        'source': source,
                        'published': pubdate
                    })
        except Exception:
            pass

    if results:
        _headlines_cache[cache_key] = (_time.time(), list(results))
    
    return results


import pytz
from datetime import datetime, time as dt_time, timedelta
import typing

def get_market_status_desc(ticker_symbol: str, exchange: str = "") -> dict:
    """
    Determine the current status of a market (Open, Lunch, Closed) and calculate
    descriptive text indicating time remaining until the next state transition.
    Also returns rich pre-calculated timeline segments in percentage points.
    """
    now_utc = datetime.now(pytz.utc)
    
    # 1. Map timezone & schedule
    tz_name = "US/Eastern"
    open_time = dt_time(9, 30)
    close_time = dt_time(16, 0)
    lunch_break = None
    
    t = ticker_symbol.upper()
    e = (exchange or "").upper()
    is_futures = t.endswith("=F") or any(x in e for x in ["NYMEX", "COMEX", "CME"])
    
    if is_futures:
        tz_name = "US/Eastern"
        # Futures are generally traded 23 hours/day Monday-Friday
        open_time = dt_time(18, 0) # 6:00 PM (Start of trading day on previous calendar day)
        close_time = dt_time(17, 0) # 5:00 PM
    elif t.endswith(".AX") or t == "^AXJO" or any(x in e for x in ["ASX", "AUSTRALIA"]):
        tz_name = "Australia/Sydney"
        open_time = dt_time(10, 0)
        close_time = dt_time(16, 0)
    elif t.endswith(".L") or t == "^FTSE" or any(x in e for x in ["LSE", "LONDON", "FTSE"]):
        tz_name = "Europe/London"
        open_time = dt_time(8, 0)
        close_time = dt_time(16, 30)
    elif t.endswith(".T") or t == "^N225" or any(x in e for x in ["TSE", "TOKYO", "TYO"]):
        tz_name = "Asia/Tokyo"
        open_time = dt_time(9, 0)
        close_time = dt_time(15, 30)
        lunch_break = (dt_time(11, 30), dt_time(12, 30))
    elif t.endswith(".HK") or t == "^HSI" or any(x in e for x in ["HKEX", "HONG KONG", "HKG"]):
        tz_name = "Asia/Hong_Kong"
        open_time = dt_time(9, 30)
        close_time = dt_time(16, 0)
        lunch_break = (dt_time(12, 0), dt_time(13, 0))
    elif t.endswith(".PA") or t.endswith(".AS") or t.endswith(".BR") or t == "^STOXX50E" or any(x in e for x in ["EURONEXT", "PARIS", "AMSTERDAM"]):
        tz_name = "Europe/Paris"
        open_time = dt_time(9, 0)
        close_time = dt_time(17, 30)
    elif t.endswith(".DE") or t == "^GDAXI" or any(x in e for x in ["XETRA", "GERMANY", "DAX", "BERLIN"]):
        tz_name = "Europe/Berlin"
        open_time = dt_time(9, 0)
        close_time = dt_time(17, 30)
    elif t.endswith(".TO") or t == "^GSPTSE" or any(x in e for x in ["TSX", "TORONTO", "CANADA"]):
        tz_name = "America/Toronto"
        open_time = dt_time(9, 30)
        close_time = dt_time(16, 0)
        
    local_tz = pytz.timezone(tz_name)
    local_now = now_utc.astimezone(local_tz)
    
    weekday = local_now.weekday()
    current_time = local_now.time()
    is_weekend = weekday >= 5
    
    def format_diff(delta: timedelta) -> str:
        total_seconds = int(delta.total_seconds())
        hours = total_seconds // 3600
        minutes = (total_seconds % 3600) // 60
        if hours > 0:
            hr_str = "hour" if hours == 1 else "hours"
            min_str = "minute" if minutes == 1 else "minutes"
            if minutes > 0:
                return f"{hours} {hr_str} and {minutes} {min_str}"
            return f"{hours} {hr_str}"
        else:
            min_str = "minute" if minutes == 1 else "minutes"
            display_mins = max(1, minutes)
            return f"{display_mins} {min_str}"

    # Calculate pre-calculated timeline segments in percentage points
    def time_to_mins(tm) -> int:
        return tm.hour * 60 + tm.minute

    open_mins = time_to_mins(open_time)
    close_mins = time_to_mins(close_time)
    current_mins = time_to_mins(current_time)
    
    open_pct = round((open_mins / 1440) * 100, 2)
    close_pct = round((close_mins / 1440) * 100, 2)
    current_pct = round((current_mins / 1440) * 100, 2)
    
    segments = []
    if is_futures:
        # Standard futures: open 00:00 to 17:00 and 18:00 to 24:00 daily
        segments.append({"start_pct": 0.0, "end_pct": round((1020 / 1440) * 100, 2), "type": "active"}) # 17:00
        segments.append({"start_pct": round((1080 / 1440) * 100, 2), "end_pct": 100.0, "type": "active"}) # 18:00
    elif lunch_break:
        l_start, l_end = lunch_break
        l_start_mins = time_to_mins(l_start)
        l_end_mins = time_to_mins(l_end)
        segments.append({"start_pct": open_pct, "end_pct": round((l_start_mins / 1440) * 100, 2), "type": "active"})
        segments.append({"start_pct": round((l_start_mins / 1440) * 100, 2), "end_pct": round((l_end_mins / 1440) * 100, 2), "type": "lunch"})
        segments.append({"start_pct": round((l_end_mins / 1440) * 100, 2), "end_pct": close_pct, "type": "active"})
    else:
        segments.append({"start_pct": open_pct, "end_pct": close_pct, "type": "active"})

    timeline_data = {
        "timezone_name": tz_name,
        "current_local_time": local_now.strftime("%H:%M"),
        "current_pct": current_pct,
        "segments": segments
    }

    # Futures Specific Evaluation
    if is_futures:
        # Closed from Friday 5:00 PM EST to Sunday 6:00 PM EST
        is_closed = (weekday == 4 and current_time >= dt_time(17, 0)) or \
                    (weekday == 5) or \
                    (weekday == 6 and current_time < dt_time(18, 0))
        is_maintenance = (not is_closed and current_time >= dt_time(17, 0) and current_time < dt_time(18, 0))
        
        if is_closed:
            days_to_sunday = 6 - weekday
            if weekday == 6:
                days_to_sunday = 0
            reopen_date = local_now + timedelta(days=days_to_sunday)
            reopen_date = reopen_date.replace(hour=18, minute=0, second=0, microsecond=0)
            diff = reopen_date - local_now
            return {
                "status": "Closed",
                "message": f"opening in {format_diff(diff)}",
                "market_timeline": timeline_data
            }
        elif is_maintenance:
            reopen_date = local_now.replace(hour=18, minute=0, second=0, microsecond=0)
            diff = reopen_date - local_now
            return {
                "status": "Closed",
                "message": f"re-opening in {format_diff(diff)}",
                "market_timeline": timeline_data
            }
        else:
            close_date = local_now.replace(hour=17, minute=0, second=0, microsecond=0)
            if current_time >= dt_time(17, 0):
                close_date += timedelta(days=1)
            diff = close_date - local_now
            return {
                "status": "Open",
                "message": f"closing in {format_diff(diff)}",
                "market_timeline": timeline_data
            }

    # Check if LUNCH
    if not is_weekend and lunch_break:
        l_start, l_end = lunch_break
        if current_time >= l_start and current_time < l_end:
            target_dt = local_now.replace(hour=l_end.hour, minute=l_end.minute, second=0, microsecond=0)
            diff = target_dt - local_now
            return {
                "status": "Lunch",
                "message": f"re-opening in {format_diff(diff)}",
                "market_timeline": timeline_data
            }

    # Check if OPEN
    is_open_time = (current_time >= open_time and current_time < close_time)
    if not is_weekend and is_open_time:
        if lunch_break and current_time < lunch_break[0]:
            l_start = lunch_break[0]
            target_dt = local_now.replace(hour=l_start.hour, minute=l_start.minute, second=0, microsecond=0)
            diff = target_dt - local_now
            return {
                "status": "Open",
                "message": f"closing for lunch in {format_diff(diff)}",
                "market_timeline": timeline_data
            }
        else:
            target_dt = local_now.replace(hour=close_time.hour, minute=close_time.minute, second=0, microsecond=0)
            diff = target_dt - local_now
            return {
                "status": "Open",
                "message": f"closing in {format_diff(diff)}",
                "market_timeline": timeline_data
            }

    # Market is CLOSED.
    check_date = local_now
    if current_time >= close_time:
        check_date += timedelta(days=1)
        check_date = check_date.replace(hour=open_time.hour, minute=open_time.minute, second=0, microsecond=0)
    else:
        check_date = check_date.replace(hour=open_time.hour, minute=open_time.minute, second=0, microsecond=0)
        
    while check_date.weekday() >= 5:
        check_date += timedelta(days=1)
        check_date = check_date.replace(hour=open_time.hour, minute=open_time.minute, second=0, microsecond=0)
        
    diff = check_date - local_now
    return {
        "status": "Closed",
        "message": f"opening in {format_diff(diff)}",
        "market_timeline": timeline_data
    }

def is_market_open(ticker_symbol: str, exchange: str = "") -> typing.Union[bool, str]:
    """
    Check if a market is currently open based on ticker suffix or exchange name.
    Accounts for major global exchanges and their specific timezones/hours.
    """
    now_utc = datetime.now(pytz.utc)
    t = ticker_symbol.upper()
    e = (exchange or "").upper()
    is_futures = t.endswith("=F") or any(x in e for x in ["NYMEX", "COMEX", "CME"])
    
    # 1. Map Ticker Suffix/Exchange to Timezone & Hours
    # Default: US Markets (NYSE/NASDAQ)
    tz_name = "US/Eastern"
    open_time = dt_time(9, 30)
    close_time = dt_time(16, 0)
    lunch_break = None # (start, end)
    
    if is_futures:
        tz_name = "US/Eastern"
    elif t.endswith(".AX") or t == "^AXJO" or any(x in e for x in ["ASX", "AUSTRALIA"]):
        tz_name = "Australia/Sydney"
        open_time = dt_time(10, 0)
        close_time = dt_time(16, 0)
    elif t.endswith(".L") or t == "^FTSE" or any(x in e for x in ["LSE", "LONDON", "FTSE"]):
        tz_name = "Europe/London"
        open_time = dt_time(8, 0)
        close_time = dt_time(16, 30)
    elif t.endswith(".T") or t == "^N225" or any(x in e for x in ["TSE", "TOKYO", "TYO"]):
        tz_name = "Asia/Tokyo"
        open_time = dt_time(9, 0)
        close_time = dt_time(15, 30)
        lunch_break = (dt_time(11, 30), dt_time(12, 30))
    elif t.endswith(".HK") or t == "^HSI" or any(x in e for x in ["HKEX", "HONG KONG", "HKG"]):
        tz_name = "Asia/Hong_Kong"
        open_time = dt_time(9, 30)
        close_time = dt_time(16, 0)
        lunch_break = (dt_time(12, 0), dt_time(13, 0))
    elif t.endswith(".PA") or t.endswith(".AS") or t.endswith(".BR") or t == "^STOXX50E" or any(x in e for x in ["EURONEXT", "PARIS", "AMSTERDAM"]):
        tz_name = "Europe/Paris"
        open_time = dt_time(9, 0)
        close_time = dt_time(17, 30)
    elif t.endswith(".DE") or t == "^GDAXI" or any(x in e for x in ["XETRA", "GERMANY", "DAX", "BERLIN"]):
        tz_name = "Europe/Berlin"
        open_time = dt_time(9, 0)
        close_time = dt_time(17, 30)
    elif t.endswith(".TO") or t == "^GSPTSE" or any(x in e for x in ["TSX", "TORONTO", "CANADA"]):
        tz_name = "America/Toronto"
        open_time = dt_time(9, 30)
        close_time = dt_time(16, 0)
    
    # 2. Convert to Local Time
    local_tz = pytz.timezone(tz_name)
    local_now = now_utc.astimezone(local_tz)
    weekday = local_now.weekday()
    current_time = local_now.time()
    
    if is_futures:
        # Closed from Friday 5:00 PM EST to Sunday 6:00 PM EST
        is_closed = (weekday == 4 and current_time >= dt_time(17, 0)) or \
                    (weekday == 5) or \
                    (weekday == 6 and current_time < dt_time(18, 0))
        is_maintenance = (not is_closed and current_time >= dt_time(17, 0) and current_time < dt_time(18, 0))
        if is_closed or is_maintenance:
            return False
        return True
    
    # 3. Weekend Check
    if weekday >= 5: # Saturday=5, Sunday=6
        return False
        
    # 4. Hours Check
    if current_time < open_time or current_time > close_time:
        return False
        
    # 5. Lunch Break Check
    if lunch_break:
        start, end = lunch_break
        if current_time >= start and current_time < end:
            return "Lunch"
            
    return True

def fetch_ticker_data(ticker_symbol: str) -> dict:
    try:
        ticker = yf.Ticker(ticker_symbol)
        hist = ticker.history(period="5d")
        
        try:
            info = ticker.info
            exchange = info.get('exchange', '')
            company_name = info.get('longName') or info.get('shortName', '')
        except Exception:
            exchange = ''
            company_name = ''
            
        latest = None
        last_trading_day = None
        if not hist.empty:
            latest = hist.iloc[-1]
            last_trading_day = hist.index[-1].strftime('%Y-%m-%d')
            open_price = float(latest['Open'])
            close_price = float(latest['Close'])
            high_price = float(latest['High'])
            low_price = float(latest['Low'])
            volume = int(latest['Volume'])
            
            # Standard Market Change (Today Close vs Yesterday Close)
            try:
                prev_close = getattr(ticker.fast_info, 'previous_close', 0)
                if prev_close == 0 and len(hist) > 1:
                    prev_close = float(hist.iloc[-2]['Close'])
                
                if prev_close != 0:
                    change_pct = ((close_price - prev_close) / prev_close) * 100
                else:
                    # Fallback to intraday if previous close unavailable
                    change_pct = ((close_price - open_price) / open_price) * 100 if open_price else 0.0
            except:
                change_pct = ((close_price - open_price) / open_price) * 100 if open_price else 0.0
        else:
            # Fallback to ticker.info or fast_info if history fails
            logger.warning("History empty, attempting info fallback", ticker=ticker_symbol)
            try:
                # fast_info is preferred as it avoids the heavy .info call
                info = getattr(ticker, 'fast_info', {})
                close_price = info.get('lastPrice') or info.get('last_price')
                prev_close = info.get('previousClose') or info.get('previous_close')
                
                if not close_price:
                    # Deep fallback to standard info
                    raw_info = ticker.info
                    close_price = raw_info.get('regularMarketPrice') or raw_info.get('currentPrice')
                    prev_close = raw_info.get('regularMarketPreviousClose') or raw_info.get('previousClose')
                
                if not close_price:
                    logger.error("All fallbacks failed for ticker", ticker=ticker_symbol)
                    return None
                
                close_price = float(close_price)
                open_price = close_price # Best guess
                high_price = close_price
                low_price = close_price
                volume = 0
                last_trading_day = datetime.utcnow().strftime('%Y-%m-%d')
                
                if prev_close and float(prev_close) != 0:
                    change_pct = ((close_price - float(prev_close)) / float(prev_close)) * 100
                else:
                    change_pct = 0.0
            except Exception as e:
                logger.error("Info fallback failed", ticker=ticker_symbol, error=str(e))
                return None
            
        # Sparkline data (last 1 day, 15m intervals)
        spark_hist = ticker.history(period="1d", interval="15m")
        sparkline = []
        if not spark_hist.empty:
            sparkline = [round(float(c), 2) for c in spark_hist['Close'].tolist() if c > 0]
        elif not hist.empty:
            # Fallback to the 5d history if 1d 15m fails
            sparkline = [round(float(c), 2) for c in hist['Close'].tolist()]
            
        # Capture currency and extended hours data
        currency = "USD"
        pre_market_price = None
        post_market_price = None
        
        try:
            raw_info = ticker.info
            currency = raw_info.get('currency', 'USD')
            pre_market_price = raw_info.get('preMarketPrice')
            pre_market_change = raw_info.get('preMarketChangePercent')
            post_market_price = raw_info.get('postMarketPrice')
            post_market_change = raw_info.get('postMarketChangePercent')
        except:
            try:
                currency = ticker.fast_info.get('currency', 'USD')
            except:
                pass

        headlines_data = fetch_headlines(ticker_symbol, max_count=5)
        
        return {
            'ticker': ticker_symbol,
            'open_price': open_price,
            'high_price': high_price,
            'low_price': low_price,
            'close_price': close_price,
            'volume': volume,
            'change_pct': change_pct,
            'headlines': [h['title'] for h in headlines_data],
            'headline_links': headlines_data,
            'exchange': exchange,
            'company_name': company_name,
            'sparkline': sparkline,
            'currency': currency,
            'last_trading_day': last_trading_day,
            'is_open': is_market_open(ticker_symbol, exchange),
            'pre_market_price': pre_market_price,
            'pre_market_change': pre_market_change,
            'post_market_price': post_market_price,
            'post_market_change': post_market_change
        }
    except Exception as e:
        logger.error("Error fetching ticker data", ticker=ticker_symbol, error=str(e))
        return None


def get_active_tickers() -> list[str]:
    """Fetch active tickers from the DynamoDB TrackedAssets table (paginated)."""
    table = get_table('TrackedAssets')
    try:
        items = []
        scan_kwargs = {}
        while True:
            response = table.scan(**scan_kwargs)
            items.extend(response.get('Items', []))
            if 'LastEvaluatedKey' not in response:
                break
            scan_kwargs['ExclusiveStartKey'] = response['LastEvaluatedKey']

        # If empty, seed from config
        if not items:
            for t in settings.ticker_list:
                table.put_item(Item={'ticker': t})
            return settings.ticker_list

        return [item['ticker'] for item in items]
    except Exception as e:
        logger.error("Failed to fetch active tickers", error=str(e))
        return settings.ticker_list



def force_ingest_single_ticker(ticker: str) -> bool:
    """Ingests data for a single ticker outside of the normal schedule."""
    logger.info("Forcing ingestion for single ticker", ticker=ticker)
    
    table = get_table('MarketData')
    timestamp = datetime.utcnow().isoformat() + "Z"
    ttl = int(datetime.utcnow().timestamp()) + (30 * 24 * 60 * 60)
    
    data = fetch_ticker_data(ticker)
    if not data:
        return False
        
    data_string = f"{data['ticker']}{data['close_price']}{''.join(data['headlines'])}"
    data_hash = hashlib.md5(data_string.encode()).hexdigest()
    
    item = {
        'ticker': data['ticker'],
        'timestamp': timestamp,
        'open_price': Decimal(str(data['open_price'])),
        'high_price': Decimal(str(data['high_price'])),
        'low_price': Decimal(str(data['low_price'])),
        'close_price': Decimal(str(data['close_price'])),
        'volume': data['volume'],
        'change_pct': Decimal(str(data['change_pct'])),
        'headlines': data['headlines'],
        'headline_links': json.dumps(data.get('headline_links', [])),
        'exchange': data.get('exchange', ''),
        'company_name': data.get('company_name', ''),
        'sparkline': [Decimal(str(p)) for p in data.get('sparkline', [])],
        'currency': data.get('currency', 'USD'),
        'last_trading_day': data.get('last_trading_day'),
        'is_open': data.get('is_open', False),
        'data_hash': data_hash,
        'ttl': ttl
    }
    
    try:
        table.put_item(Item=item)
        
        # Once inserted, synthesize immediately
        from src.synthesis.service import synthesize_single_insight
        synthesize_single_insight(item)
        return True
    except Exception as e:
        logger.error("Failed to force ingest ticker", ticker=ticker, error=str(e), exc_info=True)
        return False


def ingest_market_data():
    """Runs on a schedule to fetch and store market data."""
    logger.info("Starting market data ingestion")
    table = get_table('MarketData')
    
    timestamp = datetime.utcnow().isoformat() + "Z"
    ttl = int(datetime.utcnow().timestamp()) + (30 * 24 * 60 * 60)  # 30 days
    
    tickers = get_active_tickers()
    success_count = 0
    for t in tickers:
        data = fetch_ticker_data(t)
        if not data:
            continue
            
        data_string = f"{data['ticker']}{data['close_price']}{''.join(data['headlines'])}"
        data_hash = hashlib.md5(data_string.encode()).hexdigest()
        
        item = {
            'ticker': data['ticker'],
            'timestamp': timestamp,
            'open_price': Decimal(str(data['open_price'])),
            'high_price': Decimal(str(data['high_price'])),
            'low_price': Decimal(str(data['low_price'])),
            'close_price': Decimal(str(data['close_price'])),
            'volume': data['volume'],
            'change_pct': Decimal(str(data['change_pct'])),
            'headlines': data['headlines'],
            'headline_links': json.dumps(data.get('headline_links', [])),
            'exchange': data.get('exchange', ''),
            'company_name': data.get('company_name', ''),
            'sparkline': [Decimal(str(p)) for p in data.get('sparkline', [])],
            'currency': data.get('currency', 'USD'),
            'last_trading_day': data.get('last_trading_day'),
            'data_hash': data_hash,
            'ttl': ttl
        }
        
        try:
            table.put_item(Item=item)
            success_count += 1
            logger.info("Ingested data for ticker", ticker=t)
        except Exception as e:
            logger.error("Failed to write to DynamoDB", ticker=t, error=str(e))
            
    logger.info("Ingestion complete", success_count=success_count, total=len(tickers))
    return success_count
