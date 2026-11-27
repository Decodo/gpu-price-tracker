"""Alert rules and Discord delivery.

Price drop: an in-stock offer is below the lowest price seen for the same GPU at any
store in the last 30 days, and the drop held for two checks in a row. Until a GPU has
MIN_HISTORY_RUNS checks, its official MSRP (if set) is the baseline instead.
Restock: an offer that was sold out or on preorder is in stock again, at any price.
"""
import os
from datetime import datetime, timedelta, timezone

import requests

HISTORY_DAYS = 30
MIN_HISTORY_RUNS = 3
ALERT_CONDITIONS = ("new",)  # open-box and refurbished lows would make every new price look expensive

SAME_OFFER = "sku = ? AND store = ? AND seller = ? AND condition = ?"


def find_alerts(conn, product: dict, run_id: str) -> list[dict]:
    alerts = []
    rows = conn.execute("SELECT * FROM checks WHERE run_id = ? AND sku = ?", (run_id, product["sku"]))
    for row in rows.fetchall():
        offer_key = (row["sku"], row["store"], row["seller"], row["condition"])
        prev = conn.execute(
            f"SELECT * FROM checks WHERE {SAME_OFFER} AND run_id < ? ORDER BY run_id DESC LIMIT 1",
            (*offer_key, run_id),
        ).fetchone()
        if prev is None or row["condition"] not in ALERT_CONDITIONS:
            continue

        if row["stock"] == "in_stock" and prev["stock"] in ("sold_out", "preorder"):
            alerts.append(build_alert("restock", product, row, previous_low=None, baseline_label=None))

        if row["stock"] == "in_stock" and prev["stock"] == "in_stock" and row["price"] and prev["price"]:
            held_price = max(row["price"], prev["price"])  # ignore drops that last a single check
            baseline, label = price_baseline(conn, product, row, prev)
            if baseline is not None and held_price < baseline:
                alerts.append(build_alert("price_drop", product, row, baseline, label, held_price))

    # Two pages can return the same offer (Best Buy's default listing is often its own SKU page).
    unique = {(a["kind"], a["store"], a["seller"], a["condition"]): a for a in alerts}
    return [a for a in unique.values() if not already_sent(conn, a)]


def price_baseline(conn, product, row, prev):
    """Lowest price that held for two checks in a row, at any store, before this run."""
    runs = conn.execute("SELECT COUNT(DISTINCT run_id) FROM checks WHERE sku = ?", (row["sku"],)).fetchone()[0]
    if product.get("msrp") and runs < MIN_HISTORY_RUNS:
        return float(product["msrp"]), "MSRP"

    since = (datetime.now(timezone.utc) - timedelta(days=HISTORY_DAYS)).isoformat()
    history = conn.execute(
        """SELECT store, seller, condition, price, stock FROM checks
           WHERE sku = ? AND checked_at >= ? AND run_id < ? ORDER BY run_id""",
        (row["sku"], since, row["run_id"]),
    ).fetchall()

    last_price, held_lows, seen_prices = {}, [], []
    for h in history:
        if h["condition"] not in ALERT_CONDITIONS:
            continue
        price = h["price"] if h["stock"] == "in_stock" else None
        offer = (h["store"], h["seller"], h["condition"])
        if price and last_price.get(offer):
            held_lows.append(max(price, last_price[offer]))  # one-check blips never set the low
        if price:
            seen_prices.append(price)
        last_price[offer] = price

    # With no MSRP and a short history, compare against every price seen since the first scrape.
    low = min(held_lows or seen_prices, default=None)
    return low, f"{HISTORY_DAYS}-day low across all stores"


def build_alert(kind, product, row, previous_low, baseline_label, price=None):
    return {
        "kind": kind,
        "model": product["model"],
        "sku": row["sku"],
        "store": row["store"],
        "seller": row["seller"],
        "condition": row["condition"],
        "price": price or row["price"],
        "list_price": row["list_price"],
        "previous_low": previous_low,
        "baseline_label": baseline_label,
        "url": row["url"],
    }


def already_sent(conn, alert) -> bool:
    """Skip a price-drop alert identical to the last one sent for the same offer in the history window.

    Restocks are never skipped: they only fire on a sold-out -> in-stock change, so each one is new,
    even when a card keeps coming back at the same price.
    """
    if alert["kind"] == "restock":
        return False
    since = (datetime.now(timezone.utc) - timedelta(days=HISTORY_DAYS)).isoformat()
    last = conn.execute(
        f"""SELECT price FROM alerts WHERE kind = ? AND {SAME_OFFER} AND sent_at >= ?
            ORDER BY sent_at DESC LIMIT 1""",
        (alert["kind"], alert["sku"], alert["store"], alert["seller"], alert["condition"], since),
    ).fetchone()
    return last is not None and last["price"] == alert["price"]


def format_alert(a: dict) -> str:
    money = lambda v: f"${v:,.2f}" if v is not None else "n/a"
    if a["kind"] == "restock":
        lines = [f"**Back in stock: {a['model']}**", f"{a['store']} (seller: {a['seller']}) at {money(a['price'])}"]
    else:
        lines = [
            f"**Price drop: {a['model']}**",
            f"Store: {a['store']} (seller: {a['seller']})",
            f"New price: {money(a['price'])} (held for 2 checks)",
            f"Previous low: {money(a['previous_low'])} ({a['baseline_label']})",
        ]
        if a["list_price"]:
            lines.append(f"Store's \"was\" price: {money(a['list_price'])}")
    lines.append(a["url"])
    return "\n".join(lines)


def send_alerts(conn, alerts: list[dict], dry_run: bool = False):
    webhook = os.getenv("DISCORD_WEBHOOK_URL")
    for alert in alerts:
        message = format_alert(alert)
        if dry_run or not webhook:
            print(f"\n[ALERT]\n{message}")
        else:
            response = requests.post(webhook, json={"username": "GPU Price Tracker", "content": message}, timeout=15)
            response.raise_for_status()
        conn.execute(
            "INSERT INTO alerts (sent_at, kind, sku, store, seller, condition, price) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (datetime.now(timezone.utc).isoformat(), alert["kind"], alert["sku"], alert["store"],
             alert["seller"], alert["condition"], alert["price"]),
        )
        conn.commit()
