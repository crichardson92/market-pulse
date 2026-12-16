"""
Build the three data files the dashboards read, in docs/:

  companies.parquet  one row per S&P 500 company (sector, industry, HQ state)
  prices.parquet     one row per company per trading day since 2021
  macro.parquet      one row per calendar day: rates, inflation, jobs, S&P 500 (SPY)

Run it by hand with:   python scripts/build_data.py
The GitHub Action runs the same command every weekday after the market closes.
"""

import io
import json
import os
import sys
import time
import urllib.request
from datetime import date

import duckdb
import numpy as np
import pandas as pd

START = "2021-01-01"
OUT = "docs"

COMPANIES_URL = (
    "https://raw.githubusercontent.com/datasets/"
    "s-and-p-500-companies/main/data/constituents.csv"
)

# FRED series (St. Louis Fed). The fredgraph.csv download needs no API key.
FRED_SERIES = {
    "DGS10": "treasury_10y",     # 10-year Treasury yield, daily, %
    "DGS2": "treasury_2y",       # 2-year Treasury yield, daily, %
    "DFF": "fed_funds",          # effective Fed funds rate, daily, %
    "VIXCLS": "vix",             # CBOE volatility index, daily
    "CPIAUCSL": "cpi_index",     # consumer price index, monthly
    "UNRATE": "unemployment",    # unemployment rate, monthly, %
}

US_STATES = {
    "Alabama", "Alaska", "Arizona", "Arkansas", "California", "Colorado",
    "Connecticut", "Delaware", "District of Columbia", "Florida", "Georgia",
    "Hawaii", "Idaho", "Illinois", "Indiana", "Iowa", "Kansas", "Kentucky",
    "Louisiana", "Maine", "Maryland", "Massachusetts", "Michigan", "Minnesota",
    "Mississippi", "Missouri", "Montana", "Nebraska", "Nevada", "New Hampshire",
    "New Jersey", "New Mexico", "New York", "North Carolina", "North Dakota",
    "Ohio", "Oklahoma", "Oregon", "Pennsylvania", "Rhode Island",
    "South Carolina", "South Dakota", "Tennessee", "Texas", "Utah", "Vermont",
    "Virginia", "Washington", "West Virginia", "Wisconsin", "Wyoming",
}


def fetch_text(url: str, tries: int = 4, timeout: int = 120) -> str:
    """Download a URL as text, retrying with a growing wait if the server is slow."""
    headers = {"User-Agent": "Mozilla/5.0 (market-pulse student dashboard)"}
    for attempt in range(1, tries + 1):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8")
        except Exception as e:                     # timeouts, 5xx, dropped connections
            if attempt == tries:
                raise
            wait = 20 * attempt
            print(f"  {url.split('?')[0]} failed ({e}); retrying in {wait}s")
            time.sleep(wait)


# ---------------------------------------------------------------- companies
def build_companies(raw: pd.DataFrame) -> pd.DataFrame:
    df = raw.rename(columns={
        "Symbol": "symbol",
        "Security": "company",
        "GICS Sector": "gics_sector",
        "GICS Sub-Industry": "gics_sub_industry",
        "Headquarters Location": "hq_location",
        "Date added": "date_added",
        "Founded": "founded",
    })
    place = df["hq_location"].fillna("").str.split(",")
    df["hq_city"] = place.str[0].str.strip()
    last = place.str[-1].str.strip()
    df["hq_state"] = last.where(last.isin(US_STATES))          # US states only
    df["hq_country"] = np.where(df["hq_state"].notna(), "United States", last)
    df["date_added"] = pd.to_datetime(df["date_added"], errors="coerce").dt.date
    df["founded"] = df["founded"].astype(str).str.extract(r"(\d{4})")[0].astype("Int64")
    cols = ["symbol", "company", "gics_sector", "gics_sub_industry",
            "hq_city", "hq_state", "hq_country", "date_added", "founded"]
    return df[cols].sort_values("symbol").reset_index(drop=True)


# ---------------------------------------------------------------- prices
def download_prices(symbols: list[str]) -> pd.DataFrame:
    """Long table: symbol, trade_date, close (split- and dividend-adjusted)."""
    import yfinance as yf

    yahoo = {s: s.replace(".", "-") for s in symbols}          # BRK.B -> BRK-B
    # Yahoo sometimes throttles cloud servers, so try up to 3 times.
    for attempt in range(1, 4):
        data = yf.download(list(yahoo.values()) + ["SPY"], start=START,
                           auto_adjust=True, progress=False, threads=True)
        got = data["Close"].notna().any().sum() if len(data) else 0
        print(f"attempt {attempt}: prices for {got} tickers")
        if got >= 450:
            break
        time.sleep(60)
    long = data["Close"].stack().rename("close").reset_index()
    long.columns = ["trade_date", "yahoo_symbol", "close"]
    back = {v: k for k, v in yahoo.items()}
    long["symbol"] = long["yahoo_symbol"].map(back).fillna(long["yahoo_symbol"])
    return long[["symbol", "trade_date", "close"]]


def finish_prices(long: pd.DataFrame) -> pd.DataFrame:
    df = long.dropna(subset=["close"]).copy()
    df["trade_date"] = pd.to_datetime(df["trade_date"]).dt.date
    df = df.sort_values(["symbol", "trade_date"])
    prev = df.groupby("symbol")["close"].shift(1)
    # Log returns add up over time, so any period's return is exp(sum) - 1.
    # The first day of each stock has no prior close: count it as a 0% day.
    df["log_return"] = np.log(df["close"] / prev).round(5).fillna(0.0)
    # float32 keeps ~7 significant digits: plenty for a price, and the file is
    # half the size. The Action commits this file every weekday, so size matters.
    df["close"] = df["close"].astype("float32")
    return df[["symbol", "trade_date", "close", "log_return"]].reset_index(drop=True)


