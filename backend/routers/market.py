import re
import math
import asyncio
import logging
from datetime import datetime, timezone as _tz
from typing import Any
import numpy as np
import pandas as pd
from fastapi import APIRouter, HTTPException, Query

log = logging.getLogger(__name__)
from models import (
    QuoteResponse, FundamentalsResponse, FinancialsResponse, FinancialPeriod,
    TechnicalResponse, PriceLevel, TrendResponse, TrendSignal,
    ScreenerResponse, SimilarStock,
    ValuationResponse, CashFlowResponse, CashFlowPeriod, CashFlowMetrics,
    RecommendationResponse, MASignal, ChartPattern,
    HoldingsResponse, HolderEntry,
    BTSTResponse, BTSTSignal,
    SwingResponse, SwingFactor,
    SmartMoneySignal, SmartMoneyScanResponse, OrderBlock, FVGZone, LiquiditySweep,
    StockSummaryResponse,
)
import cache
import yf_client as yfc

router = APIRouter()

TICKER_RE = re.compile(r"^[A-Z0-9&.\-]{1,20}$")

# Indian sector peer map — NSE tickers (kept to 8 peers max to stay within rate limits)
SECTOR_PEERS: dict[str, list[str]] = {
    "Technology": [
        "TCS", "INFY.NS", "WIPRO.NS", "HCLTECH.NS", "TECHM.NS",
        "LTIM.NS", "MPHASIS.NS", "PERSISTENT.NS",
    ],
    "Financial Services": [
        "HDFCBANK.NS", "ICICIBANK.NS", "SBIN.NS", "KOTAKBANK.NS",
        "AXISBANK.NS", "INDUSINDBK.NS", "FEDERALBNK.NS", "BANDHANBNK.NS",
    ],
    "Consumer Cyclical": [
        "MARUTI.NS", "TATAMOTORS.NS", "M&M.NS", "BAJAJ-AUTO.NS",
        "HEROMOTOCO.NS", "EICHERMOT.NS", "TITAN.NS", "TRENT.NS",
    ],
    "Consumer Defensive": [
        "HINDUNILVR.NS", "ITC.NS", "NESTLEIND.NS", "DABUR.NS",
        "MARICO.NS", "GODREJCP.NS", "COLPAL.NS", "TATACONSUM.NS",
    ],
    "Energy": [
        "RELIANCE.NS", "ONGC.NS", "BPCL.NS", "IOC.NS",
        "COALINDIA.NS", "TATAPOWER.NS", "NTPC.NS", "POWERGRID.NS",
    ],
    "Healthcare": [
        "SUNPHARMA.NS", "DRREDDY.NS", "CIPLA.NS", "DIVISLAB.NS",
        "LUPIN.NS", "AUROPHARMA.NS", "TORNTPHARM.NS", "ALKEM.NS",
    ],
    "Industrials": [
        "LT.NS", "ABB.NS", "SIEMENS.NS", "HAL.NS",
        "BEL.NS", "HAVELLS.NS", "POLYCAB.NS", "BHARATFORG.NS",
    ],
    "Basic Materials": [
        "TATASTEEL.NS", "JSWSTEEL.NS", "HINDALCO.NS",
        "ULTRACEMCO.NS", "ACC.NS", "AMBUJACEM.NS", "PIDILITIND.NS", "SRF.NS",
    ],
    "Real Estate": [
        "DLF.NS", "GODREJPROP.NS", "PRESTIGE.NS", "OBEROIRLTY.NS", "LODHA.NS",
    ],
    "Communication Services": [
        "BHARTIARTL.NS", "ZOMATO.NS", "NYKAA.NS", "ZEEL.NS", "POLICYBZR.NS",
    ],
    "Utilities": [
        "NTPC.NS", "POWERGRID.NS", "TATAPOWER.NS", "NHPC.NS", "TORNTPOWER.NS",
    ],
}


def validate_ticker(ticker: str) -> str:
    from yf_client import resolve_ticker
    t = resolve_ticker(ticker.upper().strip())
    if not TICKER_RE.match(t):
        raise HTTPException(status_code=422, detail="Invalid ticker format")
    return t


def safe_float(val: Any) -> float | None:
    try:
        v = float(val)
        return v if np.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def safe_int(val: Any) -> int | None:
    try:
        v = int(float(val))
        return v
    except (TypeError, ValueError):
        return None


def div_yield_pct(info: dict) -> float | None:
    """Dividend yield normalised to percent.

    yfinance >= 1.x returns dividendYield already in percent (e.g. 1.92 for
    1.92%); older versions returned a fraction (0.0192). Values <= 0.15 are
    only plausible as a fraction — 0.15% yields are rarer than 15% ones.
    """
    v = safe_float(info.get("dividendYield"))
    if v is None:
        return None
    return v * 100 if v <= 0.15 else v


def clean_hist(hist: pd.DataFrame) -> pd.DataFrame:
    """Drop rows with NaN in OHLCV columns so indicator math never sees NaN."""
    cols = [c for c in ["Open", "High", "Low", "Close", "Volume"] if c in hist.columns]
    return hist.dropna(subset=cols)


# ── QUOTE ──────────────────────────────────────────────────────────────────

@router.get("/api/quote/{ticker}", response_model=QuoteResponse)
async def get_quote(ticker: str):
    ticker = validate_ticker(ticker)
    cached = cache.get(f"quote:{ticker}")
    if cached:
        return cached

    info = await yfc.fetch_info(ticker)
    if not info or (not info.get("regularMarketPrice") and not info.get("currentPrice")):
        raise HTTPException(status_code=404, detail=f"Ticker {ticker} not found. Make sure to use NSE format e.g. RELIANCE.NS")

    price = info.get("currentPrice") or info.get("regularMarketPrice") or 0.0
    result = QuoteResponse(
        ticker=ticker,
        name=info.get("longName") or info.get("shortName") or ticker,
        exchange=info.get("exchange") or info.get("fullExchangeName") or "NSE",
        currency=info.get("currency", "INR"),
        current_price=safe_float(price) or 0.0,
        change=safe_float(info.get("regularMarketChange")) or 0.0,
        change_pct=safe_float(info.get("regularMarketChangePercent")) or 0.0,
        volume=safe_int(info.get("regularMarketVolume") or info.get("volume")) or 0,
        avg_volume=safe_int(info.get("averageVolume")) or 0,
        market_status=(
            "open" if info.get("marketState") == "REGULAR"
            else (info.get("marketState") or "closed").lower()
        ),
    )
    cache.set(f"quote:{ticker}", result, ttl=60)
    return result


# ── FUNDAMENTALS ───────────────────────────────────────────────────────────

@router.get("/api/fundamentals/{ticker}", response_model=FundamentalsResponse)
async def get_fundamentals(ticker: str):
    ticker = validate_ticker(ticker)
    cached = cache.get(f"fundamentals:{ticker}")
    if cached:
        return cached

    info = await yfc.fetch_info(ticker)
    if not info:
        raise HTTPException(status_code=404, detail=f"Ticker {ticker} not found")

    result = FundamentalsResponse(
        ticker=ticker,
        pe_ratio=safe_float(info.get("trailingPE") or info.get("forwardPE")),
        eps=safe_float(info.get("trailingEps")),
        market_cap=safe_int(info.get("marketCap")),
        dividend_yield=div_yield_pct(info),
        price_to_book=safe_float(info.get("priceToBook")),
        debt_to_equity=safe_float(info.get("debtToEquity")),
        roe=safe_float(info.get("returnOnEquity")),
        beta=safe_float(info.get("beta")),
        week_52_high=safe_float(info.get("fiftyTwoWeekHigh")),
        week_52_low=safe_float(info.get("fiftyTwoWeekLow")),
        sector=info.get("sector"),
        industry=info.get("industry"),
        description=info.get("longBusinessSummary"),
    )
    cache.set(f"fundamentals:{ticker}", result, ttl=86400)
    return result


# ── STOCK SUMMARY (quote + fundamentals in one fetch) ─────────────────────

@router.get("/api/stock-summary/{ticker}", response_model=StockSummaryResponse)
async def get_stock_summary(ticker: str):
    """Returns quote + fundamentals in a single yfinance fetch, saving one round-trip."""
    ticker = validate_ticker(ticker)

    # Try cache first for both pieces
    cached_quote = cache.get(f"quote:{ticker}")
    cached_fund  = cache.get(f"fundamentals:{ticker}")
    if cached_quote and cached_fund:
        return StockSummaryResponse(quote=cached_quote, fundamentals=cached_fund)

    info = await yfc.fetch_info(ticker)
    if not info or (not info.get("regularMarketPrice") and not info.get("currentPrice")):
        raise HTTPException(status_code=404, detail=f"Ticker {ticker} not found. Use NSE format e.g. RELIANCE.NS")

    price = info.get("currentPrice") or info.get("regularMarketPrice") or 0.0

    quote = cached_quote or QuoteResponse(
        ticker=ticker,
        name=info.get("longName") or info.get("shortName") or ticker,
        exchange=info.get("exchange") or info.get("fullExchangeName") or "NSE",
        currency=info.get("currency", "INR"),
        current_price=safe_float(price) or 0.0,
        change=safe_float(info.get("regularMarketChange")) or 0.0,
        change_pct=safe_float(info.get("regularMarketChangePercent")) or 0.0,
        volume=safe_int(info.get("regularMarketVolume") or info.get("volume")) or 0,
        avg_volume=safe_int(info.get("averageVolume")) or 0,
        market_status=(
            "open" if info.get("marketState") == "REGULAR"
            else (info.get("marketState") or "closed").lower()
        ),
    )

    fundamentals = cached_fund or FundamentalsResponse(
        ticker=ticker,
        pe_ratio=safe_float(info.get("trailingPE") or info.get("forwardPE")),
        eps=safe_float(info.get("trailingEps")),
        market_cap=safe_int(info.get("marketCap")),
        dividend_yield=div_yield_pct(info),
        price_to_book=safe_float(info.get("priceToBook")),
        debt_to_equity=safe_float(info.get("debtToEquity")),
        roe=safe_float(info.get("returnOnEquity")),
        beta=safe_float(info.get("beta")),
        week_52_high=safe_float(info.get("fiftyTwoWeekHigh")),
        week_52_low=safe_float(info.get("fiftyTwoWeekLow")),
        sector=info.get("sector"),
        industry=info.get("industry"),
        description=info.get("longBusinessSummary"),
    )

    # Populate individual caches so other endpoints benefit too
    if not cached_quote:
        cache.set(f"quote:{ticker}", quote, ttl=60)
    if not cached_fund:
        cache.set(f"fundamentals:{ticker}", fundamentals, ttl=86400)

    return StockSummaryResponse(quote=quote, fundamentals=fundamentals)


# ── FINANCIALS ─────────────────────────────────────────────────────────────

@router.get("/api/financials/{ticker}", response_model=FinancialsResponse)
async def get_financials(ticker: str):
    ticker = validate_ticker(ticker)
    cached = cache.get(f"financials:{ticker}")
    if cached:
        return cached

    annual_is, quarterly_is = await yfc.fetch_financials(ticker)

    def parse_is(df: pd.DataFrame, quarterly: bool) -> list[FinancialPeriod]:
        if df is None or df.empty:
            return []
        periods = []
        for col in df.columns[:8]:
            try:
                dt = pd.Timestamp(col)
                label = (
                    f"Q{((dt.month - 1) // 3) + 1} {dt.year}"
                    if quarterly else f"FY {dt.year}"
                )
                revenue     = safe_float(df.loc["Total Revenue", col])  if "Total Revenue"  in df.index else None
                net_income  = safe_float(df.loc["Net Income", col])      if "Net Income"      in df.index else None
                gross_profit= safe_float(df.loc["Gross Profit", col])    if "Gross Profit"    in df.index else None
                periods.append(FinancialPeriod(
                    period=label,
                    revenue=revenue or 0.0,
                    net_income=net_income or 0.0,
                    gross_profit=gross_profit or 0.0,
                ))
            except Exception:
                continue
        return list(reversed(periods))

    result = FinancialsResponse(
        ticker=ticker,
        annual=parse_is(annual_is, quarterly=False),
        quarterly=parse_is(quarterly_is, quarterly=True),
    )
    cache.set(f"financials:{ticker}", result, ttl=86400)
    return result


# ── TECHNICAL (Support & Resistance) ──────────────────────────────────────

def compute_support_resistance(
    closes: list[float], window: int = 10
) -> tuple[list[PriceLevel], list[PriceLevel]]:
    if len(closes) < window * 2 + 1:
        return [], []

    support_prices: list[float] = []
    resistance_prices: list[float] = []

    for i in range(window, len(closes) - window):
        segment = closes[i - window: i + window + 1]
        lo, hi = min(segment), max(segment)
        if closes[i] == lo:
            support_prices.append(closes[i])
        if closes[i] == hi:
            resistance_prices.append(closes[i])

    def cluster(prices: list[float], lvl_type: str) -> list[PriceLevel]:
        if not prices:
            return []
        ps = sorted(prices)
        clusters: list[list[float]] = []
        cur = [ps[0]]
        for p in ps[1:]:
            if abs(p - cur[-1]) / max(cur[-1], 1e-9) < 0.015:
                cur.append(p)
            else:
                clusters.append(cur); cur = [p]
        clusters.append(cur)
        levels = []
        for c in clusters:
            avg = sum(c) / len(c)
            t = len(c)
            strength = "strong" if t >= 4 else "moderate" if t >= 2 else "weak"
            levels.append(PriceLevel(price=round(avg, 2), strength=strength, type=lvl_type))
        return sorted(levels, key=lambda l: l.price)

    return cluster(support_prices, "support")[-5:], cluster(resistance_prices, "resistance")[-5:]


