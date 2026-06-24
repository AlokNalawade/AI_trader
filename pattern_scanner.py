import yfinance as yf
import pandas as pd
import numpy as np
from scipy.signal import argrelextrema
from rich.console import Console
from rich.table import Table
import warnings
import math
import sys
import sqlite3
import datetime

# Force UTF-8 encoding for standard output on Windows
if sys.platform == 'win32':
    sys.stdout.reconfigure(encoding='utf-8')

import plotly.graph_objects as go
from plotly.subplots import make_subplots
import webbrowser
import os
import signal

def global_timeout(signum, frame):
    raise SystemExit("CRITICAL: Script exceeded maximum runtime limit (50 mins). Force killing to prevent zombie processes.")
signal.signal(signal.SIGALRM, global_timeout)
signal.alarm(3000)

warnings.filterwarnings("ignore")

def publish_to_wordpress(html_content):
    """Publishes the HTML fragment directly to a WordPress page via REST API."""
    import requests
    import urllib3
    from rich.console import Console
    console = Console()
    
    WP_URL = 'https://quarx.ca/index.php?rest_route=/wp/v2/pages/572'
    WP_USERNAME = 'REDACTED_WP_USER'
    WP_APP_PASSWORD = 'REDACTED_WP_APP_PASSWORD'
    console.print('[cyan]Publishing dashboard to WordPress (quarx.ca)...[/cyan]')
    
    wp_block_content = f'<!-- wp:html -->\n{html_content}\n<!-- /wp:html -->'
    data = {'content': wp_block_content}
    
    try:
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        response = requests.post(WP_URL, json=data, auth=(WP_USERNAME, WP_APP_PASSWORD), verify=False, timeout=30)
        response.raise_for_status()
        console.print(f'[bold green]Successfully updated WordPress page! (https://quarx.ca/?page_id=572)[/bold green]')
    except Exception as e:
        response_text = getattr(response, 'text', '') if 'response' in locals() else 'No response object'
        console.print(f'[bold red]Error publishing to WordPress: {e}\nResponse body: {response_text}[/bold red]')

console = Console()

