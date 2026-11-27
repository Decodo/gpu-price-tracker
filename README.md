# GPU price tracker

Checks one GPU (ASUS Prime GeForce RTX 5070 Ti OC, `PRIME-RTX5070TI-O16G`) at Newegg, Best Buy,
Amazon, Micro Center and B&H Photo. It saves every offer to SQLite and posts to Discord on real
price drops and restocks.

| File | What it does |
| --- | --- |
| `products.json` | GPUs to track: model, SKU, MSRP, one product URL per store |
| `fetchers.py` | Gets pages through the Decodo Web Data API (default), or directly with requests / Playwright |
| `parsers.py` | Extracts offers: JSON-LD first, then store-specific CSS selectors; normalizes price, stock and condition |
| `storage.py` | SQLite schema: one row per offer per check, plus sent alerts |
| `alerts.py` | Price-drop and restock rules, Discord webhook |
| `tracker.py` | Runs one check of every page; schedule it with cron |

## Setup

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

Fill in `.env` with `DECODO_API_KEY` and `DISCORD_WEBHOOK_URL`.

## Run

```bash
.venv/bin/python tracker.py --dry-run          # print alerts instead of posting them
.venv/bin/python tracker.py                    # normal run
.venv/bin/python tracker.py --save-html pages  # keep the fetched HTML to fix selectors
.venv/bin/python tracker.py --fetcher direct   # no API: requests, or Playwright for "render": true pages
```

Cron, about every 6 hours. Cron doesn't catch up on runs missed while a laptop sleeps, so it tries
every hour and `--min-hours 6` skips (with no requests) until the last run is 6 hours old:

```
0 * * * * cd /path/to/gpu-price-tracker && .venv/bin/python tracker.py --min-hours 6 >> tracker.log 2>&1
```

Failed Decodo requests (500, 502, 503, 524, 613) are retried once after 5 seconds. Decodo doesn't
bill 500, 524 or 613.

## Where each store's data comes from (tested November 27, 2026, via Decodo)

| Store | Decodo request | Data source | Sellers |
| --- | --- | --- | --- |
| Newegg | universal, no rendering | `window.__initialState__.ItemDetail` embedded JSON | Buy-box listing only (other sellers aren't on the page) |
| Best Buy | universal, no rendering | Streamed GraphQL chunks (`productBySkuId`) | Featured listing + Best Buy's own SKU page (`/sku/6614742`); marketplace sellers show as an ID |
| Amazon | `amazon_pricing` template, `parse: true` | Decodo's parsed offer list | Every seller and condition |
| Micro Center | universal, no rendering | JSON-LD price + `.inventory` stock text | Micro Center, for the store in `?storeid=` |
| B&H Photo | universal, `headless: html` (fails with 613 without it) | JSON-LD price + `data-selenium` stock text | B&H |

## Alert rules

- **Price drop:** a new, in-stock offer is below the lowest price that held for two checks at any
  store in the last 30 days. The drop must also hold for two checks in a row. Until a GPU has
  3 checks, its MSRP is the baseline. Without an MSRP, it compares against every price seen since
  the first scrape.
- **Restock:** an offer goes from sold out or preorder to in stock, at any price.
- Every seller is recorded (Amazon and Newegg marketplace sellers included). Only new-condition
  offers trigger alerts, because open-box and used lows would hide real drops on new cards.