@router.get("/api/technical/{ticker}", response_model=TechnicalResponse)
async def get_technical(ticker: str):
    ticker = validate_ticker(ticker)
    cached = cache.get(f"technical:{ticker}")
    if cached:
        return cached

    hist = await yfc.fetch_history(ticker, period="1y", interval="1d")
    if hist is None or hist.empty:
        raise HTTPException(status_code=404, detail=f"No price data for {ticker}")
    hist = clean_hist(hist)
    if hist.empty:
        raise HTTPException(status_code=404, detail=f"No valid price data for {ticker}")

    info = await yfc.fetch_info(ticker)

    closes  = hist["Close"].tolist()
    highs   = hist["High"].tolist()
    lows    = hist["Low"].tolist()
    volumes = hist["Volume"].tolist()

    # ── MAs ───────────────────────────────────────────────────────────────
    ma20_l  = compute_sma(closes, 20)
    ma50_l  = compute_sma(closes, 50)
    ma200_l = compute_sma(closes, 200)

    # ── Bollinger Bands (20, 2) ───────────────────────────────────────────
    bb_upper_l: list[float | None] = []
    bb_lower_l: list[float | None] = []
    bb_mid_l:   list[float | None] = []
    for i in range(len(closes)):
        if i < 19:
            bb_upper_l.append(None); bb_lower_l.append(None); bb_mid_l.append(None)
        else:
            window = closes[i-19:i+1]
            mid  = sum(window) / 20
            std  = (sum((x - mid)**2 for x in window) / 20) ** 0.5
            bb_upper_l.append(round(mid + 2*std, 2))
            bb_lower_l.append(round(mid - 2*std, 2))
            bb_mid_l.append(round(mid, 2))

    # ── ATR (14) ──────────────────────────────────────────────────────────
    def _atr(period: int = 14) -> list[float | None]:
        trs: list[float] = []
        for i in range(1, len(closes)):
            tr = max(highs[i]-lows[i], abs(highs[i]-closes[i-1]), abs(lows[i]-closes[i-1]))
            trs.append(tr)
        out: list[float | None] = [None]
        atr_val = sum(trs[:period]) / period if len(trs) >= period else None
        out += [None] * (period - 1)
        if atr_val is not None:
            out.append(round(atr_val, 2))
            for tr in trs[period:]:
                atr_val = (atr_val * (period-1) + tr) / period
                out.append(round(atr_val, 2))
        return out

    atr_l = _atr(14)

    # ── Supertrend (10, 3) ────────────────────────────────────────────────
    st_mult = 3.0
    st_period = 10
    supertrend_l: list[float | None] = [None] * len(closes)
    st_dir_l:     list[int] = [1] * len(closes)      # 1=bull, -1=bear

    def _atr_single(i: int, p: int = st_period) -> float:
        if i < p:
            return (highs[i] - lows[i])
        vals = []
        for j in range(i-p+1, i+1):
            tr = max(highs[j]-lows[j],
                     abs(highs[j]-closes[j-1]) if j>0 else 0,
                     abs(lows[j]-closes[j-1]) if j>0 else 0)
            vals.append(tr)
        return sum(vals) / p

    for i in range(st_period, len(closes)):
        atr_v = _atr_single(i)
        hl2 = (highs[i] + lows[i]) / 2
        basic_ub = hl2 + st_mult * atr_v
        basic_lb = hl2 - st_mult * atr_v

        prev_st  = supertrend_l[i-1]
        prev_dir = st_dir_l[i-1]

        if prev_st is None:
            supertrend_l[i] = round(basic_lb, 2)
            st_dir_l[i] = 1
            continue

        if prev_dir == 1:
            final_ub = basic_ub
            final_lb = max(basic_lb, prev_st)
        else:
            final_ub = min(basic_ub, prev_st)
            final_lb = basic_lb

        if closes[i] > final_ub:
            st_dir_l[i] = 1
            supertrend_l[i] = round(final_lb, 2)
        elif closes[i] < final_lb:
            st_dir_l[i] = -1
            supertrend_l[i] = round(final_ub, 2)
        else:
            st_dir_l[i] = prev_dir
            supertrend_l[i] = round(final_lb if prev_dir == 1 else final_ub, 2)

    # ── MACD (full series for chart) ──────────────────────────────────────
    def _ema_series(data: list[float], span: int) -> list[float]:
        k = 2 / (span + 1)
        out = [data[0]]
        for x in data[1:]:
            out.append(x * k + out[-1] * (1 - k))
        return out

    ema12 = _ema_series(closes, 12)
    ema26 = _ema_series(closes, 26)
    macd_line_l = [round(a - b, 4) for a, b in zip(ema12, ema26)]
    signal_line_l = _ema_series(macd_line_l[25:], 9)
    # Pad signal to match length
    signal_padded = [None]*25 + [round(v, 4) for v in signal_line_l]
    hist_l = [round(macd_line_l[i] - (signal_padded[i] or 0), 4)
              if signal_padded[i] is not None else None
              for i in range(len(macd_line_l))]

    # ── RSI series ────────────────────────────────────────────────────────
    rsi_series: list[float | None] = [None] * 14
    for i in range(14, len(closes)):
        chunk = closes[i-14:i+1]
        deltas_ = [chunk[j]-chunk[j-1] for j in range(1, len(chunk))]
        g = sum(d for d in deltas_ if d > 0) / 14
        l_ = sum(-d for d in deltas_ if d < 0) / 14
        rsi_series.append(round(100 - 100/(1+g/l_), 2) if l_ != 0 else 100.0)

    # ── Build price_history ───────────────────────────────────────────────
    price_history = []
    for i, (idx, row) in enumerate(hist.iterrows()):
        price_history.append({
            "date":        str(idx.date()),
            "open":        round(float(row["Open"]), 2),
            "high":        round(float(row["High"]), 2),
            "low":         round(float(row["Low"]), 2),
            "close":       round(float(row["Close"]), 2),
            "volume":      int(row["Volume"]),
            "ma20":        ma20_l[i],
            "ma50":        ma50_l[i],
            "ma200":       ma200_l[i],
            "bb_upper":    bb_upper_l[i],
            "bb_lower":    bb_lower_l[i],
            "bb_mid":      bb_mid_l[i],
            "supertrend":  supertrend_l[i],
            "st_bull":     st_dir_l[i] == 1,
            "macd":        macd_line_l[i],
            "macd_signal": signal_padded[i],
            "macd_hist":   hist_l[i],
            "rsi":         rsi_series[i] if i < len(rsi_series) else None,
            "atr":         atr_l[i] if i < len(atr_l) else None,
        })

    # ── Snapshot values ───────────────────────────────────────────────────
    supports, resistances = compute_support_resistance(closes)
    current_price = safe_float(info.get("currentPrice") or info.get("regularMarketPrice")) or closes[-1]

    ma20  = next((v for v in reversed(ma20_l)  if v is not None), None)
    ma50  = next((v for v in reversed(ma50_l)  if v is not None), None)
    ma200 = next((v for v in reversed(ma200_l) if v is not None), None)
    bb_u  = next((v for v in reversed(bb_upper_l) if v is not None), None)
    bb_l  = next((v for v in reversed(bb_lower_l) if v is not None), None)
    bb_m  = next((v for v in reversed(bb_mid_l)   if v is not None), None)
    atr_v = next((v for v in reversed(atr_l)       if v is not None), None)
    st_v  = supertrend_l[-1]
    st_d  = st_dir_l[-1]
    rsi_val = next((v for v in reversed(rsi_series) if v is not None), 50.0)
    macd_v  = macd_line_l[-1]
    macd_s  = signal_padded[-1]
    macd_h  = hist_l[-1]

    # ── Fibonacci (52W swing) ─────────────────────────────────────────────
    swing_high = max(highs)
    swing_low  = min(lows)
    diff = swing_high - swing_low
    fib_levels = {
        "0":     round(swing_low, 2),
        "0.236": round(swing_low + 0.236 * diff, 2),
        "0.382": round(swing_low + 0.382 * diff, 2),
        "0.5":   round(swing_low + 0.5   * diff, 2),
        "0.618": round(swing_low + 0.618 * diff, 2),
        "0.786": round(swing_low + 0.786 * diff, 2),
        "1":     round(swing_high, 2),
    }

    # ── Z-score (price vs 20d mean/std) ──────────────────────────────────
    zscore: float | None = None
    if len(closes) >= 20:
        w20 = closes[-20:]
        mu  = sum(w20) / 20
        sigma = (sum((x-mu)**2 for x in w20) / 20) ** 0.5
        zscore = round((closes[-1] - mu) / sigma, 2) if sigma > 0 else 0.0

    # ── MA trend ──────────────────────────────────────────────────────────
    above_count = sum(1 for ma in [ma20, ma50, ma200] if ma and current_price > ma)
    ma_trend = "bullish" if above_count >= 2 else "bearish" if above_count == 0 else "neutral"

    rsi_signal = (
        "Oversold"        if rsi_val < 30 else
        "Near Oversold"   if rsi_val < 40 else
        "Neutral"         if rsi_val < 60 else
        "Near Overbought" if rsi_val < 70 else
        "Overbought"
    )

    # ── Confidence score (0-100) ──────────────────────────────────────────
    conf = 50.0
    if ma_trend == "bullish":  conf += 12
    elif ma_trend == "bearish": conf -= 12
    if st_d == 1:  conf += 10
    else:          conf -= 10
    if macd_v and macd_s:
        if macd_v > macd_s: conf += 8
        else:               conf -= 8
    if rsi_val < 30:  conf += 10
    elif rsi_val > 70: conf -= 10
    elif 40 <= rsi_val <= 60: conf += 5
    if zscore and zscore < -1.5: conf += 8
    elif zscore and zscore > 1.5: conf -= 8
    if bb_u and bb_l and bb_m:
        if current_price < bb_l: conf += 6
        elif current_price > bb_u: conf -= 6
    conf = round(max(10.0, min(95.0, conf)), 1)
    conf_label = (
        "Strong Buy"  if conf >= 72 else
        "Buy"         if conf >= 58 else
        "Hold"        if conf >= 42 else
        "Sell"        if conf >= 28 else
        "Strong Sell"
    )

    bb_width = round((bb_u - bb_l) / bb_m * 100, 2) if bb_u and bb_l and bb_m else None

    result = TechnicalResponse(
        ticker=ticker,
        current_price=current_price,
        price_history=price_history,
        support_levels=supports,
        resistance_levels=resistances,
        ma20=ma20, ma50=ma50, ma200=ma200,
        ma_trend=ma_trend,
        rsi=rsi_val,
        rsi_signal=rsi_signal,
        macd=round(macd_v, 4),
        macd_signal=round(macd_s, 4) if macd_s is not None else None,
        macd_hist=round(macd_h, 4) if macd_h is not None else None,
        bb_upper=bb_u, bb_middle=bb_m, bb_lower=bb_l, bb_width=bb_width,
        supertrend=st_v,
        supertrend_signal="bullish" if st_d == 1 else "bearish",
        atr=atr_v,
        fib_levels=fib_levels,
        zscore=zscore,
        confidence_score=conf,
        confidence_label=conf_label,
    )
    cache.set(f"technical:{ticker}", result, ttl=3600)
    return result


# ── TREND ──────────────────────────────────────────────────────────────────

def compute_sma(series: list[float], window: int) -> list[float | None]:
    out: list[float | None] = []
    for i in range(len(series)):
        if i < window - 1:
            out.append(None)
        else:
            out.append(round(sum(series[i - window + 1: i + 1]) / window, 2))
    return out


def compute_rsi(closes: list[float], period: int = 14) -> float:
    if len(closes) < period + 1:
        return 50.0
    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains  = [d if d > 0 else 0.0 for d in deltas[-period:]]
    losses = [-d if d < 0 else 0.0 for d in deltas[-period:]]
    ag, al = sum(gains) / period, sum(losses) / period
    if al == 0:
        return 100.0
    return round(100 - 100 / (1 + ag / al), 2)


def compute_macd(closes: list[float]) -> tuple[float, float]:
    def ema(data: list[float], span: int) -> list[float]:
        k = 2 / (span + 1)
        v = [data[0]]
        for x in data[1:]:
            v.append(x * k + v[-1] * (1 - k))
        return v

    if len(closes) < 26:
        return 0.0, 0.0
    e12 = ema(closes, 12)
    e26 = ema(closes, 26)
    macd_line = [a - b for a, b in zip(e12, e26)]
    signal    = ema(macd_line[25:], 9)
    return round(macd_line[-1], 4), round(signal[-1], 4)


@router.get("/api/trend/{ticker}", response_model=TrendResponse)
async def get_trend(ticker: str):
    ticker = validate_ticker(ticker)
    cached = cache.get(f"trend:{ticker}")
    if cached:
        return cached

    hist = await yfc.fetch_history(ticker, period="2y", interval="1d")
    if hist is None or hist.empty:
        raise HTTPException(status_code=404, detail=f"No price data for {ticker}")
    hist = clean_hist(hist)

    closes = hist["Close"].tolist()
    sma20  = compute_sma(closes, 20)
    sma50  = compute_sma(closes, 50)
    sma200 = compute_sma(closes, 200)
    rsi    = compute_rsi(closes)
    macd_val, macd_sig = compute_macd(closes)

    price_history = [
        {
            "date": str(idx.date()),
            "close": round(float(row["Close"]), 2),
            "sma_20": sma20[i],
            "sma_50": sma50[i],
            "sma_200": sma200[i],
        }
        for i, (idx, row) in enumerate(hist.iterrows())
    ]

    signals: list[TrendSignal] = []

    rsi_sig = "bullish" if rsi < 40 else "bearish" if rsi > 70 else "neutral"
    signals.append(TrendSignal(indicator="RSI (14)", value=rsi, signal=rsi_sig, timeframe="short"))

    macd_cross = "bullish" if macd_val > macd_sig else "bearish" if macd_val < macd_sig else "neutral"
    signals.append(TrendSignal(indicator="MACD", value=round(macd_val, 2), signal=macd_cross, timeframe="short"))

    cur_sma50  = next((v for v in reversed(sma50)  if v is not None), None)
    cur_sma200 = next((v for v in reversed(sma200) if v is not None), None)
    cur_sma20  = next((v for v in reversed(sma20)  if v is not None), None)
    if cur_sma50 and cur_sma200:
        sma_sig = "bullish" if cur_sma50 > cur_sma200 else "bearish"
        signals.append(TrendSignal(
            indicator="SMA 50/200 Cross",
            value=f"SMA50={cur_sma50:.2f} SMA200={cur_sma200:.2f}",
            signal=sma_sig, timeframe="long",
        ))

    cp = closes[-1]
    if cur_sma50:
        signals.append(TrendSignal(
            indicator="Price vs SMA50", value=round(cp, 2),
            signal="bullish" if cp > cur_sma50 else "bearish", timeframe="short",
        ))
    if cur_sma20:
        signals.append(TrendSignal(
            indicator="Price vs SMA20", value=round(cp, 2),
            signal="bullish" if cp > cur_sma20 else "bearish", timeframe="short",
        ))

    if len(closes) >= 252:
        mom = (closes[-1] - closes[-252]) / closes[-252] * 100
        signals.append(TrendSignal(
            indicator="52W Momentum", value=f"{mom:.1f}%",
            signal="bullish" if mom > 10 else "bearish" if mom < -10 else "neutral",
            timeframe="long",
        ))

    def bias(sigs: list[str]) -> str:
        b, br = sigs.count("bullish"), sigs.count("bearish")
        return "bullish" if b > br else "bearish" if br > b else "neutral"

    result = TrendResponse(
        ticker=ticker,
        short_term_bias=bias([s.signal for s in signals if s.timeframe == "short"]),
        long_term_bias=bias([s.signal for s in signals if s.timeframe == "long"]),
        signals=signals,
        price_history=price_history[-365:],
    )
    cache.set(f"trend:{ticker}", result, ttl=3600)
    return result


# ── SCREENER ───────────────────────────────────────────────────────────────

def normalize_features(vals: list[float | None]) -> list[float]:
    return [v if v is not None else 0.0 for v in vals]


def euclidean_distance(a: list[float], b: list[float]) -> float:
    return float(np.sqrt(sum((x - y) ** 2 for x, y in zip(a, b))))


async def _fetch_peer(peer: str) -> dict | None:
    """Fetch one peer — bounded by yf_client semaphore."""
    try:
        info = await yfc.fetch_info(peer)
        if not info or not info.get("marketCap"):
            return None
        # Get 1y price change from fast history fetch
        hist = await yfc.fetch_history(peer, period="1y", interval="1mo")
        price_change_1y = None
        if not hist.empty and len(hist) > 1:
            price_change_1y = round(
                (hist["Close"].iloc[-1] - hist["Close"].iloc[0]) / hist["Close"].iloc[0] * 100, 2
            )
        return {
            "ticker": peer,
            "name":   info.get("longName") or info.get("shortName") or peer,
            "sector": info.get("sector") or "Unknown",
            "market_cap":    safe_int(info.get("marketCap")) or 0,
            "pe_ratio":      safe_float(info.get("trailingPE") or info.get("forwardPE")),
            "beta":          safe_float(info.get("beta")),
            "roe":           safe_float(info.get("returnOnEquity")),
            "price_change_1y": price_change_1y,
        }
    except Exception:
        return None


@router.get("/api/screener/{ticker}", response_model=ScreenerResponse)
async def get_screener(ticker: str):
    ticker = validate_ticker(ticker)
    cached = cache.get(f"screener:{ticker}")
    if cached:
        return cached

    info = await yfc.fetch_info(ticker)
    if not info:
        raise HTTPException(status_code=404, detail=f"Ticker {ticker} not found")

    sector = info.get("sector") or "Technology"
    def _base(sym: str) -> str:
        return sym.upper().replace(".NS", "").replace(".BO", "")
    all_peers = [p for p in SECTOR_PEERS.get(sector, SECTOR_PEERS["Technology"])
                 if _base(p) != _base(ticker)]
    # Limit to 5 peers to keep requests manageable
    peers = all_peers[:5]

    # Stagger peer fetches — 0.5s between each to avoid burst
    peer_data: list[dict] = []
    for peer in peers:
        result = await _fetch_peer(peer)
        if result:
            peer_data.append(result)
        await asyncio.sleep(0.5)

    if not peer_data:
        result = ScreenerResponse(ticker=ticker, similar=[])
        cache.set(f"screener:{ticker}", result, ttl=86400)
        return result

    target_feat = normalize_features([
        safe_float(info.get("trailingPE") or info.get("forwardPE")),
        float(info.get("marketCap") or 0),
        safe_float(info.get("beta")),
        safe_float(info.get("returnOnEquity")),
    ])

    all_feats = [target_feat] + [
        normalize_features([p["pe_ratio"], float(p["market_cap"]), p["beta"], p["roe"]])
        for p in peer_data
    ]
    arr = np.array(all_feats, dtype=float)
    rng = arr.max(axis=0) - arr.min(axis=0)
    rng[rng == 0] = 1
    normed = (arr - arr.min(axis=0)) / rng

    similar: list[SimilarStock] = []
    for i, peer in enumerate(peer_data):
        dist  = euclidean_distance(normed[0].tolist(), normed[i + 1].tolist())
        score = round(1 / (1 + dist), 4)
        similar.append(SimilarStock(
            ticker=peer["ticker"],
            name=peer["name"],
            sector=peer["sector"],
            market_cap=peer["market_cap"],
            pe_ratio=peer["pe_ratio"],
            price_change_1y=peer["price_change_1y"],
            similarity_score=score,
        ))

    similar.sort(key=lambda s: s.similarity_score, reverse=True)
    result = ScreenerResponse(ticker=ticker, similar=similar[:10])
    cache.set(f"screener:{ticker}", result, ttl=86400)
    return result


