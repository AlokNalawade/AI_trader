#!/usr/bin/env python3
"""
Daily profit summary for AI‑Trader (pattern_scanner + backtest_31m).

- Reads CLOSED trades from `live_pattern_results`.
- Groups them by the calendar day of `exit_time` (US/Eastern).
- Calculates:
    * trade count
    * total % profit (sum of profit_pct)
    * total $ profit (entry_price * profit_pct / 100)
- Persists the aggregation in a new `daily_profit` table for historic analysis.
- Prints a Rich table and publishes an HTML block to a **new** WordPress page (the first publish creates the page automatically).

Usage:
    python daily_profit_summary.py          # prints today’s summary & publishes
    python daily_profit_summary.py --all   # prints full historic table
"""

import argparse
import datetime
import sqlite3
import pytz
from rich.console import Console
from rich.table   import Table
import signal

def global_timeout(signum, frame):
    raise SystemExit("CRITICAL: Script exceeded maximum runtime limit (1 hour). Force killing to prevent zombie processes.")
signal.signal(signal.SIGALRM, global_timeout)
signal.alarm(3600)

# ---------------------------------------------------------------------------
# Configuration – adjust only if your WordPress credentials change
# ---------------------------------------------------------------------------
DB_NAME = "trading_log.db"
WP_URL  = "https://quarx.ca/index.php?rest_route=/wp/v2/pages"  # generic pages endpoint
WP_USER = "REDACTED_WP_USER"
WP_PASS = "REDACTED_WP_APP_PASSWORD"

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _ensure_daily_table(conn: sqlite3.Connection):
    """Create the `daily_profit` table if it does not exist."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS daily_profit (
            date TEXT PRIMARY KEY,            -- YYYY‑MM‑DD (EST)
            trade_count INTEGER,
            total_pct REAL,
            total_usd REAL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.commit()

def _fetch_closed_trades(conn: sqlite3.Connection):
    """Return a list of dicts for every CLOSED trade.
    The query selects only rows that already have an exit_time – those are the
    trades that have finished the 31‑minute evaluation.
    """
    qry = """
        SELECT exit_time, entry_price, profit_pct
        FROM live_pattern_results
        WHERE status='CLOSED' AND exit_time IS NOT NULL
    """
    rows = conn.execute(qry).fetchall()
    trades = []
    tz = pytz.timezone("US/Eastern")
    for exit_time, entry_price, profit_pct in rows:
        # exit_time may be stored as a string; convert to aware datetime
        if isinstance(exit_time, str):
            exit_dt = datetime.datetime.fromisoformat(exit_time)
        else:
            exit_dt = exit_time
        if exit_dt.tzinfo is None:
            exit_dt = tz.localize(exit_dt)
        else:
            exit_dt = exit_dt.astimezone(tz)
        trades.append({
            "date": exit_dt.strftime("%Y-%m-%d"),
            "entry_price": entry_price,
            "profit_pct": profit_pct,
        })
    return trades

def _aggregate_by_day(trades):
    """Group trades by date and compute totals."""
    agg = {}
    for t in trades:
        d = t["date"]
        usd = t["entry_price"] * t["profit_pct"] / 100.0
        if d not in agg:
            agg[d] = {"count": 0, "pct": 0.0, "usd": 0.0}
        agg[d]["count"] += 1
        agg[d]["pct"]   += t["profit_pct"]
        agg[d]["usd"]   += usd
    return agg

def _store_aggregates(conn, agg):
    """Upsert each day’s summary into `daily_profit`."""
    for d, data in agg.items():
        conn.execute(
            """
            INSERT INTO daily_profit (date, trade_count, total_pct, total_usd)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(date) DO UPDATE SET
                trade_count=excluded.trade_count,
                total_pct=excluded.total_pct,
                total_usd=excluded.total_usd,
                created_at=CURRENT_TIMESTAMP
            """,
            (d, data["count"], data["pct"], data["usd"]),
        )
    conn.commit()

def _print_table(agg, today_only=False):
    """Render a Rich table to the console."""
    console = Console()
    tbl = Table(title="📊 Daily Profit Summary (US/Eastern)")
    tbl.add_column("Date", style="bold cyan")
    tbl.add_column("Trades", justify="right")
    tbl.add_column("Total %", justify="right")
    tbl.add_column("Total $", justify="right")
    today = datetime.datetime.now(pytz.timezone("US/Eastern")).strftime("%Y-%m-%d")
    for d in sorted(agg.keys(), reverse=True):
        if today_only and d != today:
            continue
        data = agg[d]
        tbl.add_row(d, str(data["count"]), f"{data['pct']:.2f}%", f"${data['usd']:,.2f}")
    console.print(tbl)

def _publish_to_wordpress(agg, today_only=True):
    """Build a tiny HTML block and push it to a **new** WordPress page.
    The first post creates the page automatically (WordPress returns the new ID).
    Subsequent runs update the same page – we locate it by the title we set.
    """
    import requests, urllib3, json
    # Choose a unique title so the page can be identified later
    page_title = "Daily Profit Summary – AI Trader"
    # Build table rows (only today if today_only=True)
    rows = []
    today = datetime.datetime.now(pytz.timezone("US/Eastern")).strftime("%Y-%m-%d")
    for d, data in sorted(agg.items(), reverse=True):
        if today_only and d != today:
            continue
        rows.append(
            f"<tr><td>{d}</td><td>{data['count']}</td><td>{data['pct']:.2f}%</td><td>${data['usd']:,.2f}</td></tr>"
        )
    if not rows:
        return  # nothing to publish today
    html = (
        f"<h2>{page_title}</h2>"
        "<table border='1' style='border-collapse:collapse;width:100%;text-align:left;'>"
        "<tr style='background:#f2f2f2;'><th>Date</th><th>Trades</th><th>Total %</th><th>Total $</th></tr>"
        + "".join(rows)
        + "</table>"
    )
    wp_block = f"<!-- wp:html -->\n{html}\n<!-- /wp:html -->"
    payload = {"content": wp_block, "title": page_title}

    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    try:
        # First try to see if a page with this title already exists
        resp = requests.get(WP_URL, auth=(WP_USER, WP_PASS), verify=False)
        resp.raise_for_status()
        pages = resp.json()
        existing = next((p for p in pages if p.get("title", {}).get("rendered") == page_title), None)
        if existing:
            # Update the existing page
            update_url = f"{WP_URL}/{existing['id']}"
            r = requests.post(update_url, json=payload, auth=(WP_USER, WP_PASS), verify=False, timeout=30)
        else:
            # Create a fresh page
            r = requests.post(WP_URL, json=payload, auth=(WP_USER, WP_PASS), verify=False, timeout=30)
        r.raise_for_status()
        Console().print("[bold green]✅ Daily profit page created/updated on WordPress.[/bold green]")
    except Exception as e:
        Console().print(f"[bold red]❌ WordPress publish failed: {e}[/bold red]")

def main():
    parser = argparse.ArgumentParser(description="Daily profit aggregation")
    parser.add_argument("--all", action="store_true", help="Show full historic table (default shows today's only)")
    args = parser.parse_args()

    conn = sqlite3.connect(DB_NAME)
    _ensure_daily_table(conn)

    trades = _fetch_closed_trades(conn)
    agg = _aggregate_by_day(trades)

    # Persist the aggregates for future reference / charts
    _store_aggregates(conn, agg)

    # Console output – today only unless --all is specified
    _print_table(agg, today_only=not args.all)

    # Publish today’s profit to WordPress (creates a new page on first run)
    _publish_to_wordpress(agg, today_only=True)

    conn.close()

if __name__ == "__main__":
    main()
