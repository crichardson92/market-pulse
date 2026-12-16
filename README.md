# Market Pulse: S&P 500 sectors, stocks and the economy

A dashboard site that updates itself every weekday. It shows how S&P 500 sectors and stocks are performing, side by side with interest rates, inflation and other economic data.

**Live site:** `https://YOUR-USERNAME.github.io/market-pulse/` (fill in after setup)

## Pages

| Page | What it answers | Links to |
|---|---|---|
| **Market Overview** | How is the market doing this year? Which sectors lead or lag? Top and bottom 10 stocks, plus a map of where S&P 500 companies are headquartered. | Click a sector → Sector Detail. Click a ticker → Stock Detail. |
| **Sector Detail** | How is one sector doing against the S&P 500? Which industries and stocks are driving it? | Click a ticker → Stock Detail. |
| **Stock Detail** | One stock (or several, e.g. `NKE, LULU`) against the market: price history, monthly returns, and how it has done at different interest-rate levels. | |
| **Rates & Markets** | Fed funds, Treasury yields, inflation, unemployment and VIX over time. Which sectors do best when rates are high or low? | |

## Data

Three files in `docs/`, rebuilt by `scripts/build_data.py`:

| File | Grain | Source |
|---|---|---|
| `companies.parquet` | one row per S&P 500 company | [datasets/s-and-p-500-companies](https://github.com/datasets/s-and-p-500-companies) (sector, industry, HQ) |
| `prices.parquet` | one row per stock per trading day, since 2021 | Yahoo Finance via the `yfinance` library (prices adjusted for splits and dividends) |
| `macro.parquet` | one row per calendar day, since 2021 | [FRED](https://fred.stlouisfed.org/), St. Louis Fed: `DGS10`, `DGS2`, `DFF`, `CPIAUCSL`, `UNRATE`, `VIXCLS`, plus SPY from Yahoo |

**Joining daily and monthly data.** CPI and unemployment are published monthly, and yields skip holidays. The script fills every calendar day forward with the most recent published value, so `macro` joins to `prices` on date with no gaps.

**How returns are calculated.** Each price row stores the day's *log return*. Log returns add up, so any period's return is `exp(sum) - 1`, whatever dates you filter to. For a group of stocks (a sector, or the whole market), `period_return` is the return of the *average stock*: equal-weighted, not weighted by market cap. That's why it can differ from the S&P 500 (SPY), which is cap-weighted.

## Automatic updates

`.github/workflows/refresh-data.yml` runs Monday–Friday at 22:30 UTC, after the US market closes. It:

1. downloads the latest S&P 500 list, prices and FRED data,
2. stops without changing anything if the download looks broken (fewer than 450 stocks, or no SPY),
3. commits the new parquet files, which updates the live site. No rebuild is needed.

To run it by hand: **Actions** tab → **refresh-data** → **Run workflow**.

**FRED API key (recommended).** FRED's public download page can time out from GitHub's servers, so the script uses FRED's official API when it has a key. Get a free key at https://fred.stlouisfed.org/docs/api/api_key.html, then add it in the repo under **Settings → Secrets and variables → Actions → New repository secret**, named `FRED_API_KEY`. Without a key, the script falls back to the public download and retries if it's slow.

## The model

- `market.malloy` defines the sources `companies`, `macro` and `prices`. `prices` joins to the other two.
- **Access modifiers** (`##! experimental.access_modifiers`): raw columns such as `symbol`, `gics_sector` and `log_return` are `internal`. Queries and AI assistants use the documented fields built on them (`ticker`, `sector`, `period_return`), so nobody sums log returns or averages prices by mistake.
- **Documentation:** `#"` gives a one-line description of every source and field. `#(agent)` lines tell an AI assistant how to query each source: its grain, which measure to use for performance, and that `period_return` is equal-weighted.
- **Drills:** `ticker` and `sector` carry `# drill`, so clicking one anywhere opens the Stock or Sector page with that value filled in.
- `dashboards/*.malloy` is one file per page.

## Working on it

```bash
pip install -r scripts/requirements.txt
python scripts/build_data.py                         # refresh data locally
malloyyo lint                                        # check the model and every page
malloyyo dashboard dev                               # preview at http://localhost:4173
malloyyo dashboard bundle --out docs --title "Market Pulse"   # rebuild the site after changing .malloy files
```

## Keeping the repo small

Each refresh commits about 5 MB of new data, so git history grows. When it gets big, flatten the history (only on a repo you alone own, because it force-pushes):

```bash
git checkout --orphan flat && git add -A && git commit -m "flatten history"
git branch -M flat main && git push -f origin main
```

---

*For learning and portfolio purposes. Not investment advice.*
