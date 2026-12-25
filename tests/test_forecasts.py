from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from stock_metrics.catalog import Unit
from stock_metrics.charts import (
    estimate_label,
    format_money,
    price_target_chart,
    revenue_forecast_chart,
)
from stock_metrics.config import Settings
from stock_metrics.metrics import TTM_FISCAL_YEAR, forward_pe, growth
from stock_metrics.service import StockMetricsService
from stock_metrics.sources import forecasts as fc
from stock_metrics.sources.forecasts import Forecasts, parse_forecasts


def epoch(day: str) -> int:
    return int(datetime.fromisoformat(day).replace(tzinfo=UTC).timestamp())


# Made-up figures for a company whose fiscal year ends on 31 January.
INFO: dict[str, Any] = {
    "currentPrice": 50.0,
    "currency": "USD",
    "financialCurrency": "USD",
    "lastFiscalYearEnd": epoch("2026-01-31"),
    "nextFiscalYearEnd": epoch("2027-01-31"),
    "targetMeanPrice": 60.0,
    "targetMedianPrice": 58.0,
    "targetLowPrice": 40.0,
    "targetHighPrice": 90.0,
    "numberOfAnalystOpinions": 12,
}
PERIODS = pd.Index(["0q", "+1q", "0y", "+1y"], name="period")


def table(year_ago: str, scale: float, currency: str | None = "USD") -> pd.DataFrame:
    df = pd.DataFrame(
        {
            "avg": [1.0, 1.0, 4.0, 5.0],
            "low": [0.9, 0.9, 3.0, 4.0],
            "high": [1.1, 1.1, 5.0, 7.0],
            year_ago: [0.5, 0.5, 2.0, 4.0],
        },
        index=PERIODS,
    )
    df = df * scale
    df["numberOfAnalysts"] = [9, 9, 10, 8]
    if currency:
        df["currency"] = currency
    return df


@pytest.fixture
def sample() -> Forecasts:
    return parse_forecasts(INFO, table("yearAgoEps", 1), table("yearAgoRevenue", 1e9))


def test_parse(sample: Forecasts) -> None:
    this_year, next_year = sample.years
    # Same label as the SEC data: the calendar year the fiscal year ends in.
    assert (this_year.fiscal_year, next_year.fiscal_year) == (2027, 2028)
    assert (this_year.eps, this_year.eps_low, this_year.eps_high) == (4.0, 3.0, 5.0)
    assert next_year.revenue == 5e9
    assert this_year.eps_analysts == 10
    assert sample.target_mean == 60.0
    assert sample.eps_currency == "USD"
    assert not sample.is_empty


def test_json_round_trip(sample: Forecasts) -> None:
    assert Forecasts.from_json(sample.to_json()) == sample


def test_missing_and_non_finite_values_become_none() -> None:
    eps = table("yearAgoEps", 1)
    eps.loc["0y", "avg"] = math.nan
    eps.loc["+1y", ["avg", "low", "high", "numberOfAnalysts"]] = 0  # Yahoo's "no coverage"
    f = parse_forecasts({"targetMeanPrice": "Infinity"}, eps, pd.DataFrame())
    assert [y.eps for y in f.years] == [None, None]
    assert f.years[0].revenue is None
    assert f.target_mean is None
    assert f.is_empty
    f.to_json()  # would raise on NaN


def test_fiscal_year_labels_without_or_with_odd_dates() -> None:
    eps, rev = table("yearAgoEps", 1), table("yearAgoRevenue", 1)
    unknown = parse_forecasts({}, eps, rev)
    assert estimate_label(unknown.years[0]) == "This fiscal year (est.)"
    # A "next" year end two years out is not the year in progress.
    odd = {**INFO, "nextFiscalYearEnd": epoch("2028-01-31")}
    assert parse_forecasts(odd, eps, rev).years[0].fiscal_year == 2027


def test_currency_falls_back_to_reporting_currency() -> None:
    f = parse_forecasts(
        {**INFO, "financialCurrency": "MXN"},
        table("yearAgoEps", 1, currency=None),
        table("yearAgoRevenue", 1),
    )
    assert (f.eps_currency, f.revenue_currency) == ("MXN", "USD")