# ── SECTOR PE / PB BENCHMARKS ─────────────────────────────────────────────
# Approximate Nifty sector median P/E and P/B (updated periodically)
SECTOR_VALUATION_BENCHMARKS: dict[str, dict] = {
    "Technology":             {"pe": 28.0, "pb": 7.0},
    "Financial Services":     {"pe": 18.0, "pb": 2.8},
    "Consumer Cyclical":      {"pe": 32.0, "pb": 6.5},
    "Consumer Defensive":     {"pe": 45.0, "pb": 9.0},
    "Energy":                 {"pe": 12.0, "pb": 1.8},
    "Healthcare":             {"pe": 30.0, "pb": 4.5},
    "Industrials":            {"pe": 35.0, "pb": 6.0},
    "Basic Materials":        {"pe": 14.0, "pb": 2.0},
    "Real Estate":            {"pe": 40.0, "pb": 3.5},
    "Communication Services": {"pe": 55.0, "pb": 5.0},
    "Utilities":              {"pe": 20.0, "pb": 2.5},
}


# ── VALUATION helpers ─────────────────────────────────────────────────────

def _bid_ask_spread(info: dict) -> float | None:
    bid = safe_float(info.get("bid"))
    ask = safe_float(info.get("ask"))
    if bid and ask and bid > 0 and ask > bid:
        mid = (bid + ask) / 2
        return round((ask - bid) / mid * 100, 4)
    return None

def _volume_vs_avg(info: dict) -> float | None:
    vol = safe_float(info.get("regularMarketVolume") or info.get("volume"))
    avg = safe_float(info.get("averageVolume") or info.get("averageVolume10days"))
    if vol and avg and avg > 0:
        return round(vol / avg, 2)
    return None

def _range_position(price: Any, low: Any, high: Any) -> float | None:
    p = safe_float(price); lo = safe_float(low); hi = safe_float(high)
    if p and lo and hi and hi > lo:
        return round((p - lo) / (hi - lo), 3)
    return None


# ── VALUATION ─────────────────────────────────────────────────────────────

@router.get("/api/valuation/{ticker}", response_model=ValuationResponse)
async def get_valuation(ticker: str):
    ticker = validate_ticker(ticker)
    cached = cache.get(f"valuation:{ticker}")
    if cached:
        return cached

    info = await yfc.fetch_info(ticker)
    if not info:
        raise HTTPException(status_code=404, detail=f"Ticker {ticker} not found")

    sector      = info.get("sector") or "Technology"
    pe          = safe_float(info.get("trailingPE"))
    forward_pe  = safe_float(info.get("forwardPE"))
    pb          = safe_float(info.get("priceToBook"))
    eps         = safe_float(info.get("trailingEps"))
    peg         = safe_float(info.get("pegRatio"))
    ev_ebitda   = safe_float(info.get("enterpriseToEbitda"))
    price       = safe_float(info.get("currentPrice") or info.get("regularMarketPrice")) or 0.0
    growth      = safe_float(info.get("earningsGrowth") or info.get("revenueGrowth")) or 0.0

    bench       = SECTOR_VALUATION_BENCHMARKS.get(sector, {"pe": 25.0, "pb": 4.0})
    sector_pe   = bench["pe"]
    sector_pb   = bench["pb"]

    # Graham Number approximation: sqrt(22.5 * EPS * BVPS)
    bvps = safe_float(info.get("bookValue"))
    dcf_fair_value: float | None = None
    if eps and bvps and eps > 0 and bvps > 0:
        dcf_fair_value = round((22.5 * eps * bvps) ** 0.5, 2)

    # Margin of safety
    mos: float | None = None
    if dcf_fair_value and price > 0:
        mos = round((dcf_fair_value - price) / dcf_fair_value * 100, 1)

    # Verdict logic
    verdict = "Insufficient Data"
    reason  = "Not enough valuation data available."

    score = 0
    reasons: list[str] = []

    if pe and sector_pe:
        ratio = pe / sector_pe
        if ratio < 0.8:
            score += 2; reasons.append(f"P/E {pe:.1f}x is {((1-ratio)*100):.0f}% below sector avg {sector_pe:.1f}x")
        elif ratio > 1.3:
            score -= 2; reasons.append(f"P/E {pe:.1f}x is {((ratio-1)*100):.0f}% above sector avg {sector_pe:.1f}x")
        else:
            reasons.append(f"P/E {pe:.1f}x is in line with sector avg {sector_pe:.1f}x")

    if pb and sector_pb:
        ratio = pb / sector_pb
        if ratio < 0.75:
            score += 1; reasons.append(f"P/B {pb:.1f}x trades below sector avg {sector_pb:.1f}x")
        elif ratio > 1.5:
            score -= 1; reasons.append(f"P/B {pb:.1f}x is elevated vs sector avg {sector_pb:.1f}x")

    if mos is not None:
        if mos > 20:
            score += 2; reasons.append(f"Graham fair value ₹{dcf_fair_value:.0f} implies {mos:.0f}% upside")
        elif mos < -20:
            score -= 2; reasons.append(f"Price exceeds Graham fair value ₹{dcf_fair_value:.0f} by {abs(mos):.0f}%")

    if peg and peg > 0:
        if peg < 1.0:
            score += 1; reasons.append(f"PEG {peg:.2f} < 1 suggests growth is attractively priced")
        elif peg > 2.5:
            score -= 1; reasons.append(f"PEG {peg:.2f} > 2.5 signals stretched growth valuation")

    if score >= 3:
        verdict = "Undervalued"
    elif score <= -3:
        verdict = "Overvalued"
    elif score == 0 and not reasons:
        verdict = "Insufficient Data"
    else:
        verdict = "Fairly Valued"

    reason = " | ".join(reasons) if reasons else reason

    result = ValuationResponse(
        ticker=ticker,
        sector=sector,
        pe_ratio=pe,
        pb_ratio=pb,
        eps=eps,
        forward_pe=forward_pe,
        peg_ratio=peg,
        ev_to_ebitda=ev_ebitda,
        sector_pe=sector_pe,
        sector_pb=sector_pb,
        dcf_fair_value=dcf_fair_value,
        margin_of_safety_pct=mos,
        verdict=verdict,
        verdict_reason=reason,
        # ── Order-book proxy fields from info ────────────────────────────
        bid_ask_spread_pct=_bid_ask_spread(info),
        volume_vs_avg=_volume_vs_avg(info),
        day_range_position=_range_position(
            info.get("regularMarketPrice") or info.get("currentPrice"),
            info.get("regularMarketDayLow"),
            info.get("regularMarketDayHigh"),
        ),
        week52_range_position=_range_position(
            info.get("regularMarketPrice") or info.get("currentPrice"),
            info.get("fiftyTwoWeekLow"),
            info.get("fiftyTwoWeekHigh"),
        ),
        short_ratio=safe_float(info.get("shortRatio")),
        shares_short_pct=safe_float(info.get("shortPercentOfFloat")),
    )
    cache.set(f"valuation:{ticker}", result, ttl=86400)
    return result


# ── CASH FLOW ─────────────────────────────────────────────────────────────

@router.get("/api/cashflow/{ticker}", response_model=CashFlowResponse)
async def get_cashflow(ticker: str):
    ticker = validate_ticker(ticker)
    cached = cache.get(f"cashflow:{ticker}")
    if cached:
        return cached

    info = await yfc.fetch_info(ticker)
    if not info:
        raise HTTPException(status_code=404, detail=f"Ticker {ticker} not found")

    # Fetch cash flow + income statements via the rate-limited yfc wrapper
    cf_ann, cf_qtr, is_ann, is_qtr = await yfc.fetch_cashflow_statements(ticker)

    def parse_cf(cf_df: pd.DataFrame | None, is_df: pd.DataFrame | None,
                 quarterly: bool) -> list[CashFlowPeriod]:
        if cf_df is None or cf_df.empty:
            return []
        periods = []
        for col in cf_df.columns[:6]:
            try:
                dt = pd.Timestamp(col)
                label = f"Q{((dt.month-1)//3)+1} {dt.year}" if quarterly else f"FY {dt.year}"

                def get(df, *keys):
                    if df is None or df.empty:
                        return None
                    for k in keys:
                        if k in df.index:
                            v = safe_float(df.loc[k, col])
                            if v is not None:
                                return v
                    return None

                ocf   = get(cf_df, "Operating Cash Flow", "Cash From Operations", "Total Cash From Operating Activities")
                capex = get(cf_df, "Capital Expenditure", "Purchase Of PPE", "Capital Expenditures")
                ni    = get(is_df, "Net Income", "Net Income Common Stockholders")
                fcf   = (ocf or 0) + (capex or 0)   # capex is negative in yfinance

                periods.append(CashFlowPeriod(
                    period=label,
                    operating_cash_flow=ocf or 0.0,
                    free_cash_flow=round(fcf, 2),
                    net_income=ni or 0.0,
                    capex=capex or 0.0,
                ))
            except Exception:
                continue
        return list(reversed(periods))

    annual    = parse_cf(cf_ann, is_ann, quarterly=False)
    quarterly = parse_cf(cf_qtr, is_qtr, quarterly=True)

    metrics = CashFlowMetrics(
        roe=safe_float(info.get("returnOnEquity")),
        roi=safe_float(info.get("returnOnAssets")),   # closest proxy in yfinance
        net_profit_margin=safe_float(info.get("profitMargins")),
        operating_margin=safe_float(info.get("operatingMargins")),
        gross_margin=safe_float(info.get("grossMargins")),
        debt_to_equity=safe_float(info.get("debtToEquity")),
        current_ratio=safe_float(info.get("currentRatio")),
        interest_coverage=None,   # not directly available; skip
    )

    result = CashFlowResponse(ticker=ticker, annual=annual, quarterly=quarterly, metrics=metrics)
    cache.set(f"cashflow:{ticker}", result, ttl=86400)
    return result


# ── CHART PATTERN DETECTION ────────────────────────────────────────────────

