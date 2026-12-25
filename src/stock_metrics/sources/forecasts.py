"""Analyst forecasts (consensus estimates and price targets) from Yahoo Finance.

These are other people's opinions, not reported figures, so they are kept apart from
the SEC facts and never feed the historical metrics. Yahoo covers the current fiscal
year ("0y") and the next one ("+1y"). Smaller companies often have none, or only some.

EPS estimates are usually *adjusted* (they leave out items such as stock compensation
and amortisation), while SEC figures are GAAP. Compare an EPS estimate only with
`year_ago_eps`, Yahoo's prior-year figure on the same basis.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pandas as pd
import yfinance as yf

from stock_metrics.sources.edgar import fiscal_year_for

PERIODS = ("0y", "+1y")


@dataclass(frozen=True)
class YearEstimate:
    period: str  # Yahoo's period: "0y" (current fiscal year) or "+1y" (next)
    fiscal_year: int | None  # labelled like the SEC data; None if Yahoo gives no year end
    revenue: float | None = None
    revenue_low: float | None = None
    revenue_high: float | None = None
    revenue_year_ago: float | None = None
    revenue_analysts: int | None = None
    eps: float | None = None
    eps_low: float | None = None
    eps_high: float | None = None
    eps_year_ago: float | None = None
    eps_analysts: int | None = None


@dataclass(frozen=True)
class Forecasts:
    years: tuple[YearEstimate, ...] = ()
    price: float | None = None  # share price when the forecasts were fetched
    price_currency: str | None = None
    revenue_currency: str | None = None
    eps_currency: str | None = None
    target_mean: float | None = None
    target_median: float | None = None
    target_low: float | None = None
    target_high: float | None = None
    target_analysts: int | None = None

    @property
    def has_estimates(self) -> bool:
        return any(y.revenue is not None or y.eps is not None for y in self.years)

    @property
    def is_empty(self) -> bool:
        return not self.has_estimates and self.target_mean is None

    def to_json(self) -> str:
        return json.dumps(asdict(self), allow_nan=False)

    @classmethod
    def from_json(cls, text: str) -> Forecasts:
        raw = json.loads(text)
        raw["years"] = tuple(YearEstimate(**y) for y in raw["years"])
        return cls(**raw)


def _number(value: Any) -> float | None:
    """A finite float, or None. Yahoo sends missing values as NaN, None or "Infinity"."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _positive(value: Any) -> float | None:
    number = _number(value)
    return number if number is not None and number > 0 else None


def _count(value: Any) -> int | None:
    number = _positive(value)
    return int(number) if number is not None else None


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _epoch_date(value: Any) -> date | None:
    number = _positive(value)
    return datetime.fromtimestamp(number, UTC).date() if number is not None else None


def _current_year_end(info: dict[str, Any]) -> date | None:
    """End of the fiscal year in progress: the one after the last year reported."""
    last = _epoch_date(info.get("lastFiscalYearEnd"))
    following = _epoch_date(info.get("nextFiscalYearEnd"))
    if last is None:
        return following
    if following is not None and 350 <= (following - last).days <= 380:
        return following
    return last + timedelta(days=365)


def _row(table: pd.DataFrame, period: str) -> dict[str, Any]:
    if table.empty or period not in table.index:
        return {}
    row = {str(k): v for k, v in table.loc[period].to_dict().items()}
    # Yahoo fills uncovered periods with zeros and an analyst count of 0.
    return {} if _number(row.get("numberOfAnalysts")) == 0 else row


def _currency(table: pd.DataFrame, info: dict[str, Any]) -> str | None:
    """Currency of an estimate table. Older yfinance versions leave the column out."""
    if "currency" in table.columns and not table.empty:
        found = _text(table["currency"].iloc[0])
        if found:
            return found
    return _text(info.get("financialCurrency"))


def parse_forecasts(info: dict[str, Any], eps: pd.DataFrame, revenue: pd.DataFrame) -> Forecasts:
    year_end = _current_year_end(info)
    current_fy = fiscal_year_for(year_end) if year_end else None
    years = []
    for offset, period in enumerate(PERIODS):
        r, e = _row(revenue, period), _row(eps, period)
        years.append(
            YearEstimate(
                period=period,
                fiscal_year=current_fy + offset if current_fy is not None else None,
                revenue=_number(r.get("avg")),
                revenue_low=_number(r.get("low")),
                revenue_high=_number(r.get("high")),
                revenue_year_ago=_number(r.get("yearAgoRevenue")),
                revenue_analysts=_count(r.get("numberOfAnalysts")),
                eps=_number(e.get("avg")),
                eps_low=_number(e.get("low")),
                eps_high=_number(e.get("high")),
                eps_year_ago=_number(e.get("yearAgoEps")),
                eps_analysts=_count(e.get("numberOfAnalysts")),
            )
        )
    return Forecasts(
        years=tuple(years),
        price=_positive(info.get("currentPrice")) or _positive(info.get("regularMarketPrice")),
        price_currency=_text(info.get("currency")),
        revenue_currency=_currency(revenue, info),
        eps_currency=_currency(eps, info),
        target_mean=_positive(info.get("targetMeanPrice")),
        target_median=_positive(info.get("targetMedianPrice")),
        target_low=_positive(info.get("targetLowPrice")),
        target_high=_positive(info.get("targetHighPrice")),
        target_analysts=_count(info.get("numberOfAnalystOpinions")),
    )


def _table(load: Callable[[], pd.DataFrame | None]) -> pd.DataFrame:
    """yfinance raises KeyError/TypeError when Yahoo omits a section. That's "no data"."""
    try:
        table = load()
    except (KeyError, TypeError):
        return pd.DataFrame()
    return table if table is not None else pd.DataFrame()


def fetch_forecasts(ticker: str) -> Forecasts:
    # These yfinance properties take no timeout argument; yfinance applies its own 30 s
    # default to each request. Network errors propagate so the caller can use its cache.
    t = yf.Ticker(ticker)
    return parse_forecasts(
        t.info or {},
        _table(lambda: t.earnings_estimate),
        _table(lambda: t.revenue_estimate),
    )