def save_active_patterns_to_db(chart_data):
    """Saves newly detected patterns into the database with OPEN status."""
    if not chart_data:
        return
        
    db_name = "trading_log.db"
    conn = sqlite3.connect(db_name)
    cursor = conn.cursor()
    
    # Create table if it doesn't exist
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS live_pattern_results (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            scan_time TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            ticker TEXT,
            pattern TEXT,
            action TEXT,
            entry_time TIMESTAMP,
            entry_price REAL,
            tp REAL,
            sl REAL,
            exit_time TIMESTAMP,
            exit_price REAL,
            outcome TEXT,
            profit_pct REAL,
            status TEXT
        )
    ''')
    
    new_count = 0
    for d in chart_data:
        ticker = d['ticker']
        pattern = d['pattern']
        action = d['action']
        entry = d['entry']
        tp = d['tp']
        sl = d['sl']
        
        # Get the actual timestamp from the 15m data index for the last bar
        entry_time = d['data'].index[-1].strftime('%Y-%m-%d %H:%M:%S')
        
        # Check if already exists to prevent duplicates in the same 15m window
        cursor.execute('''
            SELECT id FROM live_pattern_results 
            WHERE ticker = ? AND pattern = ? AND entry_time = ?
        ''', (ticker, pattern, entry_time))
        
        if not cursor.fetchone():
            cursor.execute('''
                INSERT INTO live_pattern_results 
                (ticker, pattern, action, entry_time, entry_price, tp, sl, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'OPEN')
            ''', (ticker, pattern, action, entry_time, entry, tp, sl))
            new_count += 1
            
    conn.commit()
    conn.close()
    if new_count > 0:
        console.print(f"[bold green]Saved {new_count} new active patterns to database![/bold green]")

def get_pattern_shape(pattern):
    """Returns a simple ASCII shape representing the pattern."""
    shapes = {
        "Double Top": "[red]  /\\/\\  [/red]",
        "Double Bottom": "[green]  \\/\\/  [/green]",
        "Head & Shoulders": "[red] /\\^/\\ [/red]",
        "Inverted H&S": "[green] \\/v\\/ [/green]",
        "Bullish Flag/Pennant": "[green]  /|>>  [/green]",
        "Bearish Flag/Pennant": "[red]  \\|>>  [/red]",
        "Ascending Triangle": "[green] _/| [/green]",
        "Descending Triangle": "[red] \\_ [/red]",
        "Triple Top": "[red] /\\/\\/\\ [/red]",
        "Triple Bottom": "[green] \\/\\/\\/ [/green]"
    }
    return shapes.get(pattern, "   --   ")

def load_tickers(filename):
    try:
        with open(filename, 'r') as f:
            return [line.strip() for line in f if line.strip() and not line.startswith('#')]
    except FileNotFoundError:
        console.print(f"[red]Error: {filename} not found.[/red]")
        return []

def find_extrema(df, order=5):
    # Smooth data slightly to avoid false peaks from 15m noise
    close = df['Close'].rolling(window=3).mean().fillna(df['Close'])
    peaks = argrelextrema(close.values, np.greater_equal, order=order)[0]
    valleys = argrelextrema(close.values, np.less_equal, order=order)[0]
    return peaks, valleys

def detect_patterns(df, peaks_idx, valleys_idx, current_price):
    """Detect patterns and only return those with expected profit > 2%.
    Returns a tuple (pattern, action, entry, tp, sl, shape_indices) or None.
    """
    # Helper to calculate expected profit percentage based on action
    def _expected_profit_pct(entry, tp, action):
        if action == "Buy":
            return ((tp - entry) / entry) * 100
        else:  # Short
            return ((entry - tp) / entry) * 100

    if len(peaks_idx) < 3 or len(valleys_idx) < 3:
        return None
    
    # Get recent peaks and valleys
    p = df['Close'].iloc[peaks_idx].values
    v = df['Close'].iloc[valleys_idx].values
    
    # Tolerances
    price_tol = 0.015 # 1.5% tolerance for equality
    
    # -- Double Top --
    p1 = p[-2]
    p2 = p[-1]
    v_between = [val for val in valleys_idx if val > peaks_idx[-2] and val < peaks_idx[-1]]
    if abs(p1 - p2) / p1 < price_tol and len(v_between) > 0:
        valley_price = df['Close'].iloc[v_between[0]]
        # We want current price to be near the valley (breakout)
        if current_price <= valley_price * 1.005 and current_price >= valley_price * 0.995:
            entry = valley_price
            sl = max(p1, p2) * 1.005 # slightly above peaks
            tp = entry - (max(p1, p2) - valley_price)
            if tp > 0:
                idx_start = max(0, peaks_idx[-2] - 5)
                shape_indices = [idx_start, peaks_idx[-2], v_between[0], peaks_idx[-1], len(df)-1]
                return "Double Top", "Short", entry, tp, sl, shape_indices

    # -- Double Bottom --
    v1 = v[-2]
    v2 = v[-1]
    p_between = [pk for pk in peaks_idx if pk > valleys_idx[-2] and pk < valleys_idx[-1]]
    if abs(v1 - v2) / v1 < price_tol and len(p_between) > 0:
        peak_price = df['Close'].iloc[p_between[0]]
        if current_price >= peak_price * 0.995 and current_price <= peak_price * 1.005:
            entry = peak_price
            sl = min(v1, v2) * 0.995 # slightly below valleys
            tp = entry + (peak_price - min(v1, v2))
            idx_start = max(0, valleys_idx[-2] - 5)
            shape_indices = [idx_start, valleys_idx[-2], p_between[0], valleys_idx[-1], len(df)-1]
            return "Double Bottom", "Buy", entry, tp, sl, shape_indices

    # -- Head and Shoulders --
    if len(p) >= 3 and len(v) >= 2:
        ls = p[-3]
        head = p[-2]
        rs = p[-1]
        if head > ls and head > rs and abs(ls - rs) / ls < price_tol:
            v_between1 = [val for val in valleys_idx if val > peaks_idx[-3] and val < peaks_idx[-2]]
            v_between2 = [val for val in valleys_idx if val > peaks_idx[-2] and val < peaks_idx[-1]]
            if len(v_between1) > 0 and len(v_between2) > 0:
                neckline = (df['Close'].iloc[v_between1[0]] + df['Close'].iloc[v_between2[0]]) / 2
                if current_price <= neckline * 1.005 and current_price >= neckline * 0.995:
                    entry = neckline
                    sl = rs * 1.005
                    tp = entry - (head - neckline)
                    if tp > 0:
                        idx_start = max(0, peaks_idx[-3] - 5)
                        shape_indices = [idx_start, peaks_idx[-3], v_between1[0], peaks_idx[-2], v_between2[0], peaks_idx[-1], len(df)-1]
                        return "Head & Shoulders", "Short", entry, tp, sl, shape_indices

    # -- Inverted Head & Shoulders --
    if len(v) >= 3 and len(p) >= 2:
        ls = v[-3]
        head = v[-2]
        rs = v[-1]
        if head < ls and head < rs and abs(ls - rs) / ls < price_tol:
            p_between1 = [pk for pk in peaks_idx if pk > valleys_idx[-3] and pk < valleys_idx[-2]]
            p_between2 = [pk for pk in peaks_idx if pk > valleys_idx[-2] and pk < valleys_idx[-1]]
            if len(p_between1) > 0 and len(p_between2) > 0:
                neckline = (df['Close'].iloc[p_between1[0]] + df['Close'].iloc[p_between2[0]]) / 2
                if current_price >= neckline * 0.995 and current_price <= neckline * 1.005:
                    entry = neckline
                    sl = rs * 0.995
                    tp = entry + (neckline - head)
                    idx_start = max(0, valleys_idx[-3] - 5)
                    shape_indices = [idx_start, valleys_idx[-3], p_between1[0], valleys_idx[-2], p_between2[0], valleys_idx[-1], len(df)-1]
                    return "Inverted H&S", "Buy", entry, tp, sl, shape_indices

    # -- Triple Top --
    if len(p) >= 3 and len(v) >= 2:
        p1, p2, p3 = p[-3], p[-2], p[-1]
        if abs(p1 - p2) / p1 < price_tol and abs(p2 - p3) / p2 < price_tol:
            v_between1 = [val for val in valleys_idx if val > peaks_idx[-3] and val < peaks_idx[-2]]
            v_between2 = [val for val in valleys_idx if val > peaks_idx[-2] and val < peaks_idx[-1]]
            if len(v_between1) > 0 and len(v_between2) > 0:
                valley_price = min(df['Close'].iloc[v_between1[0]], df['Close'].iloc[v_between2[0]])
                if current_price <= valley_price * 1.005 and current_price >= valley_price * 0.995:
                    entry = valley_price
                    sl = max(p1, p2, p3) * 1.005
                    tp = entry - (max(p1, p2, p3) - valley_price)
                    if tp > 0:
                        idx_start = max(0, peaks_idx[-3] - 5)
                        shape_indices = [idx_start, peaks_idx[-3], v_between1[0], peaks_idx[-2], v_between2[0], peaks_idx[-1], len(df)-1]
                        return "Triple Top", "Short", entry, tp, sl, shape_indices

    # -- Triple Bottom --
    if len(v) >= 3 and len(p) >= 2:
        v1, v2, v3 = v[-3], v[-2], v[-1]
        if abs(v1 - v2) / v1 < price_tol and abs(v2 - v3) / v2 < price_tol:
            p_between1 = [pk for pk in peaks_idx if pk > valleys_idx[-3] and pk < valleys_idx[-2]]
            p_between2 = [pk for pk in peaks_idx if pk > valleys_idx[-2] and pk < valleys_idx[-1]]
            if len(p_between1) > 0 and len(p_between2) > 0:
                peak_price = max(df['Close'].iloc[p_between1[0]], df['Close'].iloc[p_between2[0]])
                if current_price >= peak_price * 0.995 and current_price <= peak_price * 1.005:
                    entry = peak_price
                    sl = min(v1, v2, v3) * 0.995
                    tp = entry + (peak_price - min(v1, v2, v3))
                    idx_start = max(0, valleys_idx[-3] - 5)
                    shape_indices = [idx_start, valleys_idx[-3], p_between1[0], valleys_idx[-2], p_between2[0], valleys_idx[-1], len(df)-1]
                    return "Triple Bottom", "Buy", entry, tp, sl, shape_indices

    # -- Ascending Triangle --
    if len(p) >= 2 and len(v) >= 2:
        p1, p2 = p[-2], p[-1]
        v1, v2 = v[-2], v[-1]
        if abs(p1 - p2) / p1 < price_tol and v2 > v1 * 1.002: # Flat top, rising bottom
            p_between = [pk for pk in peaks_idx if pk > valleys_idx[-2] and pk < valleys_idx[-1]]
            if len(p_between) > 0:
                res_price = max(p1, p2)
                if current_price >= res_price * 0.995 and current_price <= res_price * 1.005:
                    entry = res_price
                    sl = v2 * 0.995
                    tp = entry + (res_price - v1)
                    idx_start = max(0, valleys_idx[-2] - 5)
                    shape_indices = [idx_start, valleys_idx[-2], p_between[0], valleys_idx[-1], peaks_idx[-1], len(df)-1]
                    return "Ascending Triangle", "Buy", entry, tp, sl, shape_indices

    # -- Descending Triangle --
    if len(v) >= 2 and len(p) >= 2:
        v1, v2 = v[-2], v[-1]
        p1, p2 = p[-2], p[-1]
        if abs(v1 - v2) / v1 < price_tol and p2 < p1 * 0.998: # Flat bottom, falling top
            v_between = [val for val in valleys_idx if val > peaks_idx[-2] and val < peaks_idx[-1]]
            if len(v_between) > 0:
                sup_price = min(v1, v2)
                if current_price <= sup_price * 1.005 and current_price >= sup_price * 0.995:
                    entry = sup_price
                    sl = p2 * 1.005
                    tp = entry - (p1 - sup_price)
                    if tp > 0:
                        idx_start = max(0, peaks_idx[-2] - 5)
                        shape_indices = [idx_start, peaks_idx[-2], v_between[0], peaks_idx[-1], valleys_idx[-1], len(df)-1]
                        return "Descending Triangle", "Short", entry, tp, sl, shape_indices

    # -- Pennant/Flag --
    recent_df = df.iloc[-30:] # Look at last 30 periods (7.5 hours)
    if len(recent_df) >= 20:
        start_price = recent_df['Close'].iloc[0]
        max_price = recent_df['Close'].max()
        min_price = recent_df['Close'].min()
        
        # Bullish Flag/Pennant
        if max_price > start_price * 1.025: # 2.5% up move (pole)
            max_idx = recent_df['Close'].argmax()
            if max_idx < len(recent_df) - 5: # Consolidation for at least 5 periods
                consolidation = recent_df['Close'].iloc[max_idx:]
                if consolidation.max() <= max_price and consolidation.min() >= start_price:
                    if current_price >= consolidation.max() * 0.995 and current_price <= consolidation.max() * 1.005:
                        entry = consolidation.max()
                        sl = consolidation.min() * 0.995
                        tp = entry + (max_price - start_price)
                        idx_start = df.index.get_loc(recent_df.index[0])
                        idx_max = df.index.get_loc(recent_df.index[max_idx])
                        shape_indices = [idx_start, idx_max, len(df)-1]
                        return "Bullish Flag/Pennant", "Buy", entry, tp, sl, shape_indices
                        
        # Bearish Flag/Pennant
        if min_price < start_price * 0.975: # 2.5% down move
            min_idx = recent_df['Close'].argmin()
            if min_idx < len(recent_df) - 5:
                consolidation = recent_df['Close'].iloc[min_idx:]
                if consolidation.min() >= min_price and consolidation.max() <= start_price:
                    if current_price <= consolidation.min() * 1.005 and current_price >= consolidation.min() * 0.995:
                        entry = consolidation.min()
                        sl = consolidation.max() * 1.005
                        tp = entry - (start_price - min_price)
                        if tp > 0:
                            idx_start = df.index.get_loc(recent_df.index[0])
                            idx_min = df.index.get_loc(recent_df.index[min_idx])
                            shape_indices = [idx_start, idx_min, len(df)-1]
                            return "Bearish Flag/Pennant", "Short", entry, tp, sl, shape_indices

    return None

def check_macro_trend_confluence(ticker_symbol, action):
    """
    Checks if the intraday action matches the macro (daily) trend.
    Returns True if aligned, False otherwise.
    """
    try:
        tk = yf.Ticker(ticker_symbol)
        df_daily = tk.history(period="1y")
        if df_daily.empty or len(df_daily) < 200:
            return True
            
        close = df_daily['Close']
        sma_50 = close.rolling(window=50).mean().iloc[-1]
        sma_200 = close.rolling(window=200).mean().iloc[-1]
        last_close = close.iloc[-1]
        
        if action.lower() == "buy":
            return last_close > sma_50 and sma_50 > sma_200
        elif action.lower() in ["short", "sell"]:
            return last_close < sma_50 and sma_50 < sma_200
            
    except Exception:
        pass
    return True

def interactive_checkbox_selector(options, title="Select Options", default_select_all=False):
    import sys
    
    # Safe fallback if not a TTY or on Windows
    if sys.platform == 'win32' or not sys.stdin.isatty():
        print(f"\n--- {title} ---")
        for idx, opt in enumerate(options):
            print(f"{idx + 1}. {opt}")
        print("Enter comma-separated numbers (e.g. 1,3,4) to select, or press Enter for all:")
        try:
            inp = input("> ").strip()
            if not inp:
                return options if default_select_all else []
            indices = [int(i.strip()) - 1 for i in inp.split(",") if i.strip().isdigit()]
            return [options[i] for i in indices if 0 <= i < len(options)]
        except Exception:
            return options if default_select_all else []

    try:
        import tty
        import termios
    except ImportError:
        # Fallback if tty/termios aren't available
        print(f"\n--- {title} ---")
        for idx, opt in enumerate(options):
            print(f"{idx + 1}. {opt}")
        print("Enter comma-separated numbers (e.g. 1,3,4) to select, or press Enter for all:")
        try:
            inp = input("> ").strip()
            if not inp:
                return options if default_select_all else []
            indices = [int(i.strip()) - 1 for i in inp.split(",") if i.strip().isdigit()]
            return [options[i] for i in indices if 0 <= i < len(options)]
        except Exception:
            return options if default_select_all else []

    selected = [default_select_all] * len(options)
    cursor = 0
    num_options = len(options)
    
    fd = sys.stdin.fileno()
    old_settings = termios.tcgetattr(fd)
    
    # Hide cursor
    sys.stdout.write("\033[?25l")
    sys.stdout.flush()
    
    print(f"\n\033[1;36m=== {title} ===\033[0m")
    print("Use [Up/Down] arrows, [Space] to toggle, [a] to select all, [n] to clear all, [Enter] to confirm.")
    for idx, opt in enumerate(options):
        marker = "[*]" if selected[idx] else "[ ]"
        if idx == cursor:
            print(f"\033[1;33m> {marker} {opt}\033[0m")
        else:
            print(f"  {marker} {opt}")
            
    try:
        while True:
            tty.setraw(fd)
            ch = sys.stdin.read(1)
            if ch == '\x1b': 
                ch2 = sys.stdin.read(1)
                ch3 = sys.stdin.read(1)
                if ch2 == '[':
                    if ch3 == 'A': 
                        key = 'up'
                    elif ch3 == 'B': 
                        key = 'down'
                    else:
                        key = None
                else:
                    key = None
            elif ch == ' ':
                key = 'space'
            elif ch == '\r' or ch == '\n':
                key = 'enter'
            elif ch.lower() == 'a':
                key = 'all'
            elif ch.lower() == 'n':
                key = 'none'
            else:
                key = None
                
            termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)
            
            if key == 'up':
                cursor = (cursor - 1) % num_options
            elif key == 'down':
                cursor = (cursor + 1) % num_options
            elif key == 'space':
                selected[cursor] = not selected[cursor]
            elif key == 'all':
                selected = [True] * num_options
            elif key == 'none':
                selected = [False] * num_options
            elif key == 'enter':
                break
                
            sys.stdout.write(f"\033[{num_options}A")
            for idx, opt in enumerate(options):
                sys.stdout.write("\033[2K")
                marker = "[*]" if selected[idx] else "[ ]"
                if idx == cursor:
                    print(f"\033[1;33m> {marker} {opt}\033[0m")
                else:
                    print(f"  {marker} {opt}")
                    
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)
        sys.stdout.write("\033[?25h")
        sys.stdout.flush()
        
    return [options[i] for i in range(num_options) if selected[i]]

def main():
    global console
    import argparse
    parser = argparse.ArgumentParser(description="Intraday Technical Analysis Pattern Scanner (15m)")
    parser.add_argument("--interactive", "-i", action="store_true", help="Interactively select tickers and patterns via checkbox")
    parser.add_argument("--select", "-s", action="store_true", help="Interactively select tickers and patterns via checkbox")
    parser.add_argument("--tickers", "-t", nargs="+", help="Explicit list of tickers to scan")
    parser.add_argument("--patterns", "-p", nargs="+", help="Explicit list of pattern names to detect")
    parser.add_argument("--publish", action="store_true", help="Force publish results to WordPress and DB even for custom/interactive scans")
    parser.add_argument("--no-open", action="store_true", help="Do not open the generated HTML in browser")
    parser.add_argument("--json", action="store_true", help="Output results in JSON format to stdout")
    args = parser.parse_args()

    if args.json:
        console = Console(stderr=True)

    # Determine tickers to scan
    watchlist_tickers = load_tickers('/Users/alok/Documents/GitHub/AI_trader/my_tickers.txt')
    
    if args.tickers:
        tickers = [t.upper() for t in args.tickers]
    elif args.interactive or args.select:
        if not watchlist_tickers:
            console.print("[red]No tickers loaded from my_tickers.txt for interactive selection.[/red]")
            return
        tickers = interactive_checkbox_selector(watchlist_tickers, "Select Tickers to Scan", default_select_all=True)
        if not tickers:
            console.print("[yellow]No tickers selected. Exiting.[/yellow]")
            return
    else:
        tickers = watchlist_tickers

    if not tickers:
        console.print("[red]No tickers to scan. Exiting.[/red]")
        return

    # Determine patterns to detect
    available_patterns = [
        "Double Top",
        "Double Bottom",
        "Head & Shoulders",
        "Inverted H&S",
        "Triple Top",
        "Triple Bottom",
        "Ascending Triangle",
        "Descending Triangle",
        "Bullish Flag/Pennant",
        "Bearish Flag/Pennant"
    ]
    
    if args.patterns:
        selected_patterns = [p.lower() for p in args.patterns]
    elif args.interactive or args.select:
        selected_patterns_raw = interactive_checkbox_selector(available_patterns, "Select Patterns to Detect", default_select_all=True)
        if not selected_patterns_raw:
            console.print("[yellow]No patterns selected. Exiting.[/yellow]")
            return
        selected_patterns = [p.lower() for p in selected_patterns_raw]
    else:
        selected_patterns = None  # Scan all

    console.print(f"[cyan]Starting Intraday Technical Analysis Scanner (15m Timeframe)...[/cyan]")
    if selected_patterns:
        pattern_mapping = {p.lower(): p for p in available_patterns}
        selected_patterns_display = [pattern_mapping.get(p, p) for p in selected_patterns]
        console.print(f"[dim]Filtering for patterns: {', '.join(selected_patterns_display)}[/dim]")

    table = Table(title="15-Minute Pattern Scanner Results", show_header=True, header_style="bold magenta")
    table.add_column("Time", style="dim", width=16)
    table.add_column("Ticker", style="bold", width=8)
    table.add_column("Pattern", width=22)
    table.add_column("Shape", justify="center")
    table.add_column("Action", justify="center")
    table.add_column("Current Price", justify="right")
    table.add_column("Entry", justify="right", style="cyan")
    table.add_column("Take Profit (TP)", justify="right", style="green")
    table.add_column("Stop Loss (SL)", justify="right", style="red")

    chart_data = []
    count = 0

    with console.status("[bold green]Scanning tickers...") as status:
        for ticker in tickers:
            try:
                # Fetch 10 days of 15m data
                data = yf.download(ticker, period="10d", interval="15m", progress=False)
                if data.empty or len(data) < 50:
                    continue

                if data.index.tz is None:
                    data.index = data.index.tz_localize('UTC')
                data.index = data.index.tz_convert('America/New_York')
                
                # Squeeze the dataframe to avoid issues with multi-index columns from yfinance latest updates
                if isinstance(data.columns, pd.MultiIndex):
                    data.columns = data.columns.droplevel(1)
                
                # Check for NaN and forward fill
                data.ffill(inplace=True)
                
                current_price = data['Close'].iloc[-1]
                current_time = data.index[-1].strftime('%Y-%m-%d %H:%M')
                
                # Find extrema
                peaks, valleys = find_extrema(data, order=4)
                
                # Detect patterns
                result = detect_patterns(data, peaks, valleys, current_price)
                
                if result:
                    pattern, action, entry, tp, sl, shape_indices = result
                    
                    # Filter by selected patterns if specified
                    if selected_patterns and pattern.lower() not in selected_patterns:
                        continue

                    # Check macro trend confluence (50/200 SMA)
                    if not check_macro_trend_confluence(ticker, action):
                        console.print(f"[dim yellow]Skipping {ticker} {pattern} ({action}) - Trend Confluence Mismatch[/dim yellow]")
                        continue
                        
                    # Calculate expected profit percentage
                    if action == "Buy":
                        expected_profit = ((tp - entry) / entry) * 100
                    else:
                        expected_profit = ((entry - tp) / entry) * 100
                    # Only consider patterns with expected profit > 2%
                    if expected_profit <= 2:
                        continue
                    action_color = "green" if action == "Buy" else "red"

                    # Get ASCII shape
                    shape = get_pattern_shape(pattern)

                    is_gold = pattern in ["Double Top", "Double Bottom", "Triple Top", "Triple Bottom"]
                    pattern_disp = f"[bold yellow]⭐ {pattern} ⭐[/]" if is_gold else f"[dim]{pattern}[/dim]"

                    table.add_row(
                        current_time,
                        ticker,
                        pattern_disp,
                        shape if is_gold else f"[dim]{shape}[/]",
                        f"[{action_color}]{action}[/{action_color}]" if is_gold else f"[dim {action_color}]{action}[/]",
                        f"${current_price:.2f}",
                        f"${entry:.2f}",
                        f"${tp:.2f}",
                        f"${sl:.2f}"
                    )
                    count += 1
                    chart_data.append({
                        'ticker': ticker,
                        'data': data,
                        'pattern': pattern,
                        'shape_indices': shape_indices,
                        'action': action,
                        'entry': entry,
                        'tp': tp,
                        'sl': sl
                    })

            except Exception as e:
                pass

    if count > 0:
        if args.json:
            import json
            output_results = []
            for d in chart_data:
                current_price = float(d['data']['Close'].iloc[-1])
                output_results.append({
                    "ticker": d['ticker'],
                    "pattern": d['pattern'],
                    "action": d['action'],
                    "current_price": current_price,
                    "entry": float(d['entry']),
                    "tp": float(d['tp']),
                    "sl": float(d['sl']),
                    "time": d['data'].index[-1].strftime('%Y-%m-%d %H:%M')
                })
            print(json.dumps({"success": True, "results": output_results}))
            return

        console.print(table)
        console.print("[cyan]Generating interactive browser charts...[/cyan]")
        
        # Build Plotly Subplots
        num_charts = len(chart_data)
        cols = 1
        chart_rows = num_charts
        
        # Plotly vertical_spacing is a fraction of the total height. 
        # To get a fixed 60px gap between charts, divide 60 by the total height.
        total_height = 600 * chart_rows
        v_spacing = 60 / total_height if chart_rows > 1 else 0
        
        fig = make_subplots(
            rows=chart_rows, 
            cols=cols, 
            subplot_titles=[f"{d['ticker']} - {d['pattern']}" for d in chart_data], 
            vertical_spacing=v_spacing
        )
        
        for i, d in enumerate(chart_data):
            row = i + 1
            col = 1
            df = d['data']
            # Candlestick chart
            fig.add_trace(go.Candlestick(x=df.index, open=df['Open'], high=df['High'], low=df['Low'], close=df['Close'], name=f"{d['ticker']} Price"), row=row, col=col)
            
            # Shape Overlay Line
            shape_x = df.index[d['shape_indices']]
            shape_y = df['Close'].iloc[d['shape_indices']]
            line_color = "#00ff00" if d['action'] == "Buy" else "#ff0000"
            
            fig.add_trace(go.Scatter(x=shape_x, y=shape_y, mode='lines+markers', line=dict(color=line_color, width=3), marker=dict(size=6), name=f"{d['pattern']}"), row=row, col=col)
            
            # Add Entry, TP, and SL lines with staggered horizontal shifts on the right side
            base_kwargs = dict(font_size=9, font_color="white", bordercolor="gray", borderwidth=1, borderpad=3, bgcolor="rgba(0,0,0,0.85)")
            fig.add_hline(y=d['entry'], line_dash="dash", line_color="cyan", annotation_text=f"Entry: ${d['entry']:.2f}", annotation_position="right", annotation=dict(**base_kwargs, xshift=10), row=row, col=col)
            fig.add_hline(y=d['tp'], line_dash="dash", line_color="#00ff00", annotation_text=f"TP: ${d['tp']:.2f}", annotation_position="right", annotation=dict(**base_kwargs, xshift=90), row=row, col=col)
            fig.add_hline(y=d['sl'], line_dash="dash", line_color="#ff0000", annotation_text=f"SL: ${d['sl']:.2f}", annotation_position="right", annotation=dict(**base_kwargs, xshift=170), row=row, col=col)
            
            fig.update_xaxes(rangeslider_visible=False, row=row, col=col)

        fig.update_layout(height=total_height, template="plotly_dark", showlegend=False, margin=dict(t=60, b=40, l=40, r=250))
        charts_div = fig.to_html(full_html=False, include_plotlyjs='cdn')
        
        wp_content = f"""
            <style>
                body {{ background-color: #111111 !important; color: #ffffff !important; font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif !important; margin: 0; padding: 20px; }}
                h1.scanner-title {{ color: #00e6e6 !important; text-align: center !important; margin-bottom: 30px !important; font-weight: 300 !important; letter-spacing: 2px !important; font-size: 1.5rem !important; }}
                .summary-container {{ max-width: 1000px; margin: 0 auto 40px auto; background-color: #1a1a1a; padding: 25px 35px; border-radius: 12px; box-shadow: 0 4px 20px rgba(0,0,0,0.5); border: 1px solid #333; }}
                h2.scanner-section {{ color: #aaaaaa !important; margin-top: 0 !important; border-bottom: 1px solid #333 !important; padding-bottom: 12px !important; font-size: 1.0rem !important; font-weight: 400 !important; letter-spacing: 1px !important; }}
                table {{ width: 100%; border-collapse: collapse; margin-top: 15px; font-size: 0.85rem; }}
                th, td {{ padding: 12px 15px; text-align: right; border-bottom: 1px solid #2a2a2a; }}
                th:first-child, td:first-child, th:nth-child(2), td:nth-child(2), th:nth-child(3), td:nth-child(3) {{ text-align: left; }}
                th {{ color: #888; font-weight: 600; text-transform: uppercase; letter-spacing: 0.5px; border-bottom: 2px solid #333; }}
                tr:hover {{ background-color: #252525; }}
                .action-buy {{ color: #00ff00 !important; font-weight: bold; background-color: rgba(0, 255, 0, 0.1); padding: 4px 10px; border-radius: 4px; }}
                .action-short {{ color: #ff0000 !important; font-weight: bold; background-color: rgba(255, 0, 0, 0.1); padding: 4px 10px; border-radius: 4px; }}
                .charts-container {{ margin-top: 20px; display: flex; justify-content: center; }}
            </style>
            <h1 class="scanner-title" style="color: #00e6e6 !important;">TECHNICAL ANALYSIS PATTERN SCANNER</h1>
            <div class="summary-container">
                <h2 class="scanner-section" style="color: #aaaaaa !important;">Active Trade Setups</h2>
                <table>
                    <thead>
                        <tr>
                            <th>Time</th>
                            <th>Ticker</th>
                            <th>Pattern</th>
                            <th>Action</th>
                            <th>Current Price</th>
                            <th>Entry Price</th>
                            <th>Take Profit</th>
                            <th>Stop Loss</th>
                        </tr>
                    </thead>
                    <tbody>
        """
        
        for d in chart_data:
            action_class = 'action-buy' if d['action'] == 'Buy' else 'action-short'
            current_price = d['data']['Close'].iloc[-1]
            time_str = d['data'].index[-1].strftime('%Y-%m-%d %H:%M')
            
            is_gold = d['pattern'] in ["Double Top", "Double Bottom", "Triple Top", "Triple Bottom"]
            pattern_style = "color: #ffcc00 !important; font-weight: bold; letter-spacing: 0.5px;" if is_gold else "color: #555 !important;"
            pattern_disp = f"⭐ {d['pattern'].upper()} ⭐" if is_gold else d['pattern']
            ticker_style = "font-weight: bold; font-size: 0.95em; color: #fff !important;" if is_gold else "font-weight: bold; font-size: 0.95em; color: #555 !important;"
            
            wp_content += f"""
                        <tr style="opacity: {'1.0' if is_gold else '0.4'};">
                            <td style="color: #888;">{time_str}</td>
                            <td style="{ticker_style}">{d['ticker']}</td>
                            <td style="{pattern_style}">{pattern_disp}</td>
                            <td><span class="{action_class}">{d['action']}</span></td>
                            <td style="color: #ccc;">${current_price:.2f}</td>
                            <td style="color: #00e6e6 !important; font-weight: bold;">${d['entry']:.2f}</td>
                            <td style="color: #00ff00 !important; font-weight: bold;">${d['tp']:.2f}</td>
                            <td style="color: #ff4444 !important; font-weight: bold;">${d['sl']:.2f}</td>
                        </tr>
            """
            
        wp_content += f"""
                    </tbody>
                </table>
            </div>
            <div class="charts-container">
                <div style="width: 100%; max-width: 1400px;">
                    {charts_div}
                </div>
            </div>
        """
        
        full_html = f"""
        <html>
        <head>
            <title>Pattern Scanner Results</title>
        </head>
        <body>
            {wp_content}
        </body>
        </html>
        """
        
        html_file = os.path.abspath("pattern_charts.html")
        with open(html_file, 'w', encoding='utf-8') as f:
            f.write(full_html)
        if not args.no_open and not args.json:
            webbrowser.open('file://' + html_file)
        
        # Determine whether to publish/save
        should_publish = True
        if args.interactive or args.select or args.tickers or args.patterns:
            should_publish = False
            if args.publish:
                should_publish = True
                
        if should_publish:
            publish_to_wordpress(wp_content)
            save_active_patterns_to_db(chart_data)
        else:
            console.print("[yellow]Skipping WordPress publish and Database logging for custom/interactive scan.[/yellow]")
        
    else:
        if args.json:
            import json
            print(json.dumps({"success": True, "results": []}))
            return

        console.print("[yellow]No patterns detected in the current 15m timeframe for your watchlist.[/yellow]")
        
        # Determine whether to publish/save
        should_publish = True
        if args.interactive or args.select or args.tickers or args.patterns:
            should_publish = False
            if args.publish:
                should_publish = True
                
        if should_publish:
            import pytz
            est_tz = pytz.timezone("US/Eastern")
            current_time = datetime.datetime.now(est_tz).strftime("%Y-%m-%d %I:%M %p EST")
            
            wp_content = f"""
            <style>
                body {{ background-color: #111111 !important; color: #ffffff !important; font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif !important; margin: 0; padding: 20px; }}
                h1.scanner-title {{ color: #00e6e6 !important; text-align: center !important; margin-bottom: 30px !important; font-weight: 300 !important; letter-spacing: 2px !important; font-size: 1.5rem !important; }}
                .summary-container {{ max-width: 1000px; margin: 50px auto; background-color: #1a1a1a; padding: 40px; border-radius: 12px; box-shadow: 0 4px 20px rgba(0,0,0,0.5); border: 1px solid #333; text-align: center; }}
                h2.scanner-subtitle {{ color: #00e6e6 !important; font-size: 1.2rem !important; font-weight: 400 !important; margin-bottom: 15px !important; }}
                p.scanner-text {{ color: #888 !important; font-size: 0.95rem !important; line-height: 1.6 !important; }}
                .status-badge {{ display: inline-block; padding: 8px 16px; background-color: rgba(0, 230, 230, 0.1); color: #00e6e6 !important; border: 1px solid rgba(0, 230, 230, 0.3); border-radius: 20px; font-size: 0.85rem; font-weight: 600; margin-bottom: 20px; }}
            </style>
            <h1 class="scanner-title" style="color: #00e6e6 !important;">TECHNICAL ANALYSIS PATTERN SCANNER</h1>
            <div class="summary-container">
                <div class="status-badge" style="color: #00e6e6 !important;">Scan Complete</div>
                <h2 class="scanner-subtitle" style="color: #00e6e6 !important;">No Active Patterns Detected</h2>
                <p class="scanner-text" style="color: #888 !important;">All tickers in the watchlist were scanned on the 15-minute timeframe. Currently, no chart patterns (Double Tops, Head & Shoulders, Triangles, Flags, etc.) meet the entry criteria or the 2% minimum expected profit margin.</p>
                <p class="scanner-text" style="margin-top: 25px; font-size: 0.8rem; color: #555 !important;">Last Scanned: {current_time}</p>
            </div>
            """
            publish_to_wordpress(wp_content)
        
    console.print("[cyan]Scan complete.[/cyan]")

if __name__ == "__main__":
    main()
