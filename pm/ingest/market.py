"""Turns unusual daily moves in the watchlist into topic signals."""
from __future__ import annotations

from datetime import date

from ..data import daily_moves
from ..models import Signal, short_id


def fetch_movers(cfg: dict) -> list[Signal]:
    threshold = float(cfg.get("mover_threshold_pct", 4.0))
    moves = daily_moves(cfg.get("watchlist", []))
    today = date.today().isoformat()
    out = []
    for ticker, pct in sorted(moves.items(), key=lambda kv: -abs(kv[1])):
        if abs(pct) < threshold:
            continue
        direction = "jumped" if pct > 0 else "fell"
        out.append(Signal(
            id=short_id("mover", ticker, today),
            source="market",
            origin="watchlist",
            title=f"{ticker} {direction} {pct:+.1f}% in the last session",
            summary="Unusual move vs the configured threshold. Needs a 'why' from news and filings.",
            url=f"https://finance.yahoo.com/quote/{ticker}",
            engagement={"move_pct": round(pct, 2)},
            tickers=[ticker],
        ))
    return out
