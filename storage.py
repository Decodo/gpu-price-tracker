"""SQLite storage: one row per offer per check, plus a log of sent alerts."""
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS checks (
    id          INTEGER PRIMARY KEY,
    run_id      TEXT NOT NULL,   -- every row from one tracker run shares a run_id
    checked_at  TEXT NOT NULL,   -- UTC, ISO 8601
    model       TEXT NOT NULL,
    sku         TEXT NOT NULL,   -- manufacturer part number, same across stores
    store       TEXT NOT NULL,
    url         TEXT NOT NULL,
    seller      TEXT NOT NULL,
    condition   TEXT NOT NULL,
    price       REAL,
    list_price  REAL,
    currency    TEXT,
    stock       TEXT NOT NULL,
    source      TEXT
);
CREATE INDEX IF NOT EXISTS idx_checks_sku_time ON checks (sku, checked_at);

CREATE TABLE IF NOT EXISTS alerts (
    id         INTEGER PRIMARY KEY,
    sent_at    TEXT NOT NULL,
    kind       TEXT NOT NULL,    -- price_drop | restock
    sku        TEXT NOT NULL,
    store      TEXT NOT NULL,
    seller     TEXT NOT NULL,
    condition  TEXT NOT NULL,
    price      REAL
);
"""


def connect(path: str = "prices.db") -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def save_offers(conn, run_id, checked_at, product, page, offers):
    conn.executemany(
        """INSERT INTO checks (run_id, checked_at, model, sku, store, url, seller, condition,
                               price, list_price, currency, stock, source)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (run_id, checked_at, product["model"], product["sku"], page["store"], page["url"],
             o.seller, o.condition, o.price, o.list_price, o.currency, o.stock, o.source)
            for o in offers
        ],
    )
    conn.commit()
