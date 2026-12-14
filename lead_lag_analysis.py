"""
Historical lead/lag analysis for AI_trader.

Tests whether unusual options signals genuinely precede meaningful
underlying stock price moves over subsequent trading-day horizons (+1d, +3d, +5d, +10d),
broken down by whether the underlying was quiet vs. already moving at scan time.
"""

import argparse
import os
import sqlite3
from typing import Callable, Dict, Iterable, List, Optional, Tuple

import pandas as pd
from rich.console import Console
from rich.table import Table

console = Console()

DEFAULT_HORIZONS = (1, 3, 5, 10)


def fetch_stock_history_yf(ticker: str, start_date: str) -> pd.DataFrame:
    import yfinance as yf

    tk = yf.Ticker(ticker)
    return tk.history(start=start_date)


def evaluate_signal_forward_returns(
    signal_row: dict,
    history_df: pd.DataFrame,
    horizons: Iterable[int] = DEFAULT_HORIZONS,
    move_threshold_pct: float = 2.0,
) -> Optional[dict]:
    """
    Evaluate forward underlying returns after a single options anomaly signal.
    """
    if history_df is None or history_df.empty:
        return None

    scan_ts = pd.to_datetime(signal_row["scan_time"], utc=True, errors="coerce")
    if pd.isna(scan_ts):
        return None

    hist = history_df.copy()
    hist_idx = pd.to_datetime(hist.index, utc=True)
    hist.index = hist_idx
    hist = hist.sort_index()

    scan_day = scan_ts.normalize()
    future = hist[hist.index >= scan_day]
    if future.empty:
        return None

    entry_price = float(signal_row.get("Stock Price") or 0.0)
    if entry_price <= 0:
        entry_price = float(future["Close"].iloc[0])
    if entry_price <= 0:
        return None

    opt_type = str(signal_row.get("Type", "")).upper()
    direction = 1.0 if opt_type == "CALL" else (-1.0 if opt_type == "PUT" else 0.0)

    record = {
        "ticker": signal_row["Ticker"],
        "scan_time": str(signal_row["scan_time"]),
        "option_type": opt_type,
        "entry_stock_price": round(entry_price, 4),
        "underlying_context": signal_row.get("UnderlyingContext", "UNKNOWN"),
        "anomaly_score": float(signal_row.get("AnomalyScore") or 0.0),
    }

    best_directional_move = None
    for h in horizons:
        col_ret = f"fwd_ret_{h}d_pct"
        col_hit = f"hit_{h}d"
        if len(future) > h:
            fwd_close = float(future["Close"].iloc[h])
            raw_ret_pct = ((fwd_close - entry_price) / entry_price) * 100.0
            dir_ret_pct = raw_ret_pct * direction if direction != 0.0 else raw_ret_pct
            hit = int(dir_ret_pct >= move_threshold_pct)
            record[col_ret] = round(raw_ret_pct, 2)
            record[col_hit] = hit
            if best_directional_move is None or dir_ret_pct > best_directional_move:
                best_directional_move = dir_ret_pct
        else:
            record[col_ret] = None
            record[col_hit] = None

    record["max_directional_move_pct"] = (
        round(best_directional_move, 2) if best_directional_move is not None else None
    )
    return record


def run_lead_lag_analysis(
    db_name: str = os.getenv("AI_TRADER_DB", "trading_log.db"),
    horizons: Tuple[int, ...] = DEFAULT_HORIZONS,
    move_threshold_pct: float = 2.0,
    history_fetcher: Callable[[str, str], pd.DataFrame] = fetch_stock_history_yf,
    persist: bool = True,
) -> Dict[str, object]:
    """
    Load historical unusual_options signals, compute forward stock returns,
    and summarize lead-vs-concurrent predictive hit rates.
    """
    if not os.path.exists(db_name):
        console.print(f"[yellow]Database '{db_name}' not found.[/yellow]")
        return {"records": [], "summary": {}}

    conn = sqlite3.connect(db_name)
    try:
        signals_df = pd.read_sql_query("SELECT * FROM unusual_options", conn)
    except Exception:
        conn.close()
        console.print("[yellow]No 'unusual_options' table found in database.[/yellow]")
        return {"records": [], "summary": {}}

    if signals_df.empty:
        conn.close()
        console.print("[yellow]No unusual options signals recorded yet.[/yellow]")
        return {"records": [], "summary": {}}

    history_cache: Dict[str, pd.DataFrame] = {}
    records: List[dict] = []

    for _, row in signals_df.iterrows():
        ticker = row["Ticker"]
        scan_date = str(row["scan_time"])[:10]
        if ticker not in history_cache:
            try:
                history_cache[ticker] = history_fetcher(ticker, scan_date)
            except Exception:
                history_cache[ticker] = pd.DataFrame()

        evaluated = evaluate_signal_forward_returns(
            row.to_dict(),
            history_cache[ticker],
            horizons=horizons,
            move_threshold_pct=move_threshold_pct,
        )
        if evaluated is not None:
            records.append(evaluated)

    results_df = pd.DataFrame(records)
    summary: Dict[str, dict] = {}

    if not results_df.empty:
        for ctx, group in results_df.groupby("underlying_context"):
            ctx_summary = {"count": int(len(group))}
            for h in horizons:
                hit_col = f"hit_{h}d"
                valid = group[hit_col].dropna()
                ctx_summary[f"hit_rate_{h}d_pct"] = round(float(valid.mean() * 100.0), 1) if not valid.empty else None
            summary[str(ctx)] = ctx_summary

        if persist:
            results_df.to_sql("lead_lag_results", conn, if_exists="replace", index=False)

    conn.close()

    if summary:
        tbl = Table(title=f"Lead/Lag Signal Evaluation (Directional Move >= {move_threshold_pct:.1f}%)")
        tbl.add_column("Underlying Context", style="cyan")
        tbl.add_column("Signals", justify="right")
        for h in horizons:
            tbl.add_column(f"+{h}d Hit Rate", justify="right", style="green")

        for ctx, stats in summary.items():
            row_vals = [ctx, str(stats["count"])]
            for h in horizons:
                val = stats.get(f"hit_rate_{h}d_pct")
                row_vals.append(f"{val:.1f}%" if val is not None else "-")
            tbl.add_row(*row_vals)

        console.print(tbl)

    return {"records": records, "summary": summary}


def main():
    parser = argparse.ArgumentParser(description="Historical Lead/Lag Analysis for Unusual Options")
    parser.add_argument("--db", type=str, default=os.getenv("AI_TRADER_DB", "trading_log.db"))
    parser.add_argument("--threshold", type=float, default=2.0, help="Directional move threshold %% (default: 2.0)")
    args = parser.parse_args()
    run_lead_lag_analysis(db_name=args.db, move_threshold_pct=args.threshold)


if __name__ == "__main__":
    main()
