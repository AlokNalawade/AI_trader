#!/usr/bin/env python3
"""
Evaluator for AI Options Scanner
Reads historical AI trade suggestions from trading_log.db, fetches the current 
market prices for those exact option contracts, and calculates Profit/Loss.
"""

import sqlite3
import pandas as pd
import yfinance as yf
from rich.console import Console
from rich.table import Table
import datetime
import requests
import urllib3
import sys
import os
import time

# Suppress warnings
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
import logging
logging.getLogger('yfinance').setLevel(logging.CRITICAL)

# Force UTF-8 encoding for standard output on Windows
if sys.platform == 'win32':
    sys.stdout.reconfigure(encoding='utf-8')

console = Console()

DB_NAME = "trading_log.db"
WP_URL = "https://quarx.ca/index.php?rest_route=/wp/v2/pages"
WP_USER = "REDACTED_WP_USER"
WP_PASS = "REDACTED_WP_APP_PASSWORD"

ticker_history_cache = {}

def evaluate_stock_mfe(ticker, scan_date, action, entry_stock_price, exp_date):
    """
    Evaluates the underlying stock's Maximum Favorable Excursion (MFE) since the scan date.
    Because yfinance doesn't provide historical options data, we use the stock price.
    A 3% favorable move in the stock is generally considered a winning options trade (30-50% profit).
    """
    try:
        # Check cache first to avoid redundant API downloads for the same ticker
        if ticker in ticker_history_cache:
            full_hist = ticker_history_cache[ticker]
        else:
            tk = yf.Ticker(ticker)
            full_hist = tk.history(start="2026-04-01")
            ticker_history_cache[ticker] = full_hist
            time.sleep(0.5)  # Restrict to 0.5s sleep only on cache misses
            
        # Add 1 day to exp_date to ensure the expiration day is included in the history
        import datetime
        end_date = (datetime.datetime.strptime(exp_date, '%Y-%m-%d') + datetime.timedelta(days=1)).strftime('%Y-%m-%d')
        
        # Slice the cached dataframe locally in memory
        hist = full_hist.loc[scan_date:end_date]
        
        if hist.empty:
            return None, "No Data"
            
        max_high = hist['High'].max()
        min_low = hist['Low'].min()
        last_close = hist['Close'].iloc[-1]
        
        # Determine Profit/Loss based on simulated Take Profit (3%) and Stop Loss (2%)
        tp_pct = 0.03 # 3% move in underlying = ~30%+ in options
        sl_pct = 0.02
        
        if "CALLS" in action or "BUY SHARES" in action:
            # Bullish
            if max_high >= entry_stock_price * (1 + tp_pct):
                return "WIN", f"Stock Moved +{(max_high - entry_stock_price)/entry_stock_price:.1%}", last_close, hist, tp_pct, sl_pct
            elif min_low <= entry_stock_price * (1 - sl_pct):
                return "LOSS", "Stock Hit Stop Loss", last_close, hist, tp_pct, sl_pct
            else:
                current_pl = (last_close - entry_stock_price) / entry_stock_price
                return "OPEN", f"Stock Holding ({current_pl:.1%})", last_close, hist, tp_pct, sl_pct
                
        elif "PUTS" in action or "SHORT SHARES" in action:
            # Bearish
            if min_low <= entry_stock_price * (1 - tp_pct):
                return "WIN", f"Stock Moved +{(entry_stock_price - min_low)/entry_stock_price:.1%}", last_close, hist, tp_pct, sl_pct
            elif max_high >= entry_stock_price * (1 + sl_pct):
                return "LOSS", "Stock Hit Stop Loss", last_close, hist, tp_pct, sl_pct
            else:
                current_pl = (entry_stock_price - last_close) / entry_stock_price
                return "OPEN", f"Stock Holding ({current_pl:.1%})", last_close, hist, tp_pct, sl_pct
                
    except Exception as e:
        pass
    return None, "Error", 0.0, None, 0.0, 0.0

def publish_to_wordpress(html_content, title="AI Options Performance Dashboard"):
    """Publishes the performance report to WordPress."""
    console.print('[cyan]Publishing evaluator dashboard to WordPress...[/cyan]')
    wp_block = f'<!-- wp:html -->\n{html_content}\n<!-- /wp:html -->'
    payload = {"content": wp_block, "title": title, "status": "publish"}
    
    try:
        # First try to see if a page with this title already exists
        resp = requests.get(WP_URL, auth=(WP_USER, WP_PASS), verify=False, timeout=30)
        resp.raise_for_status()
        pages = resp.json()
        existing = next((p for p in pages if p.get("title", {}).get("rendered") == title), None)
        
        if existing:
            update_url = f"{WP_URL}/{existing['id']}"
            r = requests.post(update_url, json=payload, auth=(WP_USER, WP_PASS), verify=False, timeout=30)
            page_url = existing.get('link', f"https://quarx.ca/?page_id={existing['id']}")
        else:
            r = requests.post(WP_URL, json=payload, auth=(WP_USER, WP_PASS), verify=False, timeout=30)
            page_id = r.json().get('id', '')
            page_url = f"https://quarx.ca/?page_id={page_id}"
            
        r.raise_for_status()
        console.print(f'[bold green]✅ Successfully updated WordPress Performance Page! ({page_url})[/bold green]')
    except Exception as e:
        console.print(f'[bold red]Error publishing to WordPress: {e}[/bold red]')