def test_forward_pe_and_growth() -> None:
    assert forward_pe(50.0, 4.0, "USD", "USD") == 12.5
    assert math.isnan(forward_pe(50.0, -1.0, "USD", "USD"))
    assert math.isnan(forward_pe(50.0, 4.0, "USD", "MXN"))
    assert math.isnan(forward_pe(50.0, 4.0, None, None))
    assert growth(1.0, -2.0) == 1.5
    assert math.isnan(growth(1.0, None))
    assert math.isnan(growth(1.0, 0.0))


def test_format_money_uses_currency_code() -> None:
    assert format_money(4e9, Unit.CURRENCY, "USD") == "$4.00B"
    assert format_money(-4e9, Unit.CURRENCY, "MXN") == "-MXN 4.00B"
    assert format_money(None, Unit.CURRENCY, "MXN") == "N/M"


def test_revenue_chart_skips_ttm_and_reported_years(sample: Forecasts) -> None:
    history = pd.Series([2e9, 3e9], index=[2026, TTM_FISCAL_YEAR])
    fig = revenue_forecast_chart(history, sample.years)
    assert list(fig.data[0].x) == ["2026"]
    assert list(fig.data[1].x) == ["2027", "2028"]
    assert list(fig.data[1].error_y.array) == [1e9, 2e9]
    # Once FY2027 is reported, only FY2028 is still an estimate.
    fig = revenue_forecast_chart(pd.Series([2e9, 4e9], index=[2026, 2027]), sample.years)
    assert list(fig.data[1].x) == ["2028"]


def test_price_target_chart_handles_missing_range(sample: Forecasts) -> None:
    assert len(price_target_chart(sample).data) == 3
    assert len(price_target_chart(Forecasts(target_mean=60.0)).data) == 1


def test_fetch_treats_absent_sections_as_no_data(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeTicker:
        info = INFO

        @property
        def earnings_estimate(self) -> pd.DataFrame:
            raise KeyError("earningsEstimate")

        revenue_estimate = None

    monkeypatch.setattr(fc.yf, "Ticker", lambda _t: FakeTicker())
    f = fc.fetch_forecasts("TEST")
    assert not f.has_estimates
    assert f.target_mean == 60.0


class Fetcher:
    def __init__(self, result: Forecasts | Exception) -> None:
        self.result = result
        self.calls = 0

    def __call__(self, _ticker: str) -> Forecasts:
        self.calls += 1
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def make_service(tmp_path: Path, fetcher: Fetcher) -> StockMetricsService:
    return StockMetricsService(
        Settings("t t@t.dev", tmp_path / "t.db", 7), forecast_fetcher=fetcher
    )


def test_service_caches_for_a_day(tmp_path: Path, sample: Forecasts) -> None:
    fetcher = Fetcher(sample)
    svc = make_service(tmp_path, fetcher)
    assert svc.forecasts("test").forecasts == sample
    assert svc.forecasts("TEST").forecasts == sample
    assert fetcher.calls == 1
    svc.forecasts("TEST", force_refresh=True)
    assert fetcher.calls == 2
    old = (datetime.now(UTC) - timedelta(days=2)).isoformat()
    with svc.store._conn() as conn:
        conn.execute("UPDATE forecasts SET fetched_at = ?", (old,))
    svc.forecasts("TEST")
    assert fetcher.calls == 3


@pytest.mark.parametrize("bad", [ConnectionError("down"), Forecasts()])
def test_service_keeps_saved_copy_when_yahoo_fails(
    tmp_path: Path, sample: Forecasts, bad: Forecasts | Exception
) -> None:
    fetcher = Fetcher(sample)
    svc = make_service(tmp_path, fetcher)
    svc.forecasts("TEST")
    fetcher.result = bad
    data = svc.forecasts("TEST", force_refresh=True)
    assert data.stale
    assert data.forecasts == sample


def test_service_without_saved_copy(tmp_path: Path) -> None:
    with pytest.raises(ConnectionError):
        make_service(tmp_path, Fetcher(ConnectionError("down"))).forecasts("TEST")
    empty = make_service(tmp_path, Fetcher(Forecasts()))
    assert empty.forecasts("TEST").forecasts.is_empty
    assert empty.store.forecasts("TEST") is None