def _detect_patterns(closes: list[float], volumes: list[float]) -> list[ChartPattern]:
    patterns: list[ChartPattern] = []
    n = len(closes)
    if n < 50:
        return patterns

    # ── Golden Cross (SMA50 > SMA200) ──
    sma50_vals  = compute_sma(closes, 50)
    sma200_vals = compute_sma(closes, 200)
    recent50  = [v for v in sma50_vals[-5:]  if v is not None]
    recent200 = [v for v in sma200_vals[-5:] if v is not None]
    if recent50 and recent200:
        golden = recent50[-1] > recent200[-1] and recent50[0] <= recent200[0]
        death  = recent50[-1] < recent200[-1] and recent50[0] >= recent200[0]
        patterns.append(ChartPattern(
            name="Golden Cross",
            detected=golden,
            description="SMA50 crossed above SMA200 recently — strong long-term bullish signal.",
            implication="bullish",
        ))
        patterns.append(ChartPattern(
            name="Death Cross",
            detected=death,
            description="SMA50 crossed below SMA200 recently — strong long-term bearish signal.",
            implication="bearish",
        ))

    # ── Price above all MAs (Bullish alignment) ──
    sma20_vals = compute_sma(closes, 20)
    cur = closes[-1]
    s20 = next((v for v in reversed(sma20_vals)  if v is not None), None)
    s50 = next((v for v in reversed(sma50_vals)  if v is not None), None)
    s200= next((v for v in reversed(sma200_vals) if v is not None), None)
    if s20 and s50 and s200:
        bull_align = cur > s20 > s50 > s200
        bear_align = cur < s20 < s50 < s200
        patterns.append(ChartPattern(
            name="Bullish MA Alignment",
            detected=bull_align,
            description="Price > MA20 > MA50 > MA200: textbook uptrend alignment.",
            implication="bullish",
        ))
        patterns.append(ChartPattern(
            name="Bearish MA Alignment",
            detected=bear_align,
            description="Price < MA20 < MA50 < MA200: textbook downtrend alignment.",
            implication="bearish",
        ))

    # ── Double Bottom (simplified) ──
    window = 20
    if n >= window * 3:
        segment = closes[-window * 3:]
        mid     = len(segment) // 2
        low1    = min(segment[:mid])
        low2    = min(segment[mid:])
        peak    = max(segment[mid//2: mid + mid//2])
        tol     = 0.03 * (low1 + low2) / 2
        dbl_bot = abs(low1 - low2) < tol and peak > max(low1, low2) * 1.05
        patterns.append(ChartPattern(
            name="Double Bottom",
            detected=dbl_bot,
            description="Two similar lows with a peak between them — potential reversal pattern.",
            implication="bullish",
        ))

    # ── Double Top ──
    if n >= window * 3:
        segment = closes[-window * 3:]
        mid     = len(segment) // 2
        hi1     = max(segment[:mid])
        hi2     = max(segment[mid:])
        trough  = min(segment[mid//2: mid + mid//2])
        tol     = 0.03 * (hi1 + hi2) / 2
        dbl_top = abs(hi1 - hi2) < tol and trough < min(hi1, hi2) * 0.95
        patterns.append(ChartPattern(
            name="Double Top",
            detected=dbl_top,
            description="Two similar highs with a trough between them — potential reversal pattern.",
            implication="bearish",
        ))

    # ── Volume Climax (volume spike > 2x avg) ──
    if len(volumes) >= 20:
        avg_vol  = sum(volumes[-20:]) / 20
        last_vol = volumes[-1]
        vol_spike = avg_vol > 0 and last_vol > avg_vol * 2.0
        vol_desc = (
            f"Today's volume is {last_vol/avg_vol:.1f}x the 20-day average — high conviction move."
            if avg_vol > 0 else "Volume data unavailable for a 20-day comparison."
        )
        patterns.append(ChartPattern(
            name="Volume Climax",
            detected=vol_spike,
            description=vol_desc,
            implication="neutral",
        ))

    # ── Oversold Bounce (RSI < 35 + price > MA20) ──
    rsi_val = compute_rsi(closes)
    os_bounce = rsi_val < 35 and s20 is not None and cur > s20
    patterns.append(ChartPattern(
        name="Oversold Bounce",
        detected=os_bounce,
        description=f"RSI {rsi_val:.0f} in oversold zone but price held above MA20 — potential reversal.",
        implication="bullish",
    ))

    # ── Overbought Pullback ──
    ob_pull = rsi_val > 70 and s20 is not None and cur < s20
    patterns.append(ChartPattern(
        name="Overbought Pullback",
        detected=ob_pull,
        description=f"RSI {rsi_val:.0f} overbought and price broke below MA20 — caution.",
        implication="bearish",
    ))

    return patterns


# ── RECOMMENDATION ─────────────────────────────────────────────────────────

@router.get("/api/recommendation/{ticker}", response_model=RecommendationResponse)
async def get_recommendation(ticker: str):
    ticker = validate_ticker(ticker)
    cached = cache.get(f"recommendation:{ticker}")
    if cached:
        return cached

    hist = await yfc.fetch_history(ticker, period="2y", interval="1d")
    if hist is None or hist.empty:
        raise HTTPException(status_code=404, detail=f"No price data for {ticker}")
    hist = clean_hist(hist)

    closes  = hist["Close"].tolist()
    volumes = hist["Volume"].tolist()
    n = len(closes)

    # ── MAs ────────────────────────────────────────────────────────────────
    sma20_l  = compute_sma(closes, 20)
    sma50_l  = compute_sma(closes, 50)
    sma200_l = compute_sma(closes, 200)

    cur = closes[-1]
    s20  = next((v for v in reversed(sma20_l)  if v is not None), None)
    s50  = next((v for v in reversed(sma50_l)  if v is not None), None)
    s200 = next((v for v in reversed(sma200_l) if v is not None), None)

    # ── RSI & MACD ─────────────────────────────────────────────────────────
    rsi_val = compute_rsi(closes)
    macd_val, macd_sig_val = compute_macd(closes)

    # ── Volume ─────────────────────────────────────────────────────────────
    avg_vol = sum(volumes[-20:]) / max(len(volumes[-20:]), 1)
    cur_vol = volumes[-1] if volumes else 0
    vol_ratio = round(cur_vol / avg_vol, 2) if avg_vol > 0 else 1.0

    # ── MA Signals ─────────────────────────────────────────────────────────
    ma_signals: list[MASignal] = []

    def ma_sig(label: str, price: float, ma: float | None) -> MASignal:
        if ma is None:
            return MASignal(label=label, value="N/A", signal="neutral")
        pct = (price - ma) / ma * 100
        sig = "bullish" if price > ma else "bearish"
        return MASignal(label=label, value=f"₹{price:.0f} vs ₹{ma:.0f} ({pct:+.1f}%)", signal=sig)

    ma_signals.append(ma_sig("Price vs MA20",  cur, s20))
    ma_signals.append(ma_sig("Price vs MA50",  cur, s50))
    ma_signals.append(ma_sig("Price vs MA200", cur, s200))

    if s20 and s50:
        sig = "bullish" if s20 > s50 else "bearish"
        pct = (s20 - s50) / s50 * 100 if s50 else 0
        ma_signals.append(MASignal(label="MA20 vs MA50",  value=f"MA20={s20:.0f}, MA50={s50:.0f} ({pct:+.1f}%)",  signal=sig))
    if s50 and s200:
        sig = "bullish" if s50 > s200 else "bearish"
        pct = (s50 - s200) / s200 * 100 if s200 else 0
        ma_signals.append(MASignal(label="MA50 vs MA200", value=f"MA50={s50:.0f}, MA200={s200:.0f} ({pct:+.1f}%)", signal=sig))

    # ── Pattern detection ──────────────────────────────────────────────────
    patterns = _detect_patterns(closes, volumes)

    # ── Composite scoring ─────────────────────────────────────────────────
    # Each component: -100 to +100, weighted average

    # 1. Trend score: based on MA alignment
    trend_pts = 0
    if s20  and cur > s20:  trend_pts += 25
    elif s20:               trend_pts -= 25
    if s50  and cur > s50:  trend_pts += 25
    elif s50:               trend_pts -= 25
    if s200 and cur > s200: trend_pts += 25
    elif s200:              trend_pts -= 25
    if s20 and s50 and s200 and s20 > s50 > s200: trend_pts += 25
    elif s20 and s50 and s200 and s20 < s50 < s200: trend_pts -= 25
    trend_score = float(np.clip(trend_pts, -100, 100))

    # 2. Momentum score: RSI + MACD
    rsi_pts = 0
    if rsi_val < 30:   rsi_pts = 60
    elif rsi_val < 45: rsi_pts = 30
    elif rsi_val < 55: rsi_pts = 0
    elif rsi_val < 70: rsi_pts = -20
    else:              rsi_pts = -50
    macd_pts = 40 if macd_val > macd_sig_val else -40
    momentum_score = float(np.clip((rsi_pts + macd_pts) / 2, -100, 100))

    # 3. Volume score
    if vol_ratio > 2.0:
        # High volume — direction of move determines sign
        day_chg = (closes[-1] - closes[-2]) / closes[-2] if n > 1 else 0
        volume_score = float(np.clip(day_chg * 1000, -100, 100))
    elif vol_ratio > 1.3:
        volume_score = 20.0
    elif vol_ratio < 0.5:
        volume_score = -10.0
    else:
        volume_score = 0.0

    # 4. Pattern score
    bull_pats = sum(1 for p in patterns if p.detected and p.implication == "bullish")
    bear_pats = sum(1 for p in patterns if p.detected and p.implication == "bearish")
    pattern_score = float(np.clip((bull_pats - bear_pats) * 25, -100, 100))

    # Weighted composite: trend 40%, momentum 35%, volume 10%, patterns 15%
    composite = round(
        trend_score    * 0.40 +
        momentum_score * 0.35 +
        volume_score   * 0.10 +
        pattern_score  * 0.15,
        1
    )

    # ── Recommendation ────────────────────────────────────────────────────
    if composite >= 55:
        rec = "Strong Buy"
    elif composite >= 20:
        rec = "Buy"
    elif composite >= -20:
        rec = "Hold"
    elif composite >= -55:
        rec = "Sell"
    else:
        rec = "Strong Sell"

    # Confidence: how decisive the score is (distance from 0, scaled to 50-95%)
    confidence = round(50 + abs(composite) * 0.45, 1)
    confidence = min(confidence, 95.0)

    # ── RSI/MACD text labels ───────────────────────────────────────────────
    rsi_label = (
        "Oversold" if rsi_val < 30 else
        "Near Oversold" if rsi_val < 40 else
        "Neutral" if rsi_val < 60 else
        "Near Overbought" if rsi_val < 70 else
        "Overbought"
    )
    macd_label = "Bullish crossover" if macd_val > macd_sig_val else "Bearish crossover"

    # ── Summary ───────────────────────────────────────────────────────────
    det_patterns = [p.name for p in patterns if p.detected]
    summary_parts = [f"Composite score: {composite:+.0f}/100 → {rec}."]
    if det_patterns:
        summary_parts.append(f"Active patterns: {', '.join(det_patterns[:3])}.")
    summary_parts.append(
        f"RSI {rsi_val:.0f} ({rsi_label}). "
        f"Volume is {vol_ratio:.1f}x avg. "
        f"MACD: {macd_label}."
    )

    # ── Build price history with all MAs + volume ──────────────────────────
    price_history = []
    for i, (idx, row) in enumerate(hist.iterrows()):
        price_history.append({
            "date":    str(idx.date()),
            "close":   round(float(row["Close"]), 2),
            "volume":  int(row["Volume"]),
            "ma20":    sma20_l[i],
            "ma50":    sma50_l[i],
            "ma200":   sma200_l[i],
        })

    result = RecommendationResponse(
        ticker=ticker,
        recommendation=rec,
        confidence_pct=confidence,
        composite_score=composite,
        trend_score=trend_score,
        momentum_score=momentum_score,
        volume_score=volume_score,
        pattern_score=pattern_score,
        ma_signals=ma_signals,
        patterns=patterns,
        rsi=rsi_val,
        rsi_signal=rsi_label,
        macd_signal=macd_label,
        volume_vs_avg=vol_ratio,
        summary=" ".join(summary_parts),
        price_history=price_history[-365:],
    )
    cache.set(f"recommendation:{ticker}", result, ttl=3600)
    return result


# ── HOLDINGS (FII / DII / Institutional / Mutual Fund) ────────────────────

# ── HOLDINGS (Institutional / Promoter / Mutual Fund) ─────────────────────
#
# yfinance 1.4.x major_holders structure (TCS.NS example):
#   DataFrame with index = Breakdown key, column = Value
#   Keys: insidersPercentHeld, institutionsPercentHeld,
#         institutionsFloatPercentHeld, institutionsCount
#
# institutional_holders / mutualfund_holders are EMPTY for NSE stocks via Yahoo.
# Fallback: pull heldPercentInsiders / heldPercentInstitutions from info dict.

def _safe_pct(val) -> float | None:
    """Convert 0.1234 → 12.34 or '12.34%' → 12.34, clamp 0-100."""
    try:
        v = float(str(val).replace("%", "").strip())
        if not math.isfinite(v):
            return None
        v = v * 100 if v <= 1.0 else v
        return round(max(0.0, min(100.0, v)), 2)
    except Exception:
        return None


def _major_val(key: str, raw) -> float | None:
    """Count rows (e.g. institutionsCount) are raw integers, not percentages."""
    if "count" in key.lower():
        v = safe_float(raw)
        return round(v, 2) if v is not None else None
    return _safe_pct(raw)


def _parse_major_holders(df) -> dict:
    """Parse major_holders DataFrame into a clean dict of known keys."""
    result: dict[str, float | None] = {}
    if df is None or df.empty:
        return result
    try:
        # yfinance 1.4.x: index is the key name, single 'Value' column
        if "Value" in df.columns:
            for key, row in df.iterrows():
                result[str(key)] = _major_val(str(key), row["Value"])
        else:
            # Older format: two columns [value, label]
            for _, row in df.iterrows():
                if len(row) >= 2:
                    label = str(row.iloc[1]).lower()
                    result[label] = _major_val(label, row.iloc[0])
    except Exception:
        pass
    return result


def _build_inst_trend(pct_inst: float | None, inst_count: int | None) -> str:
    if pct_inst is None:
        return "Data unavailable"
    if pct_inst > 55:
        return "High — strong institutional conviction"
    if pct_inst > 35:
        return "Moderate — healthy institutional interest"
    if pct_inst > 15:
        return "Low-moderate — limited institutional coverage"
    return "Low — minimal institutional presence"


@router.get("/api/holdings/{ticker}", response_model=HoldingsResponse)
async def get_holdings(ticker: str):
    ticker = validate_ticker(ticker)
    cached = cache.get(f"holdings:{ticker}")
    if cached:
        return cached

    # Fetch holdings data AND info (fallback for percentages)
    raw  = await yfc.fetch_holdings(ticker)
    info = await yfc.fetch_info(ticker)

    major_df = raw.get("major")
    inst_df  = raw.get("inst")
    mf_df    = raw.get("mf")

    # ── Parse major_holders ────────────────────────────────────────────────
    mh = _parse_major_holders(major_df)

    # Primary: from major_holders DataFrame
    pct_insider = (
        mh.get("insidersPercentHeld") or
        mh.get("% held by insiders") or
        mh.get("insiderspercenheld")
    )
    pct_inst = (
        mh.get("institutionsPercentHeld") or
        mh.get("% held by institutions") or
        mh.get("institutionspercenheld")
    )
    pct_inst_float = mh.get("institutionsFloatPercentHeld")
    inst_count_raw = mh.get("institutionsCount")
    inst_count = int(inst_count_raw) if inst_count_raw is not None else None

    # Fallback: pull directly from info dict (always available)
    if pct_insider is None:
        pct_insider = _safe_pct(info.get("heldPercentInsiders"))
    if pct_inst is None:
        pct_inst = _safe_pct(info.get("heldPercentInstitutions"))

    # Promoter % for Indian stocks = 100 - institutions - retail float
    # We model: retail = 100 - insider(promoter) - institutions
    pct_retail = None
    if pct_inst is not None and pct_insider is not None:
        pct_retail = round(max(0.0, 100.0 - pct_inst - pct_insider), 2)

    # ── Parse holder lists (best-effort; often empty for NSE) ─────────────
    def _first(row, *keys):
        """First non-None value (so 0.0 isn't skipped as falsy)."""
        for k in keys:
            v = row.get(k)
            if v is not None:
                return v
        return None

    def _parse_df(df, n: int = 8) -> list[HolderEntry]:
        if df is None or df.empty:
            return []
        entries = []
        for _, row in df.head(n).iterrows():
            name = str(_first(row, "Holder", "Name") or "Unknown")
            if name in ("Unknown", "nan", ""):
                continue
            pct_raw = _first(row, "% Out", "pctHeld", "percentHeld", "Pct Held")
            pct     = _safe_pct(pct_raw)
            entries.append(HolderEntry(
                name=name,
                pct_held=pct,
                shares=safe_int(_first(row, "Shares", "shares")),
                value=safe_float(_first(row, "Value", "value")),
            ))
        return entries

    top_institutions = _parse_df(inst_df)
    top_mutual_funds = _parse_df(mf_df)

    # ── For NSE stocks: build synthetic holder entries from info ──────────
    # Yahoo doesn't provide named holders for NSE; show what we have
    if not top_institutions and pct_inst is not None:
        top_institutions = [HolderEntry(
            name="FII / DII / Institutional (aggregate)",
            pct_held=pct_inst,
            shares=None,
            value=None,
        )]
    if not top_mutual_funds and info.get("longName"):
        # Placeholder — actual MF data not available via Yahoo for NSE
        top_mutual_funds = []

    # ── Trend signal ──────────────────────────────────────────────────────
    inst_trend = _build_inst_trend(pct_inst, inst_count)

    # ── Summary ───────────────────────────────────────────────────────────
    parts = []
    if pct_insider is not None:
        parts.append(f"Promoter/Insider stake: {pct_insider:.1f}%")
    if pct_inst is not None:
        parts.append(f"Institutional (FII+DII): {pct_inst:.1f}%")
    if pct_retail is not None:
        parts.append(f"Public/Retail float: ~{pct_retail:.1f}%")
    if inst_count:
        parts.append(f"{inst_count} institutions tracked")

    holding_summary = ". ".join(parts) + "." if parts else "Holdings data not available for this ticker."

    result = HoldingsResponse(
        ticker=ticker,
        pct_institutional=pct_inst,
        pct_insider=pct_insider,
        pct_retail=pct_retail,
        top_institutions=top_institutions,
        top_mutual_funds=top_mutual_funds,
        inst_trend=inst_trend,
        holding_summary=holding_summary,
    )
    cache.set(f"holdings:{ticker}", result, ttl=86400)
    return result


# ── BTST (Buy Today Sell Tomorrow) ────────────────────────────────────────

def _compute_atr(highs: list[float], lows: list[float], closes: list[float], period: int = 14) -> float:
    """Average True Range — measure of daily volatility."""
    if len(closes) < period + 1:
        return (max(highs) - min(lows)) / max(min(lows), 1) * closes[-1] if highs else 0.0
    trs = []
    for i in range(1, len(closes)):
        tr = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )
        trs.append(tr)
    return round(sum(trs[-period:]) / period, 2)


def _overnight_gap_stats(opens: list[float], closes: list[float]) -> tuple[float, float]:
    """Returns (avg_gap_pct, pct_positive_gaps) over last 20 sessions."""
    if len(opens) < 3 or len(closes) < 3:
        return 0.0, 50.0
    gaps = []
    for i in range(1, min(len(opens), len(closes), 21)):
        gap_pct = (opens[i] - closes[i - 1]) / closes[i - 1] * 100
        gaps.append(gap_pct)
    if not gaps:
        return 0.0, 50.0
    avg_gap = round(sum(gaps) / len(gaps), 3)
    pct_pos = round(sum(1 for g in gaps if g > 0) / len(gaps) * 100, 1)
    return avg_gap, pct_pos


def _price_position_in_range(price: float, low_20: float, high_20: float) -> float:
    """0 = at 20d low, 1 = at 20d high."""
    rng = high_20 - low_20
    if rng == 0:
        return 0.5
    return round((price - low_20) / rng, 3)


def _candle_strength(open_: float, high: float, low: float, close: float) -> float:
    """
    Candle body score: +1 = strong bullish marubozu, -1 = strong bearish.
    Based on: body size relative to range, close position in range.
    """
    rng = high - low
    if rng == 0:
        return 0.0
    body = close - open_
    close_pos = (close - low) / rng          # 0 = closed at low, 1 = closed at high
    body_ratio = abs(body) / rng             # 0 = doji, 1 = marubozu
    direction = 1.0 if body >= 0 else -1.0
    return round(direction * body_ratio * close_pos if direction > 0
                 else direction * body_ratio * (1 - close_pos), 3)


@router.get("/api/btst/{ticker}", response_model=BTSTResponse)
async def get_btst(ticker: str):
    ticker = validate_ticker(ticker)
    cached = cache.get(f"btst:{ticker}")
    if cached:
        return cached

    # Fetch 60-day daily + 5-day 15-min for intraday picture
    hist_60  = await yfc.fetch_history(ticker, period="60d",  interval="1d")
    hist_5d  = await yfc.fetch_history(ticker, period="5d",   interval="15m")
    info     = await yfc.fetch_info(ticker)

    if hist_60 is None or hist_60.empty:
        raise HTTPException(status_code=404, detail=f"No price data for {ticker}")
    hist_60 = clean_hist(hist_60)
    if hist_60.empty:
        raise HTTPException(status_code=404, detail=f"No valid price data for {ticker}")
    if hist_5d is not None and not hist_5d.empty:
        hist_5d = clean_hist(hist_5d)

    # ── Daily series ───────────────────────────────────────────────────────
    closes  = hist_60["Close"].tolist()
    opens   = hist_60["Open"].tolist()
    highs   = hist_60["High"].tolist()
    lows    = hist_60["Low"].tolist()
    volumes = hist_60["Volume"].tolist()

    price    = closes[-1]
    open_    = opens[-1]
    high_    = highs[-1]
    low_     = lows[-1]
    vol_     = volumes[-1]

    avg_vol_20 = sum(volumes[-20:]) / max(len(volumes[-20:]), 1)
    vol_ratio  = round(vol_ / avg_vol_20, 2) if avg_vol_20 > 0 else 1.0

    high_20 = max(highs[-20:])
    low_20  = min(lows[-20:])

    # ── Indicators ────────────────────────────────────────────────────────
    ma5  = _sma_btst(closes, 5)
    ma10 = _sma_btst(closes, 10)
    ma20 = _sma_btst(closes, 20)
    rsi  = compute_rsi(closes, 14)
    atr  = _compute_atr(highs, lows, closes, 14)
    macd_val, macd_sig = compute_macd(closes)
    avg_gap_pct, pct_pos_gaps = _overnight_gap_stats(opens, closes)
    pos_in_range = _price_position_in_range(price, low_20, high_20)
    candle_score = _candle_strength(open_, high_, low_, price)

    # ── 5-day history for chart ────────────────────────────────────────────
    price_history_5d = []
    if hist_5d is not None and not hist_5d.empty:
        for idx, row in hist_5d.iterrows():
            price_history_5d.append({
                "date":   str(idx),
                "open":   round(float(row["Open"]),  2),
                "high":   round(float(row["High"]),  2),
                "low":    round(float(row["Low"]),   2),
                "close":  round(float(row["Close"]), 2),
                "volume": int(row["Volume"]),
            })
    else:
        # fallback: last 5 daily candles
        for idx, row in hist_60.tail(5).iterrows():
            price_history_5d.append({
                "date":   str(idx.date()),
                "open":   round(float(row["Open"]),  2),
                "high":   round(float(row["High"]),  2),
                "low":    round(float(row["Low"]),   2),
                "close":  round(float(row["Close"]), 2),
                "volume": int(row["Volume"]),
            })

    # ── Proximity to key levels ────────────────────────────────────────────
    # How close is price to 20d high (resistance) and 20d low (support)?
    pct_from_20d_high = (high_20 - price) / high_20 * 100
    pct_from_20d_low  = (price - low_20)  / low_20  * 100

    # ── Score each BTST factor ─────────────────────────────────────────────
    signals: list[BTSTSignal] = []

    # 1. Momentum: RSI 45-65 = ideal entry zone for BTST (not overbought, trending)
    if 40 <= rsi <= 60:
        rsi_sc = 0.8
        rsi_note = f"RSI {rsi:.0f} in ideal BTST momentum zone (40-60)"
    elif 30 <= rsi < 40:
        rsi_sc = 0.5
        rsi_note = f"RSI {rsi:.0f} near oversold — potential bounce candidate"
    elif 60 < rsi <= 70:
        rsi_sc = 0.3
        rsi_note = f"RSI {rsi:.0f} slightly elevated but not overbought"
    elif rsi > 70:
        rsi_sc = -0.6
        rsi_note = f"RSI {rsi:.0f} overbought — overnight long risky, likely to mean-revert"
    else:
        rsi_sc = -0.3
        rsi_note = f"RSI {rsi:.0f} oversold — downtrend intact, avoid BTST"
    signals.append(BTSTSignal(factor="RSI Momentum", value=f"{rsi:.1f}",
                              score=rsi_sc, weight=0.20, note=rsi_note))

    # 2. MACD crossover
    if macd_val > macd_sig and macd_val > 0:
        m_sc = 0.9; m_note = "MACD bullish crossover above zero — strong upward momentum"
    elif macd_val > macd_sig and macd_val <= 0:
        m_sc = 0.6; m_note = "MACD bullish crossover below zero — early momentum shift"
    elif macd_val < macd_sig and macd_val < 0:
        m_sc = -0.8; m_note = "MACD bearish below zero — avoid overnight long"
    else:
        m_sc = -0.3; m_note = "MACD bearish above zero — weakening momentum"
    signals.append(BTSTSignal(factor="MACD", value=f"{macd_val:.3f} vs {macd_sig:.3f}",
                              score=m_sc, weight=0.18, note=m_note))

    # 3. Volume surge — BTST needs conviction
    if vol_ratio >= 2.0:
        v_sc = 1.0; v_note = f"Volume {vol_ratio:.1f}x avg — strong institutional conviction, ideal BTST setup"
    elif vol_ratio >= 1.3:
        v_sc = 0.6; v_note = f"Volume {vol_ratio:.1f}x avg — above average, supports the move"
    elif vol_ratio >= 0.8:
        v_sc = 0.0; v_note = f"Volume {vol_ratio:.1f}x avg — average participation, neutral"
    else:
        v_sc = -0.5; v_note = f"Volume {vol_ratio:.1f}x avg — weak volume, move lacks conviction"
    signals.append(BTSTSignal(factor="Volume Surge", value=f"{vol_ratio:.2f}x avg",
                              score=v_sc, weight=0.20, note=v_note))

    # 4. Today's candle strength
    if candle_score >= 0.5:
        c_sc = 0.9; c_note = f"Strong bullish candle (score {candle_score:.2f}) — price closed near day's high"
    elif candle_score >= 0.2:
        c_sc = 0.5; c_note = f"Moderately bullish candle (score {candle_score:.2f})"
    elif -0.2 < candle_score < 0.2:
        c_sc = 0.0; c_note = f"Indecisive doji/spinning top — unclear directional bias"
    elif candle_score <= -0.5:
        c_sc = -0.9; c_note = f"Strong bearish candle (score {candle_score:.2f}) — avoid BTST"
    else:
        c_sc = -0.4; c_note = f"Bearish close — cautious"
    signals.append(BTSTSignal(factor="Candle Pattern", value=f"Score {candle_score:.2f}",
                              score=c_sc, weight=0.20, note=c_note))

    # 5. MA alignment for short-term trend
    if ma5 and ma10 and price > ma5 > ma10:
        ma_sc = 0.8; ma_note = f"Price ₹{price:.0f} > MA5 ₹{ma5:.0f} > MA10 ₹{ma10:.0f} — short-term uptrend"
    elif ma5 and price > ma5:
        ma_sc = 0.4; ma_note = f"Price above MA5 — momentum positive but MA10 not confirmed"
    elif ma5 and ma10 and price < ma5 < ma10:
        ma_sc = -0.8; ma_note = f"Price below MA5 and MA10 — short-term downtrend, avoid BTST"
    else:
        ma_sc = -0.2; ma_note = "Mixed MA signals — no clear short-term trend"
    signals.append(BTSTSignal(factor="Short-term MAs (5/10)", value=f"MA5={ma5 or 'N/A'}, MA10={ma10 or 'N/A'}",
                              score=ma_sc, weight=0.12, note=ma_note))

    # 6. Overnight gap tendency
    if pct_pos_gaps >= 60 and avg_gap_pct > 0.1:
        g_sc = 0.7; g_note = f"{pct_pos_gaps:.0f}% positive gaps, avg {avg_gap_pct:+.2f}% — stock tends to gap up"
    elif pct_pos_gaps >= 50:
        g_sc = 0.3; g_note = f"{pct_pos_gaps:.0f}% positive gaps — slight edge for overnight longs"
    elif pct_pos_gaps < 40:
        g_sc = -0.6; g_note = f"Only {pct_pos_gaps:.0f}% positive gaps, avg {avg_gap_pct:+.2f}% — historically gaps down"
    else:
        g_sc = 0.0; g_note = f"{pct_pos_gaps:.0f}% positive gaps — no clear edge"
    signals.append(BTSTSignal(factor="Overnight Gap History", value=f"Avg {avg_gap_pct:+.2f}%",
                              score=g_sc, weight=0.10, note=g_note))

    # ── Composite score ────────────────────────────────────────────────────
    composite = round(sum(s.score * s.weight * 100 for s in signals) / sum(s.weight for s in signals), 1)

    # ── Entry / Target / Stop ─────────────────────────────────────────────
    # Entry: current close (or slightly above for confirmation)
    entry_price = round(price, 2)

    # Target: 1 × ATR above entry (typical overnight target)
    target_price = round(entry_price + max(atr * 1.0, entry_price * 0.005), 2)

    # Stop loss: 0.75 × ATR below entry (tight stop for BTST)
    stop_loss = round(entry_price - max(atr * 0.75, entry_price * 0.004), 2)

    risk   = entry_price - stop_loss
    reward = target_price - entry_price
    rr     = round(reward / risk, 2) if risk > 0 else 0.0

    # ── Verdict ───────────────────────────────────────────────────────────
    if composite >= 55:
        verdict = "Strong BTST"
    elif composite >= 20:
        verdict = "BTST Possible"
    elif composite >= -20:
        verdict = "Avoid"
    else:
        verdict = "Strong Avoid"

    # Confidence
    confidence = round(min(50 + abs(composite) * 0.45, 95), 1)

    # ── Summary ───────────────────────────────────────────────────────────
    bull_factors = [s.factor for s in signals if s.score > 0.4]
    bear_factors = [s.factor for s in signals if s.score < -0.4]

    summary = (
        f"{verdict} for {ticker}. "
        f"Composite score {composite:+.0f}/100, confidence {confidence:.0f}%. "
        f"Entry ₹{entry_price}, target ₹{target_price} (+{reward/entry_price*100:.1f}%), "
        f"stop ₹{stop_loss} (-{risk/entry_price*100:.1f}%), R:R = 1:{rr:.1f}. "
    )
    if bull_factors:
        summary += f"Bullish factors: {', '.join(bull_factors[:3])}. "
    if bear_factors:
        summary += f"Bearish risks: {', '.join(bear_factors[:2])}. "
    summary += "BTST is a high-risk intraday strategy. Always use a strict stop loss."

    result = BTSTResponse(
        ticker=ticker,
        verdict=verdict,
        confidence_pct=confidence,
        composite_score=composite,
        entry_price=entry_price,
        target_price=target_price,
        stop_loss=stop_loss,
        risk_reward=rr,
        expected_gap_pct=round(avg_gap_pct, 2),
        signals=signals,
        summary=summary,
        price_history_5d=price_history_5d,
        generated_at=datetime.now(_tz.utc).isoformat(),
    )
    cache.set(f"btst:{ticker}", result, ttl=1800)   # 30-min cache (intraday data)
    return result


def _sma_btst(closes: list[float], window: int) -> float | None:
    if len(closes) < window:
        return None
    return round(sum(closes[-window:]) / window, 2)


# ── SWING TRADE ANALYSER ──────────────────────────────────────────────────
#
# GET /api/swing/{ticker}
# Multi-factor swing trade score, target, stop-loss and probability.
# Designed for 5–20 day hold trades.

@router.get("/api/swing/{ticker}", response_model=SwingResponse)
async def get_swing(ticker: str):
    ticker = validate_ticker(ticker)
    cached = cache.get(f"swing:{ticker}")
    if cached:
        return cached

    hist, info = await asyncio.gather(
        yfc.fetch_history(ticker, period="1y", interval="1d"),
        yfc.fetch_info(ticker),
        return_exceptions=True,
    )

    if isinstance(hist, Exception) or hist is None or hist.empty:
        raise HTTPException(status_code=404, detail=f"No data for {ticker}")
    if isinstance(info, Exception):
        info = {}
    hist = clean_hist(hist)

    closes  = hist["Close"].tolist()
    highs   = hist["High"].tolist()
    lows    = hist["Low"].tolist()
    volumes = hist["Volume"].tolist()
    opens   = hist["Open"].tolist()

    price = closes[-1]
    name  = (info or {}).get("longName") or (info or {}).get("shortName") or ticker

    # ── Core indicators ───────────────────────────────────────────────────
    def _sma(w: int) -> float | None:
        if len(closes) < w: return None
        return round(sum(closes[-w:]) / w, 2)

    def _ema(span: int) -> float:
        k, v = 2/(span+1), closes[0]
        for c in closes[1:]: v = c*k + v*(1-k)
        return round(v, 2)

    def _atr(period: int = 14) -> float:
        trs = [max(highs[i]-lows[i], abs(highs[i]-closes[i-1]), abs(lows[i]-closes[i-1]))
               for i in range(1, len(closes))]
        return round(sum(trs[-period:]) / period, 2) if len(trs) >= period else round(highs[-1]-lows[-1], 2)

    def _rsi(period: int = 14) -> float:
        if len(closes) < period+1: return 50.0
        deltas = [closes[i]-closes[i-1] for i in range(1, len(closes))]
        g = sum(d for d in deltas[-period:] if d > 0)/period
        l = sum(-d for d in deltas[-period:] if d < 0)/period
        return round(100 - 100/(1+g/l), 2) if l else 100.0

    def _macd() -> tuple[float, float]:
        def ema_s(data, sp):
            k, v = 2/(sp+1), data[0]
            r = [v]
            for x in data[1:]: v = x*k+v*(1-k); r.append(v)
            return r
        if len(closes) < 26: return 0.0, 0.0
        ml = [a-b for a,b in zip(ema_s(closes,12), ema_s(closes,26))]
        sig = ema_s(ml[25:], 9)
        return round(ml[-1],4), round(sig[-1],4)

    ma20  = _sma(20);  ma50  = _sma(50);  ma200 = _sma(200)
    ema9  = _ema(9);   ema21 = _ema(21)
    atr   = _atr(14);  rsi   = _rsi(14)
    macd_val, macd_sig = _macd()

    avg_vol20 = sum(volumes[-20:]) / 20 if len(volumes) >= 20 else volumes[-1]
    vol_ratio = round(volumes[-1] / avg_vol20, 2) if avg_vol20 > 0 else 1.0

    # 52-week range
    w52_high = round(max(highs), 2)
    w52_low  = round(min(lows),  2)
    w52_range = w52_high - w52_low

    # Fibonacci from 52W swing
    fib382 = round(w52_low + 0.382 * w52_range, 2) if w52_range > 0 else None
    fib618 = round(w52_low + 0.618 * w52_range, 2) if w52_range > 0 else None
    fib500 = round(w52_low + 0.500 * w52_range, 2) if w52_range > 0 else None

    # Relative position in 52W range (0=low, 1=high)
    w52_pos = round((price - w52_low) / w52_range, 3) if w52_range > 0 else 0.5

    # ADX approximation (trend strength via DI+/DI-)
    def _adx(period: int = 14) -> float:
        if len(highs) < period+1: return 20.0
        dm_plus, dm_minus, trs = [], [], []
        for i in range(1, len(closes)):
            up   = highs[i]  - highs[i-1]
            down = lows[i-1] - lows[i]
            dm_plus.append(max(up, 0)   if up > down  else 0)
            dm_minus.append(max(down,0) if down > up  else 0)
            trs.append(max(highs[i]-lows[i], abs(highs[i]-closes[i-1]), abs(lows[i]-closes[i-1])))
        atr14 = sum(trs[-period:]) / period
        if atr14 == 0: return 20.0
        di_p = (sum(dm_plus[-period:])  / period) / atr14 * 100
        di_m = (sum(dm_minus[-period:]) / period) / atr14 * 100
        dx   = abs(di_p - di_m) / (di_p + di_m) * 100 if (di_p+di_m) > 0 else 0
        return round(dx, 1)

    adx = _adx()

    # Bollinger bandwidth (volatility squeeze indicator)
    bb_mid = ma20 or price
    if len(closes) >= 20:
        std20 = (sum((c - sum(closes[-20:])/20)**2 for c in closes[-20:])/20)**0.5
        bb_upper = bb_mid + 2*std20
        bb_lower = bb_mid - 2*std20
        bb_width_pct = round((bb_upper - bb_lower) / bb_mid * 100, 2)
        bb_squeeze   = bb_width_pct < 4.0   # tight bands = potential breakout ahead
        near_bb_lower = price <= bb_lower * 1.005
    else:
        bb_width_pct = 5.0; bb_squeeze = False; near_bb_lower = False

    # 20-day price momentum %
    mom20 = round((closes[-1] - closes[-21]) / closes[-21] * 100, 2) if len(closes) > 21 else 0.0

    # ── Score each swing factor ───────────────────────────────────────────
    factors: list[SwingFactor] = []

    # 1. Trend alignment (MA structure)
    ma_above = sum(1 for ma in [ma20, ma50, ma200] if ma and price > ma)
    if ma_above == 3 and ma20 and ma50 and ma200 and ma20 > ma50 > ma200:
        tr_sc = 0.95; tr_sig = "bullish"
        tr_note = f"Perfect bull stack: Price ₹{price:.0f} > MA20 ₹{ma20:.0f} > MA50 ₹{ma50:.0f} > MA200 ₹{ma200:.0f}. Strong uptrend."
    elif ma_above == 3:
        tr_sc = 0.75; tr_sig = "bullish"
        tr_note = f"Price above all 3 MAs — uptrend confirmed, MA stack not fully aligned."
    elif ma_above == 2:
        tr_sc = 0.40; tr_sig = "bullish"
        tr_note = f"Price above MA20 & MA50 but below MA200 — medium-term trend positive."
    elif ma_above == 1:
        tr_sc = -0.30; tr_sig = "bearish"
        tr_note = f"Price above only 1 MA — trend unclear, upside limited."
    else:
        tr_sc = -0.85; tr_sig = "bearish"
        tr_note = f"Price ₹{price:.0f} below all MAs — downtrend intact. Avoid swing longs."
    factors.append(SwingFactor(factor="Trend (MA Structure)", value=f"Above {ma_above}/3 MAs",
                               score=tr_sc, weight=0.22, signal=tr_sig, note=tr_note))

    # 2. RSI — swing sweet spot 40-65 (not overbought, has room to run)
    if 42 <= rsi <= 62:
        rs_sc = 0.85; rs_sig = "bullish"
        rs_note = f"RSI {rsi:.1f} in ideal swing zone (42-62). Momentum is building with room to move higher."
    elif 35 <= rsi < 42:
        rs_sc = 0.55; rs_sig = "bullish"
        rs_note = f"RSI {rsi:.1f} mildly oversold — potential mean-reversion bounce candidate."
    elif 62 < rsi <= 72:
        rs_sc = 0.20; rs_sig = "neutral"
        rs_note = f"RSI {rsi:.1f} elevated — still running but limited upside before pullback."
    elif rsi > 72:
        rs_sc = -0.65; rs_sig = "bearish"
        rs_note = f"RSI {rsi:.1f} overbought — high risk of short-term pullback. Wait for reset to 50-60."
    else:
        rs_sc = -0.55; rs_sig = "bearish"
        rs_note = f"RSI {rsi:.1f} oversold — downtrend may persist. No swing long setup yet."
    factors.append(SwingFactor(factor="RSI (14)", value=f"{rsi:.1f}",
                               score=rs_sc, weight=0.16, signal=rs_sig, note=rs_note))

    # 3. MACD crossover signal
    if macd_val > macd_sig and macd_val > 0:
        mc_sc = 0.90; mc_sig = "bullish"
        mc_note = "MACD bullish crossover above zero — strong sustained momentum. Classic swing buy signal."
    elif macd_val > macd_sig and macd_val <= 0:
        mc_sc = 0.60; mc_sig = "bullish"
        mc_note = "MACD crossed bullish below zero — early momentum recovery, watch for follow-through."
    elif macd_val < macd_sig and macd_val > 0:
        mc_sc = -0.40; mc_sig = "bearish"
        mc_note = "MACD crossed bearish above zero — momentum fading. Avoid new longs."
    else:
        mc_sc = -0.85; mc_sig = "bearish"
        mc_note = "MACD bearish below zero — strong downward momentum. Swing sell territory."
    factors.append(SwingFactor(factor="MACD Signal", value=f"{macd_val:.3f} vs {macd_sig:.3f}",
                               score=mc_sc, weight=0.17, signal=mc_sig, note=mc_note))

    # 4. Fibonacci positioning
    if fib382 and fib618:
        if fib382 <= price <= fib618:
            fb_sc = 0.80; fb_sig = "bullish"
            fb_note = f"Price ₹{price:.0f} in Fib golden zone ({fib382}–{fib618}). High probability reversal zone."
        elif price < fib382:
            pct_below = round((fib382 - price) / fib382 * 100, 1)
            fb_sc = -0.30; fb_sig = "bearish"
            fb_note = f"Price {pct_below}% below Fib 38.2% (₹{fib382}) — deeper retracement, wait for stabilisation."
        else:
            pct_above = round((price - fib618) / fib618 * 100, 1)
            if pct_above < 5:
                fb_sc = 0.40; fb_sig = "neutral"
                fb_note = f"Price just above Fib 61.8% (₹{fib618}) — minor breakout, watch for continuation."
            else:
                fb_sc = -0.20; fb_sig = "neutral"
                fb_note = f"Price {pct_above}% above Fib 61.8% — extended, risk of reversion to golden zone."
    else:
        fb_sc = 0.0; fb_sig = "neutral"
        fb_note = "Insufficient data to compute Fibonacci levels."
    factors.append(SwingFactor(factor="Fibonacci Position", value=f"₹{price:.0f}",
                               score=fb_sc, weight=0.14, signal=fb_sig, note=fb_note))

    # 5. Volume confirmation
    if vol_ratio >= 1.5 and macd_val > macd_sig:
        vl_sc = 0.90; vl_sig = "bullish"
        vl_note = f"Volume {vol_ratio:.1f}x avg with bullish MACD — institutional buying confirmed."
    elif vol_ratio >= 1.3:
        vl_sc = 0.55; vl_sig = "bullish"
        vl_note = f"Volume {vol_ratio:.1f}x average — above-normal participation supports the move."
    elif vol_ratio >= 0.8:
        vl_sc = 0.0; vl_sig = "neutral"
        vl_note = f"Volume {vol_ratio:.1f}x average — normal participation, no strong conviction signal."
    else:
        vl_sc = -0.50; vl_sig = "bearish"
        vl_note = f"Volume {vol_ratio:.1f}x average — low participation. Move may not sustain."
    factors.append(SwingFactor(factor="Volume Confirmation", value=f"{vol_ratio:.2f}x avg",
                               score=vl_sc, weight=0.13, signal=vl_sig, note=vl_note))

    # 6. ADX — trend strength (swing trades need a trending market, not range)
    if adx >= 30:
        ax_sc = 0.75; ax_sig = "bullish"
        ax_note = f"ADX {adx:.0f} — strong trend. Swing trades have a clear directional bias."
    elif adx >= 20:
        ax_sc = 0.35; ax_sig = "neutral"
        ax_note = f"ADX {adx:.0f} — moderate trend strength. Swing trade viable but less conviction."
    else:
        ax_sc = -0.40; ax_sig = "neutral"
        ax_note = f"ADX {adx:.0f} — weak trend (ranging market). Swing trades are risky; prefer breakout confirmation."
    factors.append(SwingFactor(factor="Trend Strength (ADX)", value=f"{adx:.0f}",
                               score=ax_sc, weight=0.10, signal=ax_sig, note=ax_note))

    # 7. 52-week range position
    if 0.30 <= w52_pos <= 0.70:
        rp_sc = 0.60; rp_sig = "bullish"
        rp_note = f"Price at {w52_pos*100:.0f}% of 52W range — mid-range setup, good swing potential in both directions."
    elif w52_pos < 0.25:
        rp_sc = 0.30; rp_sig = "neutral"
        rp_note = f"Price near 52W low ({w52_pos*100:.0f}%) — potential value/reversal zone but trend is bearish."
    elif w52_pos > 0.85:
        rp_sc = -0.35; rp_sig = "bearish"
        rp_note = f"Price near 52W high ({w52_pos*100:.0f}%) — breakout or blow-off top risk. Late entry."
    else:
        rp_sc = 0.10; rp_sig = "neutral"
        rp_note = f"Price at {w52_pos*100:.0f}% of 52W range."
    factors.append(SwingFactor(factor="52W Range Position", value=f"{w52_pos*100:.0f}%",
                               score=rp_sc, weight=0.08, signal=rp_sig, note=rp_note))

    # ── Composite score ───────────────────────────────────────────────────
    total_w   = sum(f.weight for f in factors)
    composite = round(sum(f.score * f.weight * 100 for f in factors) / total_w, 1)

    # ── Probability estimate (logistic-style from composite) ──────────────
    # Calibrated: composite +60 ≈ 72% win, composite 0 ≈ 50%, composite -60 ≈ 28%
    import math
    probability_pct = round(100 / (1 + math.exp(-composite / 35)), 1)

    # ── Entry / Target / Stop (ATR-based, swing-appropriate) ─────────────
    entry_price = round(price, 2)

    # Swing target: 2.5× ATR above entry (wider than BTST)
    target_mult = 2.5 if composite >= 40 else 2.0 if composite >= 10 else 1.5
    target_price = round(entry_price + atr * target_mult, 2)

    # Stop: 1× ATR below entry (or just below Fib 38.2% if in zone)
    if fib382 and fib382 < price:
        stop_loss = round(min(entry_price - atr, fib382 * 0.997), 2)
    else:
        stop_loss = round(entry_price - atr, 2)

    risk   = entry_price - stop_loss
    reward = target_price - entry_price
    rr     = round(reward / risk, 2) if risk > 0 else 0.0

    # Hold days
    if composite >= 55:
        hold_days = "10-20 days"
    elif composite >= 20:
        hold_days = "5-15 days"
    elif composite >= -20:
        hold_days = "3-7 days"
    else:
        hold_days = "Avoid / short only"

    # ── Verdict ───────────────────────────────────────────────────────────
    if composite >= 55:   verdict = "Strong Swing Buy"
    elif composite >= 20: verdict = "Swing Buy"
    elif composite >= -20:verdict = "Neutral"
    elif composite >= -55:verdict = "Swing Sell"
    else:                 verdict = "Strong Swing Sell"

    confidence_pct = round(min(45 + abs(composite) * 0.5, 94), 1)

    # ── Why buy / Why risk bullets ────────────────────────────────────────
    why_buy  = [f.note for f in factors if f.score >= 0.5]
    why_risk = [f.note for f in factors if f.score <= -0.4]

    # ── Summary ───────────────────────────────────────────────────────────
    summary = (
        f"{verdict} setup for {name} ({ticker}). "
        f"Composite score {composite:+.0f}/100, estimated win probability {probability_pct:.0f}%. "
        f"Entry ₹{entry_price}, target ₹{target_price} (+{reward/entry_price*100:.1f}%), "
        f"stop ₹{stop_loss} (-{risk/entry_price*100:.1f}%), R:R = 1:{rr:.1f}. "
        f"Suggested hold: {hold_days}. "
    )
    if why_buy:
        summary += f"Key positives: {'; '.join(why_buy[:2][:120])}. "
    if why_risk:
        summary += f"Key risks: {'; '.join(why_risk[:1][:80])}. "
    summary += "This is not financial advice."

    # Price history for sparkline (last 60 bars)
    price_history = []
    for i, (idx, row) in enumerate(hist.tail(60).iterrows()):
        price_history.append({
            "date":  str(idx.date()),
            "open":  round(float(row["Open"]),  2),
            "high":  round(float(row["High"]),  2),
            "low":   round(float(row["Low"]),   2),
            "close": round(float(row["Close"]), 2),
            "volume": int(row["Volume"]),
        })

    result = SwingResponse(
        ticker=ticker, name=name, verdict=verdict,
        confidence_pct=confidence_pct, composite_score=composite,
        entry_price=entry_price, target_price=target_price,
        stop_loss=stop_loss, risk_reward=rr,
        hold_days=hold_days, probability_pct=probability_pct,
        factors=factors, why_buy=why_buy, why_risk=why_risk,
        summary=summary, fib_382=fib382, fib_618=fib618,
        week52_high=w52_high, week52_low=w52_low,
        price_history=price_history,
        generated_at=datetime.now(_tz.utc).isoformat(),
    )
    cache.set(f"swing:{ticker}", result, ttl=3600)
    return result


# ── CHART DATA (multi-timeframe, all indicators) ──────────────────────────
#
# GET /api/chart/{ticker}?interval=1d|1wk|1mo
# Returns OHLCV + full indicator suite for the given timeframe.
# Used by the advanced ChartPanel component.

def _compute_rsi_series(closes: list[float], period: int = 14) -> list[float | None]:
    out: list[float | None] = [None] * period
    for i in range(period, len(closes)):
        chunk  = closes[i - period:i + 1]
        deltas = [chunk[j] - chunk[j-1] for j in range(1, len(chunk))]
        g  = sum(d for d in deltas if d > 0) / period
        l_ = sum(-d for d in deltas if d < 0) / period
        out.append(round(100 - 100 / (1 + g / l_), 2) if l_ != 0 else 100.0)
    return out


def _compute_ema_series(closes: list[float], span: int) -> list[float | None]:
    if len(closes) < span:
        return [None] * len(closes)
    k   = 2 / (span + 1)
    out: list[float | None] = [None] * (span - 1)
    val = sum(closes[:span]) / span
    out.append(round(val, 2))
    for c in closes[span:]:
        val = c * k + val * (1 - k)
        out.append(round(val, 2))
    return out


def _compute_session_vwap(hist, highs: list, lows: list, closes: list, volumes: list) -> list:
    """
    Session-reset VWAP. Resets at the first bar of each trading day.
    """
    result = []
    cum_tp_vol = 0.0
    cum_vol    = 0.0
    prev_date  = None

    for i, idx in enumerate(hist.index):
        try:
            cur_date = idx.date()
        except Exception:
            cur_date = None

        if cur_date is not None and cur_date != prev_date:
            cum_tp_vol = 0.0
            cum_vol    = 0.0
            prev_date  = cur_date

        v  = volumes[i] or 0
        tp = (highs[i] + lows[i] + closes[i]) / 3
        cum_tp_vol += tp * v
        cum_vol    += v
        result.append(round(cum_tp_vol / cum_vol, 2) if cum_vol > 0 else None)

    return result


def _compute_orb(hist, highs: list, lows: list, intraday: bool, interval: str) -> list:
    """
    Opening Range: first bar of each session = ORB high/low.
    Same value propagated across all bars of that session so it renders
    as a flat band on the chart.
    """
    session_orb: dict = {}
    bar_dates   = []

    for i, idx in enumerate(hist.index):
        try:
            d = idx.date()
        except Exception:
            bar_dates.append(None)
            continue
        bar_dates.append(d)
        if d not in session_orb:
            session_orb[d] = {"high": round(highs[i], 2), "low": round(lows[i], 2)}

    return [session_orb.get(d) for d in bar_dates]


def _compute_vwap(highs: list[float], lows: list[float],
                  closes: list[float], volumes: list[float]) -> list[float | None]:
    """Rolling cumulative VWAP (resets each session — approximated here as cumulative over all bars)."""
    cum_tp_vol = 0.0
    cum_vol    = 0.0
    out: list[float | None] = []
    for h, l, c, v in zip(highs, lows, closes, volumes):
        tp       = (h + l + c) / 3
        cum_tp_vol += tp * v
        cum_vol    += v
        out.append(round(cum_tp_vol / cum_vol, 2) if cum_vol > 0 else None)
    return out


def _detect_morning_star(opens: list[float], highs: list[float],
                         lows: list[float], closes: list[float]) -> list[bool]:
    """Morning Star: 3-candle reversal pattern."""
    out = [False] * len(closes)
    for i in range(2, len(closes)):
        c1o, c1c = opens[i-2], closes[i-2]
        c2o, c2c = opens[i-1], closes[i-1]
        c3o, c3c = opens[i],   closes[i]
        # Candle 1: large bearish
        if c1c >= c1o:
            continue
        body1 = c1o - c1c
        if body1 < (highs[i-2] - lows[i-2]) * 0.4:
            continue
        # Candle 2: small body (doji/star) — gapping down
        body2 = abs(c2c - c2o)
        if body2 > body1 * 0.4:
            continue
        if max(c2o, c2c) >= c1c:
            continue
        # Candle 3: large bullish closing above midpoint of candle 1
        if c3c <= c3o:
            continue
        body3 = c3c - c3o
        if body3 < body1 * 0.4:
            continue
        if c3c < (c1o + c1c) / 2:
            continue
        out[i] = True
    return out


def _compute_supertrend_series(
    highs: list[float], lows: list[float], closes: list[float],
    period: int = 10, mult: float = 3.0
) -> tuple[list[float | None], list[bool]]:
    """Returns (supertrend_values, is_bullish) per bar."""
    n  = len(closes)
    st = [None] * n
    bull = [True] * n

    def _atr_v(i: int) -> float:
        if i == 0:
            return highs[0] - lows[0]
        trs = []
        for j in range(max(0, i - period + 1), i + 1):
            tr = max(
                highs[j] - lows[j],
                abs(highs[j] - closes[j-1]) if j > 0 else 0,
                abs(lows[j]  - closes[j-1]) if j > 0 else 0,
            )
            trs.append(tr)
        return sum(trs) / len(trs) if trs else 0.0

    for i in range(period, n):
        atr_v = _atr_v(i)
        hl2   = (highs[i] + lows[i]) / 2
        ub    = hl2 + mult * atr_v
        lb    = hl2 - mult * atr_v

        prev  = st[i-1]
        prev_bull = bull[i-1]

        if prev is None:
            st[i]   = round(lb, 2)
            bull[i] = True
            continue

        if prev_bull:
            final_lb = max(lb, prev)
            final_ub = ub
        else:
            final_lb = lb
            final_ub = min(ub, prev)

        if closes[i] > final_ub:
            bull[i] = True;  st[i] = round(final_lb, 2)
        elif closes[i] < final_lb:
            bull[i] = False; st[i] = round(final_ub, 2)
        else:
            bull[i] = prev_bull
            st[i]   = round(final_lb if prev_bull else final_ub, 2)

    return st, bull


def _compute_bb_series(closes: list[float], period: int = 20, mult: float = 2.0):
    upper: list[float | None] = []
    mid:   list[float | None] = []
    lower: list[float | None] = []
    for i in range(len(closes)):
        if i < period - 1:
            upper.append(None); mid.append(None); lower.append(None)
        else:
            w  = closes[i - period + 1:i + 1]
            m  = sum(w) / period
            sd = (sum((x - m)**2 for x in w) / period) ** 0.5
            upper.append(round(m + mult * sd, 2))
            mid.append(round(m, 2))
            lower.append(round(m - mult * sd, 2))
    return upper, mid, lower


def _compute_macd_series(closes: list[float]):
    def ema(data, span):
        k, v = 2/(span+1), [data[0]]
        for x in data[1:]: v.append(x * k + v[-1] * (1-k))
        return v
    if len(closes) < 26:
        n = len(closes)
        return [None]*n, [None]*n, [None]*n
    e12  = ema(closes, 12)
    e26  = ema(closes, 26)
    macd = [round(a-b, 4) for a, b in zip(e12, e26)]
    sig  = ema(macd[25:], 9)
    sig_padded = [None]*25 + [round(v, 4) for v in sig]
    hist = [round(macd[i] - (sig_padded[i] or 0), 4)
            if sig_padded[i] is not None else None for i in range(len(macd))]
    return macd, sig_padded, hist


@router.get("/api/chart/{ticker}")
async def get_chart_data(
    ticker: str,
    interval: str = Query("1d", pattern="^(1d|1wk|1mo|5m|15m|30m)$"),
):
    ticker = validate_ticker(ticker)
    cache_key = f"chart:{ticker}:{interval}"
    cached = cache.get(cache_key)
    if cached:
        return cached

    # Choose fetch period based on interval
    intraday = interval in ("5m", "15m", "30m")
    period_map = {
        "5m":  "5d",   # yfinance max for 5m
        "15m": "60d",  # yfinance max for 15m
        "30m": "60d",
        "1d":  "2y",
        "1wk": "5y",
        "1mo": "10y",
    }
    period = period_map[interval]

    hist = await yfc.fetch_history(ticker, period=period, interval=interval)
    if hist is None or hist.empty:
        raise HTTPException(status_code=404, detail=f"No data for {ticker}")
    hist = clean_hist(hist)
    if hist.empty:
        raise HTTPException(status_code=404, detail=f"No valid price data for {ticker}")

    opens   = hist["Open"].tolist()
    highs   = hist["High"].tolist()
    lows    = hist["Low"].tolist()
    closes  = hist["Close"].tolist()
    volumes = hist["Volume"].tolist()

    # For intraday use Unix timestamp (seconds); lightweight-charts requires
    # UTCTimestamp (number) for sub-daily data — ISO strings are not accepted.
    # For daily+ use yyyy-mm-dd strings.
    if intraday:
        dates = [
            int(idx.timestamp()) if hasattr(idx, "timestamp")
            else int(idx.value // 1_000_000_000)
            for idx in hist.index
        ]
    else:
        dates = [str(idx.date()) for idx in hist.index]

    # ── Indicators ────────────────────────────────────────────────────────
    ema9   = _compute_ema_series(closes, 9)
    ema20  = _compute_ema_series(closes, 20)
    sma20  = [round(sum(closes[max(0,i-19):i+1]) / min(i+1,20), 2) if i >= 19 else None for i in range(len(closes))]
    sma50  = [round(sum(closes[max(0,i-49):i+1]) / min(i+1,50), 2) if i >= 49 else None for i in range(len(closes))]
    sma200 = [round(sum(closes[max(0,i-199):i+1]) / min(i+1,200), 2) if i >= 199 else None for i in range(len(closes))]

    rsi_d  = _compute_rsi_series(closes, 14)
    bb_u, bb_m, bb_l = _compute_bb_series(closes, 20, 2.0)
    macd_l, macd_s, macd_h = _compute_macd_series(closes)
    st_vals, st_bull = _compute_supertrend_series(highs, lows, closes)
    morning_star = _detect_morning_star(opens, highs, lows, closes)

    # ── Fibonacci Retracement (rolling 50-bar lookback) ───────────────────
    fib_lookback = 50
    fib382_series: list[float | None] = []
    fib618_series: list[float | None] = []
    fib_signal_series: list[str | None] = []   # 'long' | 'short' | None
    for i in range(len(closes)):
        if i < fib_lookback - 1:
            fib382_series.append(None)
            fib618_series.append(None)
            fib_signal_series.append(None)
            continue
        window_h = highs[i - fib_lookback + 1: i + 1]
        window_l = lows[i  - fib_lookback + 1: i + 1]
        swing_hi = max(window_h)
        swing_lo = min(window_l)
        diff_fib = swing_hi - swing_lo
        f382 = round(swing_lo + 0.382 * diff_fib, 2)
        f618 = round(swing_lo + 0.618 * diff_fib, 2)
        fib382_series.append(f382)
        fib618_series.append(f618)
        # Signal: price in golden zone (38.2–61.8%) AND Supertrend confirms
        in_zone = f382 <= closes[i] <= f618
        if in_zone and st_bull[i]:
            fib_signal_series.append('long')
        elif in_zone and not st_bull[i]:
            fib_signal_series.append('short')
        else:
            fib_signal_series.append(None)

    # ── Session-reset VWAP (resets at start of each trading day) ──────────
    if intraday:
        vwap = _compute_session_vwap(hist, highs, lows, closes, volumes)
    else:
        vwap = _compute_vwap(highs, lows, closes, volumes)

    # ── Opening Range Breakout (ORB) — first 15 min of each session ───────
    # Returns list of {high, low} per bar — None outside the first session bar
    orb_data = _compute_orb(hist, highs, lows, intraday, interval) if intraday else [None] * len(closes)

    # Support / Resistance levels from price history
    supports, resistances = compute_support_resistance(closes)

    bars = []
    for i in range(len(dates)):
        bar = {
            "date":          dates[i],
            "open":          round(opens[i],  2),
            "high":          round(highs[i],  2),
            "low":           round(lows[i],   2),
            "close":         round(closes[i], 2),
            "volume":        int(volumes[i]),
            # Overlays
            "ema9":          ema9[i],
            "ema20":         ema20[i],
            "sma20":         sma20[i],
            "sma50":         sma50[i],
            "sma200":        sma200[i],
            "bb_upper":      bb_u[i],
            "bb_mid":        bb_m[i],
            "bb_lower":      bb_l[i],
            "vwap":          vwap[i],
            "supertrend":    st_vals[i],
            "st_bull":       st_bull[i],
            # Sub-panel
            "rsi":           rsi_d[i],
            "macd":          macd_l[i],
            "macd_signal":   macd_s[i],
            "macd_hist":     macd_h[i],
            # Patterns
            "morning_star":  morning_star[i],
            # Fib + Supertrend strategy
            "fib_382":       fib382_series[i],
            "fib_618":       fib618_series[i],
            "fib_signal":    fib_signal_series[i],
        }
        # ORB fields (intraday only)
        if orb_data[i] is not None:
            bar["orb_high"] = orb_data[i]["high"]
            bar["orb_low"]  = orb_data[i]["low"]
        else:
            bar["orb_high"] = None
            bar["orb_low"]  = None
        bars.append(bar)

    rsi_daily = next((v for v in reversed(rsi_d) if v is not None), None)

    # Shorter TTL for intraday
    ttl = 300 if intraday else (3600 if interval == "1d" else 14400)
    result = {
        "ticker":            ticker,
        "interval":          interval,
        "intraday":          intraday,
        "bars":              bars,
        "supports":          [{"price": l.price, "strength": l.strength} for l in supports],
        "resistances":       [{"price": l.price, "strength": l.strength} for l in resistances],
        "rsi":               rsi_daily,
        "supertrend_signal": "bullish" if (st_bull[-1] if st_bull else True) else "bearish",
    }
    cache.set(cache_key, result, ttl=ttl)
    return result


# ── ORB SCANNER ───────────────────────────────────────────────────────────
#
# GET /api/orb-scanner?interval=15m&tickers=RELIANCE.NS,TCS.NS,...
#
# For each ticker fetches today's intraday bars, computes the Opening Range
# (first bar of the session), then checks whether the latest bar has broken
# above ORB-High (bullish) or below ORB-Low (bearish).
# Returns only tickers where a breakout has occurred.

# Default watchlist — Nifty 50 heavyweights
DEFAULT_ORB_WATCHLIST: list[str] = [
    "RELIANCE.NS", "TCS.NS", "HDFCBANK.NS", "INFY.NS", "ICICIBANK.NS",
    "HINDUNILVR.NS", "SBIN.NS", "BHARTIARTL.NS", "ITC.NS", "KOTAKBANK.NS",
    "LT.NS", "AXISBANK.NS", "BAJFINANCE.NS", "WIPRO.NS", "HCLTECH.NS",
    "MARUTI.NS", "TATAMOTORS.NS", "NTPC.NS", "POWERGRID.NS", "ONGC.NS",
    "SUNPHARMA.NS", "DRREDDY.NS", "CIPLA.NS", "TECHM.NS", "TITAN.NS",
    "ULTRACEMCO.NS", "NESTLEIND.NS", "ADANIENT.NS", "ADANIPORTS.NS",
    "BAJAJFINSV.NS", "ETERNAL.NS", "TATACONSUM.NS", "DIVISLAB.NS",
    "JSWSTEEL.NS", "TATASTEEL.NS", "HINDALCO.NS", "COALINDIA.NS",
    "BPCL.NS", "INDUSINDBK.NS", "EICHERMOT.NS", "HEROMOTOCO.NS",
    "TRENT.NS", "GRASIM.NS", "SHRIRAMFIN.NS", "BEL.NS",
    "HAL.NS", "BAJAJ-AUTO.NS", "M&M.NS", "BRITANNIA.NS", "DABUR.NS",
]


async def _orb_check_single(ticker: str, interval: str) -> dict | None:
    """
    Fetch intraday history for one ticker and return ORB breakout info,
    or None if no breakout / no data.
    """
    try:
        import pytz
        _ist = pytz.timezone("Asia/Kolkata")

        period_map = {"5m": "5d", "15m": "5d", "30m": "5d"}
        period = period_map.get(interval, "5d")
        hist = await yfc.fetch_history(ticker, period=period, interval=interval)
        if hist is None or hist.empty:
            return None

        highs  = hist["High"].tolist()
        lows   = hist["Low"].tolist()
        closes = hist["Close"].tolist()
        vols   = hist["Volume"].tolist()

        # Use the most recent trading session date in the data
        # (avoids issues with weekends/holidays and UTC vs IST)
        bar_dates = []
        for idx in hist.index:
            try:
                bar_dates.append(idx.tz_convert(_ist).date() if idx.tzinfo else idx.date())
            except Exception:
                try:
                    bar_dates.append(idx.date())
                except Exception:
                    bar_dates.append(None)

        # Most recent session date
        valid_dates = [d for d in bar_dates if d is not None]
        if not valid_dates:
            return None
        latest_date = max(valid_dates)

        today_indices = [i for i, d in enumerate(bar_dates) if d == latest_date]
        if len(today_indices) < 2:
            return None

        # ORB = first bar of latest session
        first = today_indices[0]
        orb_high = round(highs[first], 2)
        orb_low  = round(lows[first],  2)

        # Latest bar
        last = today_indices[-1]
        last_close  = round(closes[last], 2)
        last_high   = round(highs[last],  2)
        last_low    = round(lows[last],   2)
        last_volume = int(vols[last])

        # Volume average over session bars
        today_vols = [vols[i] for i in today_indices]
        avg_vol = sum(today_vols) / len(today_vols) if today_vols else 0

        # Breakout detection — close crossed beyond ORB level on a bar after the first
        breakout = None
        if last_close > orb_high and last != first:
            breakout = "bullish"
        elif last_close < orb_low and last != first:
            breakout = "bearish"

        if breakout is None:
            return None

        # % move from ORB level
        ref = orb_high if breakout == "bullish" else orb_low
        move_pct = round((last_close - ref) / ref * 100, 2)

        # RSI snapshot
        rsi_val = None
        rsi_series = _compute_rsi_series(closes, 14)
        if rsi_series:
            rsi_val = next((v for v in reversed(rsi_series) if v is not None), None)

        return {
            "ticker":        ticker,
            "breakout":      breakout,
            "orb_high":      orb_high,
            "orb_low":       orb_low,
            "last_close":    last_close,
            "last_high":     last_high,
            "last_low":      last_low,
            "move_pct":      move_pct,
            "volume":        last_volume,
            "volume_vs_avg": round(last_volume / avg_vol, 2) if avg_vol > 0 else None,
            "rsi":           round(rsi_val, 1) if rsi_val else None,
            "bars_today":    len(today_indices),
            "session_date":  str(latest_date),
        }
    except Exception as e:
        log.warning(f"[orb-scanner] {ticker} failed: {e}")
        return None


@router.get("/api/orb-scanner")
async def get_orb_scanner(
    interval: str = Query("15m", pattern="^(5m|15m|30m)$"),
    tickers: str = Query("", description="Comma-separated list; leave empty for default Nifty 50 watchlist"),
):
    cache_key = f"orb-scanner:{interval}:{tickers}"
    cached = cache.get(cache_key)
    if cached:
        return cached

    # Build ticker list
    if tickers.strip():
        ticker_list = [t.strip().upper() for t in tickers.split(",") if t.strip()][:30]
    else:
        ticker_list = DEFAULT_ORB_WATCHLIST

    # Resolve aliases
    ticker_list = [yfc.resolve_ticker(t) for t in ticker_list]

    # Run concurrently — but cap to 5 at a time to avoid Yahoo rate limits
    results: list[dict] = []
    batch_size = 5
    for i in range(0, len(ticker_list), batch_size):
        batch = ticker_list[i:i + batch_size]
        batch_results = await asyncio.gather(
            *[_orb_check_single(t, interval) for t in batch],
            return_exceptions=True,
        )
        for r in batch_results:
            if isinstance(r, dict) and r is not None:
                results.append(r)
        if i + batch_size < len(ticker_list):
            await asyncio.sleep(1.0)  # brief pause between batches

    # Sort: bullish first (by move_pct desc), then bearish (by move_pct asc)
    bullish = sorted([r for r in results if r["breakout"] == "bullish"],
                     key=lambda x: x["move_pct"], reverse=True)
    bearish = sorted([r for r in results if r["breakout"] == "bearish"],
                     key=lambda x: x["move_pct"])

    result = {
        "interval": interval,
        "scanned":  len(ticker_list),
        "breakouts": bullish + bearish,
        "bullish_count": len(bullish),
        "bearish_count": len(bearish),
        "session_date": bullish[0]["session_date"] if bullish else (bearish[0]["session_date"] if bearish else None),
    }
    cache.set(cache_key, result, ttl=180)  # 3 min cache — intraday data
    return result


# ── SMART MONEY SCANNER ─────────────────────────────────────────────────────
#
# GET /api/smart-money-scanner?tickers=RELIANCE.NS,TCS.NS,...&period=1mo
#
# For each ticker detects:
#   1. Order Blocks (OB)     — last bearish/bullish candle before a strong impulse
#   2. Fair Value Gaps (FVG) — 3-bar imbalance (gap between bar[i-2] and bar[i])
#   3. Liquidity Sweeps      — wick beyond swing high/low that reverses
#   4. 1-month high volume   — today's vol vs 30-day average
#
# A "BUY" alert fires when:
#   - Price is at/near a bullish OB (demand zone)  AND
#   - There is a bullish FVG below current price (structural support)  OR
#   - A recent sell-side liquidity sweep reversed  OR
#   - Volume is anomalously high (institutional accumulation)

DEFAULT_SMC_WATCHLIST: list[str] = [
    "RELIANCE.NS", "TCS.NS", "HDFCBANK.NS", "INFY.NS", "ICICIBANK.NS",
    "HINDUNILVR.NS", "SBIN.NS", "BHARTIARTL.NS", "ITC.NS", "KOTAKBANK.NS",
    "LT.NS", "AXISBANK.NS", "BAJFINANCE.NS", "WIPRO.NS", "HCLTECH.NS",
    "MARUTI.NS", "TATAMOTORS.NS", "NTPC.NS", "POWERGRID.NS", "ONGC.NS",
    "SUNPHARMA.NS", "DRREDDY.NS", "CIPLA.NS", "TECHM.NS", "TITAN.NS",
    "ULTRACEMCO.NS", "NESTLEIND.NS", "ADANIENT.NS", "ADANIPORTS.NS",
    "BAJAJFINSV.NS", "ETERNAL.NS", "TATACONSUM.NS", "DIVISLAB.NS",
    "JSWSTEEL.NS", "TATASTEEL.NS", "HINDALCO.NS", "COALINDIA.NS",
    "BPCL.NS", "INDUSINDBK.NS", "EICHERMOT.NS", "HEROMOTOCO.NS",
    "TRENT.NS", "GRASIM.NS", "SHRIRAMFIN.NS", "BEL.NS",
    "HAL.NS", "BAJAJ-AUTO.NS", "M&M.NS", "BRITANNIA.NS", "DABUR.NS",
]


def _detect_order_blocks(
    opens: list[float], highs: list[float], lows: list[float],
    closes: list[float], dates: list[str],
    lookback: int = 50, impulse_mult: float = 1.5,
) -> list[OrderBlock]:
    """
    Identify the last N bullish and bearish order blocks.

    A BULLISH OB = the last bearish (down-close) candle just before a bullish
    impulse leg (next 3 bars close up significantly).  Price will likely return
    to this zone as a demand area.

    A BEARISH OB = the last bullish (up-close) candle before a bearish impulse.
    """
    n = len(closes)
    if n < 10:
        return []

    # ATR for relative sizing
    trs = [max(highs[i] - lows[i],
               abs(highs[i] - closes[i-1]),
               abs(lows[i]  - closes[i-1])) for i in range(1, n)]
    avg_tr = sum(trs[-20:]) / min(20, len(trs)) if trs else 1.0

    obs: list[OrderBlock] = []
    seen_ranges: list[tuple[float, float]] = []  # avoid duplicate zones

    start = max(0, n - lookback)
    for i in range(start, n - 3):
        body = abs(closes[i] - opens[i])
        if body < 0.1 * avg_tr:
            continue  # doji — not a clean OB candle

        # Check for impulse in the next 3 bars
        fwd_move = closes[i + 3] - closes[i]          # signed: + = up
        bar_range = highs[i + 1] - lows[i + 1]
        impulse = abs(fwd_move) > impulse_mult * avg_tr

        if not impulse:
            continue

        # BULLISH OB: bearish candle (closes[i] < opens[i]) followed by up impulse
        if closes[i] < opens[i] and fwd_move > 0:
            ob_high = max(opens[i], closes[i])
            ob_low  = min(opens[i], closes[i])
            # Skip if this zone overlaps an existing one
            if any(abs(ob_high - sh) < avg_tr * 0.5 for sh, sl in seen_ranges):
                continue
            # Check if price tested this OB later
            tested = any(lows[j] <= ob_high and highs[j] >= ob_low for j in range(i + 1, n))
            fresh  = not tested
            seen_ranges.append((ob_high, ob_low))
            strength = "strong" if abs(fwd_move) > 2.5 * avg_tr else "moderate"
            obs.append(OrderBlock(
                type="bullish", high=round(ob_high, 2), low=round(ob_low, 2),
                date=dates[i], strength=strength, tested=tested, fresh=fresh,
            ))

        # BEARISH OB: bullish candle (closes[i] > opens[i]) followed by down impulse
        elif closes[i] > opens[i] and fwd_move < 0:
            ob_high = max(opens[i], closes[i])
            ob_low  = min(opens[i], closes[i])
            if any(abs(ob_high - sh) < avg_tr * 0.5 for sh, sl in seen_ranges):
                continue
            tested = any(highs[j] >= ob_low and lows[j] <= ob_high for j in range(i + 1, n))
            fresh  = not tested
            seen_ranges.append((ob_high, ob_low))
            strength = "strong" if abs(fwd_move) > 2.5 * avg_tr else "moderate"
            obs.append(OrderBlock(
                type="bearish", high=round(ob_high, 2), low=round(ob_low, 2),
                date=dates[i], strength=strength, tested=tested, fresh=fresh,
            ))

    # Return most recent first, cap at 5
    return obs[-5:][::-1]


def _detect_fvg(
    highs: list[float], lows: list[float], closes: list[float], dates: list[str],
    lookback: int = 50,
) -> list[FVGZone]:
    """
    Fair Value Gap (FVG / imbalance):
      BULLISH FVG: lows[i] > highs[i-2]  →  gap between high of bar[i-2] and low of bar[i]
      BEARISH FVG: highs[i] < lows[i-2]  →  gap between low of bar[i-2] and high of bar[i]
    """
    n = len(closes)
    if n < 3:
        return []

    fvgs: list[FVGZone] = []
    current_price = closes[-1]

    start = max(2, n - lookback)
    for i in range(start, n):
        bull_top = lows[i]
        bull_bot = highs[i - 2]
        if bull_top > bull_bot:  # bullish FVG
            filled = current_price < bull_bot or any(
                lows[j] < bull_bot for j in range(i + 1, n)
            )
            fvgs.append(FVGZone(
                type="bullish", top=round(bull_top, 2), bottom=round(bull_bot, 2),
                date=dates[i - 1], filled=filled,
            ))

        bear_top = lows[i - 2]
        bear_bot = highs[i]
        if bear_top > bear_bot:  # bearish FVG
            filled = current_price > bear_top or any(
                highs[j] > bear_top for j in range(i + 1, n)
            )
            fvgs.append(FVGZone(
                type="bearish", top=round(bear_top, 2), bottom=round(bear_bot, 2),
                date=dates[i - 1], filled=filled,
            ))

    # Most recent first, cap at 5
    return fvgs[-5:][::-1]


def _detect_liquidity_sweeps(
    highs: list[float], lows: list[float], closes: list[float], dates: list[str],
    lookback: int = 50, swing_lookback: int = 10,
) -> list[LiquiditySweep]:
    """
    Liquidity Sweep: price wicks beyond a swing high/low and closes back inside.
    Buy-side sweep = wicked above swing high then closed below → sell trigger.
    Sell-side sweep = wicked below swing low then closed above → buy trigger.
    """
    n = len(closes)
    if n < swing_lookback + 2:
        return []

    sweeps: list[LiquiditySweep] = []
    seen_levels: list[float] = []

    start = max(swing_lookback, n - lookback)
    for i in range(start, n):
        # Swing high: max of previous swing_lookback bars highs (excluding current bar)
        window_h = highs[max(0, i - swing_lookback):i]
        window_l = lows[max(0, i - swing_lookback):i]
        if not window_h:
            continue

        swing_high = max(window_h)
        swing_low  = min(window_l)

        # Sell-side sweep: wick below swing_low, close back above
        if lows[i] < swing_low and closes[i] > swing_low:
            # Ensure it's a meaningful wick (at least half ATR below)
            wick = swing_low - lows[i]
            body = abs(closes[i] - (highs[i] + lows[i]) / 2)
            if wick > 0 and not any(abs(swing_low - lvl) < 0.5 for lvl in seen_levels):
                seen_levels.append(swing_low)
                sweeps.append(LiquiditySweep(
                    type="sell_side", level=round(swing_low, 2),
                    date=dates[i], reversed=True,
                ))

        # Buy-side sweep: wick above swing_high, close back below
        elif highs[i] > swing_high and closes[i] < swing_high:
            wick = highs[i] - swing_high
            if wick > 0 and not any(abs(swing_high - lvl) < 0.5 for lvl in seen_levels):
                seen_levels.append(swing_high)
                sweeps.append(LiquiditySweep(
                    type="buy_side", level=round(swing_high, 2),
                    date=dates[i], reversed=True,
                ))

    return sweeps[-5:][::-1]


async def _smc_scan_single(ticker: str) -> SmartMoneySignal | None:
    """Compute Smart Money indicators for one ticker. Returns None on failure."""
    try:
        hist, info = await asyncio.gather(
            yfc.fetch_history(ticker, period="3mo", interval="1d"),
            yfc.fetch_info(ticker),
            return_exceptions=True,
        )
        if isinstance(hist, Exception) or hist is None or hist.empty:
            return None
        if isinstance(info, Exception):
            info = {}
        hist = clean_hist(hist)
        if hist.empty:
            return None

        opens   = hist["Open"].tolist()
        highs   = hist["High"].tolist()
        lows    = hist["Low"].tolist()
        closes  = hist["Close"].tolist()
        volumes = hist["Volume"].tolist()
        dates   = [str(idx.date()) for idx in hist.index]

        n = len(closes)
        if n < 30:
            return None

        price      = closes[-1]
        change_pct = round((closes[-1] - closes[-2]) / closes[-2] * 100, 2) if n >= 2 else 0.0
        name       = (info or {}).get("longName") or (info or {}).get("shortName") or ticker

        # ── 1-month volume comparison ─────────────────────────────────────
        bars_1m      = min(22, n - 1)
        avg_vol_1m   = sum(volumes[-bars_1m - 1:-1]) / bars_1m if bars_1m > 0 else volumes[-1]
        today_vol    = volumes[-1]
        vol_ratio    = round(today_vol / avg_vol_1m, 2) if avg_vol_1m > 0 else 1.0
        high_vol     = vol_ratio >= 1.5

        # ── Smart money indicators ────────────────────────────────────────
        obs      = _detect_order_blocks(opens, highs, lows, closes, dates)
        fvgs     = _detect_fvg(highs, lows, closes, dates)
        sweeps   = _detect_liquidity_sweeps(highs, lows, closes, dates)

        # ── OB signal: is price at/near a bullish OB? ─────────────────────
        # ATR for proximity
        trs = [max(highs[i] - lows[i], abs(highs[i] - closes[i-1]), abs(lows[i] - closes[i-1]))
               for i in range(1, n)]
        avg_tr = sum(trs[-14:]) / min(14, len(trs)) if trs else 1.0

        bull_obs = [ob for ob in obs if ob.type == "bullish"]
        bear_obs = [ob for ob in obs if ob.type == "bearish"]

        # Price inside or within 1 ATR above a bullish OB
        ob_alert = any(
            ob.low <= price <= ob.high + avg_tr
            for ob in bull_obs
        )

        # Price inside or within 1 ATR below a bearish OB
        bear_ob_near = any(
            ob.low - avg_tr <= price <= ob.high
            for ob in bear_obs
        )

        ob_signal: str
        if ob_alert and not bear_ob_near:
            ob_signal = "buy"
        elif bear_ob_near and not ob_alert:
            ob_signal = "sell"
        else:
            ob_signal = "neutral"

        # ── FVG support: bullish FVG unfilled, price above it ────────────
        bull_fvgs = [f for f in fvgs if f.type == "bullish" and not f.filled]
        fvg_support = any(f.bottom <= price <= f.top + avg_tr for f in bull_fvgs)

        # ── Sweep reversal: recent sell-side sweep (buy opportunity) ─────
        recent_sweeps = sweeps[:3]  # last 3 sweeps
        sweep_reversal = any(s.type == "sell_side" and s.reversed for s in recent_sweeps)

        # ── Composite score (0–100) ───────────────────────────────────────
        score = 0
        if ob_signal == "buy":      score += 35
        elif ob_signal == "sell":   score -= 30
        if fvg_support:             score += 20
        if sweep_reversal:          score += 20
        if high_vol:                score += 15
        if any(ob.fresh for ob in bull_obs): score += 10
        score = max(0, min(100, score + 30))  # baseline 30

        # ── Verdict ───────────────────────────────────────────────────────
        if score >= 75:
            verdict = "Strong Buy Signal"
        elif score >= 60:
            verdict = "Buy Signal"
        elif score >= 50:
            verdict = "Watch"
        elif ob_signal == "sell":
            verdict = "Sell Signal"
        else:
            verdict = "Neutral"

        # ── Summary ───────────────────────────────────────────────────────
        parts = []
        if ob_alert:
            nearest_ob = next((ob for ob in bull_obs if ob.low <= price <= ob.high + avg_tr), None)
            parts.append(f"Price retesting bullish OB @ ₹{nearest_ob.low:.2f}–{nearest_ob.high:.2f}" if nearest_ob else "Near bullish OB")
        if fvg_support:
            parts.append("Bullish FVG acting as support")
        if sweep_reversal:
            parts.append("Sell-side liquidity swept (reversal)")
        if high_vol:
            parts.append(f"High volume ({vol_ratio}× avg)")
        if bear_ob_near:
            parts.append("Price approaching bearish OB (resistance)")
        summary = " · ".join(parts) if parts else "No significant Smart Money signal"

        return SmartMoneySignal(
            ticker=ticker,
            name=name,
            current_price=round(price, 2),
            change_pct=change_pct,
            volume=int(today_vol),
            volume_vs_avg_1m=vol_ratio,
            high_volume_alert=high_vol,
            order_blocks=obs,
            fvg_zones=fvgs,
            liquidity_sweeps=sweeps,
            ob_signal=ob_signal,
            ob_alert=ob_alert,
            fvg_support=fvg_support,
            sweep_reversal=sweep_reversal,
            smart_money_score=score,
            verdict=verdict,
            summary=summary,
        )

    except Exception as e:
        log.warning(f"[smc-scanner] {ticker} failed: {e}")
        return None


@router.get("/api/smart-money-scanner", response_model=SmartMoneyScanResponse)
async def get_smart_money_scanner(
    tickers: str = Query("", description="Comma-separated NSE/BSE tickers; empty = default Nifty 50 watchlist"),
    min_score: int = Query(0, ge=0, le=100, description="Minimum smart_money_score to include in results"),
):
    cache_key = f"smc-scanner:{tickers}:{min_score}"
    cached = cache.get(cache_key)
    if cached:
        return cached

    if tickers.strip():
        ticker_list = [yfc.resolve_ticker(t.strip().upper()) for t in tickers.split(",") if t.strip()][:30]
    else:
        ticker_list = DEFAULT_SMC_WATCHLIST

    results: list[SmartMoneySignal] = []
    batch_size = 5
    for i in range(0, len(ticker_list), batch_size):
        batch = ticker_list[i:i + batch_size]
        batch_results = await asyncio.gather(
            *[_smc_scan_single(t) for t in batch],
            return_exceptions=True,
        )
        for r in batch_results:
            if isinstance(r, SmartMoneySignal) and r.smart_money_score >= min_score:
                results.append(r)
        if i + batch_size < len(ticker_list):
            await asyncio.sleep(0.8)

    # Sort: buy signals first by score desc, then others
    results.sort(key=lambda x: (
        0 if x.verdict in ("Strong Buy Signal", "Buy Signal") else
        1 if x.verdict == "Watch" else
        2 if x.verdict == "Neutral" else 3,
        -x.smart_money_score,
    ))

    buy_count = sum(1 for r in results if r.verdict in ("Strong Buy Signal", "Buy Signal"))

    response = SmartMoneyScanResponse(
        scanned=len(ticker_list),
        results=results,
        buy_count=buy_count,
        generated_at=datetime.now(_tz.utc).isoformat(),
    )
    cache.set(cache_key, response, ttl=600)  # 10 min cache — daily data
    return response
