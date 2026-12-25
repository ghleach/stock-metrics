"""Longer-range analyst estimates from a local Wisesheets export (optional).

The file is a CSV on the user's own machine (`WISESHEETS_ESTIMATES_CSV`), one value per
row: ticker, metric, period, value, currency, as_of. It is read, never copied into the
cache or the repo, because the data belongs to a paid subscription.

Wisesheets states neither its fiscal-year convention nor the currency. The export checks
its estimate for the last reported year against reported revenue and records the outcome
as `fiscal_year_check`: "matched" means year, currency and units agreed. Anything else
means the year could be one out, and the currency is unknown.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

import pandas as pd

from stock_metrics.sources.forecasts import Forecasts, YearEstimate, _count, _number, _text

COLUMNS = {"ticker", "metric", "period", "value", "currency", "as_of"}


@dataclass(frozen=True)
class WisesheetsEstimates:
    years: tuple[YearEstimate, ...]
    confirmed: bool  # fiscal year, currency and units agreed with reported revenue
    revenue_currency: str | None
    eps_currency: str | None  # inferred from the revenue check
    as_of: str | None

    def after(self, last_reported: int) -> WisesheetsEstimates | None:
        """Only years not reported yet: the file can be older than the latest 10-K."""
        ahead = tuple(y for y in self.years if (y.fiscal_year or 0) > last_reported)
        return replace(self, years=ahead) if ahead else None

    def merged_into(self, yahoo: Forecasts) -> Forecasts:
        """These yearly estimates, with Yahoo's share price and price targets."""
        return replace(
            yahoo,
            years=self.years,
            revenue_currency=self.revenue_currency,
            eps_currency=self.eps_currency,
        )


def read_estimates(path: Path, ticker: str) -> WisesheetsEstimates | None:
    """Estimates for one ticker, or None if the file has none for it.

    Raises OSError if the file can't be read and ValueError if it isn't in the layout above.
    """
    table = pd.read_csv(path, dtype=str, keep_default_na=False)
    missing = COLUMNS - set(table.columns)
    if missing:
        raise ValueError(f"missing column(s): {', '.join(sorted(missing))}")
    rows = table[table["ticker"].str.strip().str.upper() == ticker.upper()]
    if rows.empty:
        return None

    values = {
        (str(m), str(p)): v
        for m, p, v in zip(rows["metric"], rows["period"], rows["value"], strict=True)
    }

    def currency(metric: str) -> str | None:
        found = rows.loc[(rows["metric"] == metric) & (rows["currency"] != ""), "currency"]
        return _text(found.iloc[0]) if not found.empty else None

    labels = {p for _, p in values if p.startswith("FY") and p[2:].isdigit()}
    years: list[YearEstimate] = []
    for period in sorted(labels, key=lambda p: int(p[2:])):
        year = YearEstimate(
            period=period,
            fiscal_year=int(period[2:]),
            revenue=_number(values.get(("est_revenue_avg", period))),
            revenue_low=_number(values.get(("est_revenue_low", period))),
            revenue_high=_number(values.get(("est_revenue_high", period))),
            revenue_analysts=_count(values.get(("est_revenue_analysts", period))),
            eps=_number(values.get(("est_eps_avg", period))),
            eps_low=_number(values.get(("est_eps_low", period))),
            eps_high=_number(values.get(("est_eps_high", period))),
            eps_analysts=_count(values.get(("est_eps_analysts", period))),
        )
        if year.revenue is None and year.eps is None:
            continue
        previous = years[-1] if years else None
        if previous is not None and previous.fiscal_year == int(period[2:]) - 1:
            # Growth compares estimate with estimate. The first year has no prior figure
            # here: reported EPS may be on a different basis.
            year = replace(year, revenue_year_ago=previous.revenue, eps_year_ago=previous.eps)
        years.append(year)
    if not years:
        return None

    confirmed = values.get(("fiscal_year_check", "LY")) == "matched"
    return WisesheetsEstimates(
        years=tuple(years),
        confirmed=confirmed,
        revenue_currency=currency("est_revenue_avg") if confirmed else None,
        eps_currency=currency("est_eps_avg") if confirmed else None,
        as_of=_text(rows["as_of"].max()),
    )