def attach_latest(companies: pd.DataFrame, prices: pd.DataFrame) -> pd.DataFrame:
    """Add each company's most recent close, so it shows whatever dates are filtered."""
    last = (prices.sort_values("trade_date").groupby("symbol").tail(1)
            .rename(columns={"close": "last_close", "trade_date": "last_trade_date"}))
    return companies.merge(last[["symbol", "last_close", "last_trade_date"]], on="symbol", how="left")


# ---------------------------------------------------------------- macro
FRED_FROM = "2019-01-01"      # two years early, so inflation (vs a year ago) has history


def download_fred(series_id: str) -> pd.Series:
    """One FRED series as a date-indexed Series.

    With a FRED_API_KEY (free at fred.stlouisfed.org, saved as a GitHub secret)
    this uses FRED's official API, which is the reliable route. Without one it
    falls back to the public CSV download, which can be slow from cloud servers.
    """
    key = os.environ.get("FRED_API_KEY", "").strip()
    if key:
        text = fetch_text(
            "https://api.stlouisfed.org/fred/series/observations"
            f"?series_id={series_id}&api_key={key}&file_type=json"
            f"&observation_start={FRED_FROM}")
        obs = json.loads(text)["observations"]
        df = pd.DataFrame(obs)[["date", "value"]]
    else:
        text = fetch_text("https://fred.stlouisfed.org/graph/fredgraph.csv"
                          f"?id={series_id}&cosd={FRED_FROM}")
        df = pd.read_csv(io.StringIO(text))
    df.columns = ["obs_date", "value"]
    df["obs_date"] = pd.to_datetime(df["obs_date"])
    df["value"] = pd.to_numeric(df["value"], errors="coerce")       # "." = missing
    print(f"FRED {series_id}: {df['value'].notna().sum()} observations")
    return df.dropna().set_index("obs_date")["value"]


def build_macro(fred: dict[str, pd.Series], spy: pd.DataFrame) -> pd.DataFrame:
    """One row per calendar day, so it joins to prices on date with no gaps.

    Monthly series (CPI, unemployment) and daily series with holidays are
    carried forward: each day shows the most recent value published.
    """
    days = pd.date_range(START, pd.Timestamp(date.today()), freq="D")
    out = pd.DataFrame(index=days)
    for sid, name in FRED_SERIES.items():
        s = fred[sid]
        if sid == "CPIAUCSL":                       # monthly index -> % change vs a year ago
            s = (s.pct_change(12) * 100).rename("cpi_yoy")
            name = "cpi_yoy"
        out[name] = s.reindex(out.index.union(s.index)).ffill().reindex(out.index)
    out["yield_curve_spread"] = out["treasury_10y"] - out["treasury_2y"]

    spy = spy.set_index(pd.to_datetime(spy["trade_date"]))
    out["spy_close"] = spy["close"].reindex(out.index).ffill()
    # Non-trading days get a 0 log return so summing over any date range works.
    out["spy_log_return"] = spy["log_return"].reindex(out.index).fillna(0.0)
    out["is_trading_day"] = out.index.isin(spy.index)
    out["is_latest"] = out.index == out.index.max()
    rate_cols = [c for c in out.columns if c not in ("spy_log_return", "is_trading_day", "is_latest")]
    out[rate_cols] = out[rate_cols].round(4)
    out["spy_log_return"] = out["spy_log_return"].round(6)
    out = out.reset_index(names="obs_date")
    out["obs_date"] = out["obs_date"].dt.date
    return out


# ---------------------------------------------------------------- write
def write_parquet(df: pd.DataFrame, name: str, order: str) -> None:
    if len(df) == 0:
        sys.exit(f"ERROR: {name} has 0 rows; not overwriting the old file.")
    con = duckdb.connect()
    con.register("df", df)
    con.execute(f"COPY (SELECT * FROM df ORDER BY {order}) TO '{OUT}/{name}.parquet' "
                "(FORMAT PARQUET, COMPRESSION ZSTD, COMPRESSION_LEVEL 19)")
    print(f"wrote {OUT}/{name}.parquet: {len(df):,} rows")


def main() -> None:
    companies = build_companies(pd.read_csv(io.StringIO(fetch_text(COMPANIES_URL))))
    prices = finish_prices(download_prices(companies["symbol"].tolist()))
    spy = prices[prices["symbol"] == "SPY"]
    prices = prices[prices["symbol"] != "SPY"]
    fred = {sid: download_fred(sid) for sid in FRED_SERIES}
    macro = build_macro(fred, spy)
    companies = attach_latest(companies, prices)

    # Sanity checks: stop before overwriting good data with a broken download.
    if prices["symbol"].nunique() < 450:
        sys.exit(f"ERROR: only {prices['symbol'].nunique()} stocks downloaded; expected ~500.")
    if spy.empty:
        sys.exit("ERROR: SPY did not download.")

    write_parquet(companies, "companies", "symbol")
    write_parquet(prices, "prices", "symbol, trade_date")
    write_parquet(macro, "macro", "obs_date")


if __name__ == "__main__":
    main()
