"""All figures here are made up. Never paste real Wisesheets data into this public repo."""

from __future__ import annotations

from pathlib import Path

import pytest

from stock_metrics.config import Settings
from stock_metrics.service import StockMetricsService
from stock_metrics.sources.forecasts import Forecasts
from stock_metrics.sources.wisesheets import read_estimates

CSV = """ticker,metric,period,value,currency,as_of
ZZZ,fiscal_year_check,LY,{check},,2026-12-25
ZZZ,est_revenue_avg,FY2028,5000000000,{cur},2026-12-25
ZZZ,est_revenue_avg,FY2027,4000000000,{cur},2026-12-25
ZZZ,est_revenue_low,FY2027,3000000000,{cur},2026-12-25
ZZZ,est_revenue_analysts,FY2027,10,,2026-12-25
ZZZ,est_eps_avg,FY2027,4,{cur},2026-12-25
ZZZ,est_eps_avg,FY2028,,{cur},2026-12-25
ZZZ,est_revenue_avg,FY2029,,{cur},2026-12-25
ZZZ,price_target_avg,LAST_MONTH,60,,2026-12-25
YYY,est_revenue_avg,FY2027,,,2026-12-25
"""


@pytest.fixture
def path(tmp_path: Path) -> Path:
    p = tmp_path / "estimates.csv"
    p.write_text(CSV.format(check="matched", cur="USD"))
    return p


def test_reads_years_in_order_and_skips_blank_ones(path: Path) -> None:
    ws = read_estimates(path, "zzz")
    assert ws is not None
    assert [y.fiscal_year for y in ws.years] == [2027, 2028]
    first, second = ws.years
    assert (first.revenue, first.revenue_low, first.revenue_high) == (4e9, 3e9, None)
    assert (first.revenue_analysts, first.eps) == (10, 4.0)
    assert first.revenue_year_ago is None
    assert (second.revenue_year_ago, second.eps) == (4e9, None)
    assert (ws.confirmed, ws.revenue_currency, ws.eps_currency) == (True, "USD", "USD")
    assert ws.as_of == "2026-12-25"


def test_uncovered_tickers(path: Path) -> None:
    assert read_estimates(path, "YYY") is None  # listed, but every value blank
    assert read_estimates(path, "AAA") is None


def test_unconfirmed_check_hides_currency(path: Path) -> None:
    path.write_text(CSV.format(check="assumed", cur="USD"))
    ws = read_estimates(path, "ZZZ")
    assert ws is not None
    assert not ws.confirmed
    assert ws.revenue_currency is None
    assert ws.eps_currency is None


def test_reported_years_are_dropped(path: Path) -> None:
    ws = read_estimates(path, "ZZZ")
    assert ws is not None
    later = ws.after(2027)
    assert later is not None
    assert [y.fiscal_year for y in later.years] == [2028]
    assert ws.after(2028) is None


def test_merge_keeps_yahoo_price_and_targets(path: Path) -> None:
    ws = read_estimates(path, "ZZZ")
    assert ws is not None
    f = ws.merged_into(Forecasts(price=50.0, price_currency="USD", target_mean=55.0))
    assert (f.price, f.target_mean, len(f.years)) == (50.0, 55.0, 2)
    assert f.eps_currency == "USD"


def test_service_reports_file_problems(tmp_path: Path, path: Path) -> None:
    def service(csv: Path | None) -> StockMetricsService:
        return StockMetricsService(Settings("t t@t.dev", tmp_path / "t.db", 7, wisesheets_path=csv))

    assert service(None).wisesheets_estimates("ZZZ", 2026) == (None, "")
    found, problem = service(path).wisesheets_estimates("ZZZ", 2026)
    assert found is not None and problem == ""
    assert "no file" in service(tmp_path / "gone.csv").wisesheets_estimates("ZZZ", 2026)[1]
    for bad in ("a,b\n1,2\n", ""):
        path.write_text(bad)
        assert "couldn't be read" in service(path).wisesheets_estimates("ZZZ", 2026)[1]
