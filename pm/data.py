"""Market and macro data used for movers detection and charts.

- FRED: official CSV download endpoint, free, no key.
- Prices: yfinance (unofficial Yahoo Finance access; fine for personal research,
  check Yahoo's terms before relying on it commercially, or swap in a paid provider here).
"""
from __future__ import annotations

import io
from datetime import date, timedelta
from functools import lru_cache

import httpx
import pandas as pd

FRED_CSV = "https://fred.stlouisfed.org/graph/fredgraph.csv"


@lru_cache(maxsize=64)
def fred_series(series_id: str, start: str = "") -> pd.Series:
    params = {"id": series_id}
    if start:
        params["cosd"] = start
    resp = httpx.get(FRED_CSV, params=params, timeout=30, follow_redirects=True)
    resp.raise_for_status()
    df = pd.read_csv(io.StringIO(resp.text))
    df.columns = ["date", "value"]
    df["date"] = pd.to_datetime(df["date"])
    df["value"] = pd.to_numeric(df["value"], errors="coerce")
    s = df.dropna().set_index("date")["value"]
    if start:
        s = s[s.index >= pd.Timestamp(start)]
    s.name = series_id
    return s


@lru_cache(maxsize=128)
def price_series(ticker: str, start: str = "") -> pd.Series:
    import yfinance as yf

    start = start or (date.today() - timedelta(days=365)).isoformat()
    df = yf.download(ticker, start=start, progress=False, auto_adjust=True)
    if df.empty:
        raise RuntimeError(f"no price data for {ticker}")
    close = df["Close"]
    if isinstance(close, pd.DataFrame):  # multi-index columns in recent yfinance
        close = close.iloc[:, 0]
    close.name = ticker
    return close.dropna()


def daily_moves(tickers: list[str]) -> dict[str, float]:
    """Last session % change for each ticker."""
    import yfinance as yf

    start = (date.today() - timedelta(days=10)).isoformat()
    df = yf.download(tickers, start=start, progress=False, auto_adjust=True)["Close"]
    if isinstance(df, pd.Series):
        df = df.to_frame(tickers[0])
    moves = {}
    for t in df.columns:
        s = df[t].dropna()
        if len(s) >= 2:
            moves[str(t)] = float((s.iloc[-1] / s.iloc[-2] - 1) * 100)
    return moves


def transform(s: pd.Series, how: str) -> pd.Series:
    if how == "yoy":
        # infer frequency: monthly data -> 12 periods, daily -> 252
        periods = 12 if len(s) < 400 or (s.index[1] - s.index[0]).days > 20 else 252
        return (s / s.shift(periods) - 1).dropna() * 100
    if how == "index100":
        return s / s.iloc[0] * 100
    if how == "pct_from_start":
        return (s / s.iloc[0] - 1) * 100
    return s
