import sqlite3
import pandas as pd
import yfinance as yf
from rich.console import Console
from rich.table import Table
import datetime
import sys

# Force UTF-8 encoding for standard output on Windows
if sys.platform == 'win32':
    sys.stdout.reconfigure(encoding='utf-8')

console = Console()
import signal

def global_timeout(signum, frame):
    raise SystemExit("CRITICAL: Script exceeded maximum runtime limit (25 mins). Force killing to prevent zombie processes.")
signal.signal(signal.SIGALRM, global_timeout)
signal.alarm(1500)

# Publishing function (same as in pattern_scanner)
def publish_to_wordpress(html_content):
    """Publishes the HTML fragment directly to a WordPress page via REST API."""
    import requests
    import urllib3
    console = Console()
    WP_URL = 'https://quarx.ca/index.php?rest_route=/wp/v2/pages/572'
    WP_USERNAME = 'REDACTED_WP_USER'
    WP_APP_PASSWORD = 'REDACTED_WP_APP_PASSWORD'
    console.print('[cyan]Publishing backtest results to WordPress (quarx.ca)...[/cyan]')
    wp_block_content = f'<!-- wp:html -->\n{html_content}\n<!-- /wp:html -->'
    data = {'content': wp_block_content}
    try:
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        response = requests.post(WP_URL, json=data, auth=(WP_USERNAME, WP_APP_PASSWORD), verify=False, timeout=30)
        response.raise_for_status()
        console.print('[bold green]Successfully updated WordPress page![/bold green]')
    except Exception as e:
        response_text = getattr(response, 'text', '') if 'response' in locals() else 'No response object'
        console.print(f'[bold red]Error publishing to WordPress: {e}\nResponse body: {response_text}[/bold red]')
DB_NAME = "trading_log.db"

