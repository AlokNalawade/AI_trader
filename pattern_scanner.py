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
        response = requests.post(WP_URL, json=data, auth=(WP_USERNAME, WP_APP_PASSWORD), verify=False)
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

def main():
    console.print("[cyan]Starting Intraday Technical Analysis Scanner (15m Timeframe)...[/cyan]")
    tickers = load_tickers('my_tickers.txt')
    if not tickers:
        return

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
                body {{ background-color: #111111; color: #ffffff; font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; margin: 0; padding: 20px; }}
                h1 {{ color: #00e6e6; text-align: center; margin-bottom: 30px; font-weight: 300; letter-spacing: 2px; font-size: 1.5rem; }}
                .summary-container {{ max-width: 1000px; margin: 0 auto 40px auto; background-color: #1a1a1a; padding: 25px 35px; border-radius: 12px; box-shadow: 0 4px 20px rgba(0,0,0,0.5); border: 1px solid #333; }}
                h2 {{ color: #aaaaaa; margin-top: 0; border-bottom: 1px solid #333; padding-bottom: 12px; font-size: 1.0rem; font-weight: 400; letter-spacing: 1px; }}
                table {{ width: 100%; border-collapse: collapse; margin-top: 15px; font-size: 0.85rem; }}
                th, td {{ padding: 12px 15px; text-align: right; border-bottom: 1px solid #2a2a2a; }}
                th:first-child, td:first-child, th:nth-child(2), td:nth-child(2), th:nth-child(3), td:nth-child(3) {{ text-align: left; }}
                th {{ color: #888; font-weight: 600; text-transform: uppercase; letter-spacing: 0.5px; border-bottom: 2px solid #333; }}
                tr:hover {{ background-color: #252525; }}
                .action-buy {{ color: #00ff00; font-weight: bold; background-color: rgba(0, 255, 0, 0.1); padding: 4px 10px; border-radius: 4px; }}
                .action-short {{ color: #ff0000; font-weight: bold; background-color: rgba(255, 0, 0, 0.1); padding: 4px 10px; border-radius: 4px; }}
                .charts-container {{ margin-top: 20px; display: flex; justify-content: center; }}
            </style>
            <h1>TECHNICAL ANALYSIS PATTERN SCANNER</h1>
            <div class="summary-container">
                <h2>Active Trade Setups</h2>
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
            pattern_style = "color: #ffcc00; font-weight: bold; letter-spacing: 0.5px;" if is_gold else "color: #555;"
            pattern_disp = f"⭐ {d['pattern'].upper()} ⭐" if is_gold else d['pattern']
            ticker_style = "font-weight: bold; font-size: 0.95em; color: #fff;" if is_gold else "font-weight: bold; font-size: 0.95em; color: #555;"
            
            wp_content += f"""
                        <tr style="opacity: {'1.0' if is_gold else '0.4'};">
                            <td style="color: #888;">{time_str}</td>
                            <td style="{ticker_style}">{d['ticker']}</td>
                            <td style="{pattern_style}">{pattern_disp}</td>
                            <td><span class="{action_class}">{d['action']}</span></td>
                            <td style="color: #ccc;">${current_price:.2f}</td>
                            <td style="color: #00e6e6; font-weight: bold;">${d['entry']:.2f}</td>
                            <td style="color: #00ff00; font-weight: bold;">${d['tp']:.2f}</td>
                            <td style="color: #ff4444; font-weight: bold;">${d['sl']:.2f}</td>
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
        webbrowser.open('file://' + html_file)
        
        publish_to_wordpress(wp_content)
        save_active_patterns_to_db(chart_data)
        
    else:
        console.print("[yellow]No patterns detected in the current 15m timeframe for your watchlist.[/yellow]")
    console.print("[cyan]Scan complete.[/cyan]")

if __name__ == "__main__":
    main()
