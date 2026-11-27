"""GPU price tracker: check every product page, save the offers, alert on real drops and restocks.

Run it a few times a day. On a laptop, let cron try every hour and skip until 6 hours have
passed, so a check missed while the machine slept runs within an hour of waking:
    0 * * * * cd /path/to/gpu-price-tracker && .venv/bin/python tracker.py --min-hours 6
"""
import argparse
import json
import logging
import random
import time
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

from alerts import find_alerts, send_alerts
from fetchers import fetch_page
from parsers import parse_offers
from storage import connect, save_offers

log = logging.getLogger("gpu-tracker")


def run(products_file: str, db_path: str, fetcher: str, dry_run: bool, save_html: str | None):
    products = json.loads(Path(products_file).read_text())["products"]
    conn = connect(db_path)
    run_id = datetime.now(timezone.utc).isoformat(timespec="seconds")

    for product in products:
        for n, page in enumerate(product["pages"], start=1):
            try:
                raw = fetch_page(page, fetcher)
                if save_html and isinstance(raw, str):
                    name = page["store"].replace(" ", "_").replace("&", "and")
                    out = Path(save_html) / f"{product['sku']}_{n}_{name}.html"
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_text(raw)
                offers = parse_offers(page["store"], raw)
            except Exception as error:  # one broken store must not stop the others
                log.error("%s | %s: %s", product["sku"], page["store"], error)
                continue

            checked_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            save_offers(conn, run_id, checked_at, product, page, offers)
            for o in offers:
                price = f"${o.price:,.2f}" if o.price is not None else "-"
                was = f" (was ${o.list_price:,.2f})" if o.list_price else ""
                log.info("%-12s %-10s %-9s %-11s seller: %s%s [%s]",
                         page["store"], price, o.stock, o.condition, o.seller, was, o.source)

            if fetcher != "decodo":
                time.sleep(random.uniform(3, 8))  # space out direct requests to each store

        send_alerts(conn, find_alerts(conn, product, run_id), dry_run=dry_run)

    conn.close()


def hours_since_last_run(db_path: str) -> float | None:
    if not Path(db_path).exists():
        return None
    conn = connect(db_path)
    last = conn.execute("SELECT MAX(run_id) FROM checks").fetchone()[0]
    conn.close()
    if last is None:
        return None
    return (datetime.now(timezone.utc) - datetime.fromisoformat(last)).total_seconds() / 3600


def main():
    load_dotenv()
    parser = argparse.ArgumentParser(description="Track GPU prices and stock across stores.")
    parser.add_argument("--products", default="products.json", help="product list (default: products.json)")
    parser.add_argument("--db", default="prices.db", help="SQLite file (default: prices.db)")
    parser.add_argument("--fetcher", choices=["decodo", "direct"], default="decodo",
                        help="decodo = Web Data API (default); direct = requests, or Playwright for render: true pages")
    parser.add_argument("--dry-run", action="store_true", help="print alerts instead of posting to Discord")
    parser.add_argument("--save-html", metavar="DIR", help="save each fetched page, to debug selectors")
    parser.add_argument("--min-hours", type=float, default=0,
                        help="skip (no requests) unless the last run is at least this many hours old")
    args = parser.parse_args()

    if args.min_hours:
        age = hours_since_last_run(args.db)
        if age is not None and age < args.min_hours - 0.1:  # 6 min of slack for clock drift
            return

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    run(args.products, args.db, args.fetcher, args.dry_run, args.save_html)


if __name__ == "__main__":
    main()