def evaluate_open_patterns():
    console.print("[cyan]Evaluating OPEN patterns from database (31-Minute Rule)...[/cyan]")
    
    conn = sqlite3.connect(DB_NAME)
    # Ensure table exists in case this runs before the scanner
    conn.execute('''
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
    
    # Query all OPEN trades
    df_open = pd.read_sql_query("SELECT * FROM live_pattern_results WHERE status = 'OPEN'", conn)
    
    if df_open.empty:
        console.print("[yellow]No OPEN patterns found in the database. Run pattern_scanner.py first![/yellow]")
        conn.close()
        return

    console.print(f"[bold green]Found {len(df_open)} OPEN patterns. Fetching market data...[/bold green]")
    
    closed_count = 0
    results_table = Table(title="Evaluated Patterns (31-Min Window)", show_header=True, header_style="bold magenta")
    results_table.add_column("Eval Time", style="dim", justify="center")
    results_table.add_column("Ticker", style="bold")
    results_table.add_column("Pattern")
    results_table.add_column("Action")
    results_table.add_column("Outcome", justify="center")
    results_table.add_column("Profit %", justify="right")
    results_table.add_column("Duration (Mins)", justify="right")

    cursor = conn.cursor()
    eval_timestamp = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    closed_data = []  # Collect closed trade info for publishing

    for _, row in df_open.iterrows():
        trade_id = row['id']
        ticker = row['ticker']
        pattern = row['pattern']
        action = row['action']
        
        # entry_time is stored as string 'YYYY-MM-DD HH:MM:SS'
        # Parse it properly
        try:
            entry_time = pd.to_datetime(row['entry_time'])
        except:
            console.print(f"[red]Error parsing entry time for {ticker} (ID: {trade_id})[/red]")
            continue
            
        # We need to make sure we compare tz-aware or tz-naive consistently
        # Yfinance returns tz-aware. If our entry_time is naive, we can make it aware
        
        entry = row['entry_price']
        tp = row['tp']
        sl = row['sl']
        
        try:
            # Download 1-minute data for the last 5 days
            df_1m = yf.download(ticker, period="5d", interval="1m", progress=False)
            if df_1m.empty:
                continue
                
            if isinstance(df_1m.columns, pd.MultiIndex):
                df_1m.columns = df_1m.columns.droplevel(1)
            df_1m.ffill(inplace=True)
            
            # Make entry_time tz-aware to match df_1m index
            if entry_time.tzinfo is None and not df_1m.empty:
                tz = df_1m.index[0].tzinfo
                entry_time = entry_time.tz_localize(tz)
                
            end_time = entry_time + datetime.timedelta(minutes=31)
            
            # Filter the 1m data for the exact 31 minute window
            trade_window = df_1m[(df_1m.index >= entry_time) & (df_1m.index <= end_time)]
            
            if trade_window.empty:
                # Either the 31 mins hasn't happened yet, or data is missing
                # If current time is past entry_time + 31 mins, it might be outside market hours
                now = pd.Timestamp.now(tz=df_1m.index[0].tzinfo)
                if now > end_time + datetime.timedelta(minutes=60): # Give it a 60 min buffer
                    console.print(f"[dim]No data found for {ticker} in the 31m window after {entry_time}. Marking as expired.[/dim]")
                    cursor.execute("UPDATE live_pattern_results SET status='EXPIRED' WHERE id=?", (trade_id,))
                continue
                
            # Simulate 31 minutes
            outcome = None
            exit_price = 0
            exit_time = None
            duration = 0
            
            for idx, bar_time in enumerate(trade_window.index):
                bar = trade_window.iloc[idx]
                high = bar['High']
                low = bar['Low']
                
                duration = int((bar_time - entry_time).total_seconds() / 60)
                
                if action == "Buy":
                    if low <= sl:
                        outcome = "Loss (SL Hit)"
                        exit_price = sl
                        exit_time = bar_time
                        break
                    elif high >= tp:
                        outcome = "Win (TP Hit)"
                        exit_price = tp
                        exit_time = bar_time
                        break
                elif action == "Short":
                    if high >= sl:
                        outcome = "Loss (SL Hit)"
                        exit_price = sl
                        exit_time = bar_time
                        break
                    elif low <= tp:
                        outcome = "Win (TP Hit)"
                        exit_price = tp
                        exit_time = bar_time
                        break
                        
            # If neither hit, wait until 31st minute.
            # But what if 31 minutes haven't fully elapsed yet?
            # We should only close it for time if we actually reached the end of the 31 minute window!
            now = pd.Timestamp.now(tz=df_1m.index[0].tzinfo)
            if outcome is None:
                if now < end_time:
                    # Still within the 31 min window and haven't hit TP/SL! Leave it OPEN.
                    continue
                else:
                    # 31 minutes elapsed, exit at the last known price in the window
                    last_bar = trade_window.iloc[-1]
                    exit_time = trade_window.index[-1]
                    exit_price = last_bar['Close']
                    duration = int((exit_time - entry_time).total_seconds() / 60)
                    
                    if action == "Buy":
                        outcome = "Win (Time)" if exit_price > entry else "Loss (Time)"
                    else:
                        outcome = "Win (Time)" if exit_price < entry else "Loss (Time)"
            
            # Calculate Profit
            if action == "Buy":
                pct_profit = ((exit_price - entry) / entry) * 100
            else:
                pct_profit = ((entry - exit_price) / entry) * 100
                
            # Update Database
            exit_time_str = exit_time.strftime('%Y-%m-%d %H:%M:%S') if exit_time else None
            cursor.execute('''
                UPDATE live_pattern_results 
                SET status='CLOSED', outcome=?, profit_pct=?, exit_time=?, exit_price=?
                WHERE id=?
            ''', (outcome, pct_profit, exit_time_str, exit_price, trade_id))
            
            closed_count += 1
            
            # Format output for table
            out_color = "green" if "Win" in outcome else "red"
            pct_color = "green" if pct_profit > 0 else "red"
            
            results_table.add_row(
                eval_timestamp,
                ticker,
                pattern,
                action,
                f"[{out_color}]{outcome}[/{out_color}]",
                f"[{pct_color}]{pct_profit:.2f}%[/{pct_color}]",
                str(duration)
            )
            # Store data for WP publishing
            closed_data.append({
                'eval_time': eval_timestamp,
                'ticker': ticker,
                'pattern': pattern,
                'action': action,
                'outcome': outcome,
                'profit_pct': pct_profit,
                'duration': duration
            })
            
        except Exception as e:
            # console.print(f"Error evaluating {ticker}: {e}")
            pass
            
    conn.commit()
    conn.close()
    
    if closed_count > 0:
        console.print(results_table)
        console.print(f"[bold cyan]Successfully evaluated and CLOSED {closed_count} patterns![/bold cyan]")
        # Generate simple HTML summary
        rows_html = ''
        for d in closed_data:
            rows_html += f"<tr><td>{d['ticker']}</td><td>{d['pattern']}</td><td>{d['action']}</td><td>{d['outcome']}</td><td>{d['profit_pct']:.2f}%</td><td>{d['duration']}</td></tr>"
        html_content = f"""
        <style>
            table {{ width: 100%; border-collapse: collapse; }}
            th, td {{ border: 1px solid #444; padding: 8px; text-align: left; }}
            th {{ background: #111; color: #fff; }}
        </style>
        <h2>Backtest 31‑Minute Results</h2>
        <table>
            <thead><tr><th>Ticker</th><th>Pattern</th><th>Action</th><th>Outcome</th><th>Profit %</th><th>Duration (min)</th></tr></thead>
            <tbody>{rows_html}</tbody>
        </table>
        """
        publish_to_wordpress(html_content)
    else:
        console.print("[yellow]No patterns have completed their 31-minute window yet. Try again later![/yellow]")

if __name__ == "__main__":
    evaluate_open_patterns()