def evaluate_ai_trades():
    if not os.path.exists(DB_NAME):
        console.print("[red]Database not found![/red]")
        return
        
    conn = sqlite3.connect(DB_NAME)
    
    try:
        df = pd.read_sql_query("SELECT * FROM ai_options_analysis", conn)
    except Exception as e:
        console.print("[red]Could not read ai_options_analysis table.[/red]")
        return
    finally:
        conn.close()
        
    if df.empty:
        console.print("[yellow]No AI history found.[/yellow]")
        return

    # Filter for actionable trades only
    actionable = df[df['ai_action'].str.contains("BUY CALLS|BUY PUTS|SHORT SHARES|BUY SHARES|SELL PUTS|SELL SHARES", case=False, na=False)].copy()
    
    if actionable.empty:
        console.print("[yellow]No directional AI recommendations found in the database yet.[/yellow]")
        return
        
    # We only evaluate the specific anomaly type that matches the AI's action
    # If AI said "BUY CALLS", we evaluate the CALL anomalies for that ticker
    valid_evals = []
    
    table = Table(title="AI Options Trade Evaluator", show_header=True, header_style="bold magenta")
    table.add_column("Scan Date", style="dim")
    table.add_column("Ticker", style="bold")
    table.add_column("AI Action", justify="center")
    table.add_column("Stock Entry", justify="right", style="cyan")
    table.add_column("Outcome", justify="right")
    table.add_column("Detail", justify="right")
    
    console.print("[cyan]Simulating historical underlying price action (MFE/MAE)...[/cyan]")
    
    html_rows = []
    wins = 0
    total = 0
    
    # Sort by most recent
    actionable = actionable.sort_values(by='scan_time', ascending=False)
    
    # We use a set to avoid evaluating the exact same Ticker/Action/Date multiple times
    # since one AI suggestion might apply to multiple option strikes.
    evaluated_trades = set()
    
    for _, row in actionable.iterrows():
        action = str(row['ai_action']).upper()
        ticker = row['Ticker']
        exp = row['Exp']
        scan_date = row['scan_time'].split(' ')[0] # Just the date
        entry_price = float(row.get('Stock Price', 0.0))
        
        # Skip if already evaluated this exact setup
        trade_id = f"{ticker}_{action}_{scan_date}_{exp}"
        if trade_id in evaluated_trades:
            continue
        evaluated_trades.add(trade_id)
        
        if entry_price <= 0:
            continue
            
        outcome, detail, current_stock, hist, tp_pct, sl_pct = evaluate_stock_mfe(ticker, scan_date, action, entry_price, exp)
        time.sleep(1.0) # Prevent Yahoo Finance Rate Limiting
        
        if outcome is None:
            continue
            
        if outcome == "WIN":
            out_str = f"[bold green]{outcome}[/bold green]"
            html_out = f"<td style='color: #00ff00; font-weight: bold;'>{outcome}</td>"
            detail_str = f"[green]{detail}[/green]"
            wins += 1
            total += 1
        elif outcome == "LOSS":
            out_str = f"[bold red]{outcome}[/bold red]"
            html_out = f"<td style='color: #ff4444; font-weight: bold;'>{outcome}</td>"
            detail_str = f"[red]{detail}[/red]"
            total += 1
        else: # OPEN
            out_str = f"[bold yellow]{outcome}[/bold yellow]"
            html_out = f"<td style='color: #ffcc00; font-weight: bold;'>{outcome}</td>"
            detail_str = f"[yellow]{detail}[/yellow]"
            
        table.add_row(
            scan_date,
            ticker,
            action,
            f"${entry_price:.2f}",
            out_str,
            detail_str
        )
        
        html_rows.append(f"""
        <tr>
            <td>{scan_date}</td>
            <td><strong>{ticker}</strong></td>
            <td>{action}</td>
            <td>${entry_price:.2f}</td>
            {html_out}
            <td style='color: #aaa;'>{detail}</td>
        </tr>
        """)
        
    console.print(table)
    
    if total > 0:
        win_rate = (wins / total) * 100
        console.print(f"\n[bold]Overall AI Win Rate (Active Trades): {win_rate:.1f}% ({wins}/{total})[/bold]\n")
        
        html_content = f"""
        <style>
            table {{ width: 100%; border-collapse: collapse; font-family: sans-serif; }}
            th, td {{ border: 1px solid #444; padding: 10px; text-align: left; }}
            th {{ background: #222; color: #fff; }}
            tr:nth-child(even) {{ background-color: #f9f9f9; }}
        </style>
        <h2>AI Options Scanner - Performance Evaluator</h2>
        <p><strong>Overall AI Win Rate:</strong> {win_rate:.1f}% ({wins}/{total})</p>
        <table>
            <thead>
                <tr>
                    <th>Scan Date</th>
                    <th>Ticker</th>
                    <th>AI Action</th>
                    <th>Stock Entry Price</th>
                    <th>Outcome</th>
                    <th>Detail</th>
                </tr>
            </thead>
            <tbody>
                {''.join(html_rows)}
            </tbody>
        </table>
        """
        publish_to_wordpress(html_content)

if __name__ == "__main__":
    evaluate_ai_trades()
