import yfinance as yf
import pandas as pd
from rich.console import Console
from rich.table import Table
from rich.progress import track
import concurrent.futures
import requests
import sqlite3
import datetime
import argparse
import ftplib
from io import BytesIO

console = Console()

def get_dynamic_tickers():
    """
    Fetches the list of S&P 500, S&P 400 (MidCap), and S&P 600 (SmallCap) companies 
    from Wikipedia to dynamically scan a massive portion of the US market.
    """
    console.print("Fetching S&P 1500 (Large, Mid, Small Cap) stock tickers from the internet...", style="cyan")
    urls = [
        'https://en.wikipedia.org/wiki/List_of_S%26P_500_companies',
        'https://en.wikipedia.org/wiki/List_of_S%26P_400_companies',
        'https://en.wikipedia.org/wiki/List_of_S%26P_600_companies'
    ]
    
    headers = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'}
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    
    all_market_tickers = []
    
    try:
        for url in urls:
            try:
                response = requests.get(url, headers=headers, verify=False)
                response.raise_for_status()
                tables = pd.read_html(response.text)
                df = tables[0]
                
                # Handle varying column names across different Wikipedia tables
                col_name = 'Symbol'
                if 'Ticker symbol' in df.columns: col_name = 'Ticker symbol'
                elif 'Ticker' in df.columns: col_name = 'Ticker'
                
                tickers = df[col_name].astype(str).str.replace('.', '-').tolist()
                all_market_tickers.extend(tickers)
            except Exception as e:
                console.print(f"[yellow]Could not fetch from {url}: {e}[/yellow]")
        
        # Read custom high-volatility/meme tickers from file
        additional_stocks = []
        try:
            import os
            if os.path.exists('custom_tickers.txt'):
                with open('custom_tickers.txt', 'r') as f:
                    for line in f:
                        cleaned = line.strip()
                        if cleaned and not cleaned.startswith('#'):
                            additional_stocks.append(cleaned)
        except Exception as e:
            console.print(f"[yellow]Could not read custom_tickers.txt: {e}[/yellow]")
        
        # Combine everything and remove duplicates
        combined_tickers = list(set(all_market_tickers + additional_stocks))
        return combined_tickers
        
    except Exception as e:
        console.print(f"[red]Failed to fetch tickers from internet: {e}[/red]")
        # Fallback to some highly active stocks if internet parsing completely fails
        return ["AAPL", "MSFT", "NVDA", "TSLA", "META", "AMZN", "GOOGL", "AMD", "SPY", "QQQ", "RRC"]

def get_nasdaq_tickers():
    """
    Fetches the master list of all NASDAQ, NYSE, and AMEX listed tickers via HTTP.
    WARNING: Scanning 8,000+ tickers through yfinance heavily risks temporary IP blocks.
    """
    console.print("Fetching NASDAQ/NYSE master list from HTTP server (8,000+ tickers)...", style="cyan")
    try:
        import pandas as pd
        import urllib3
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        
        # Using a reliable HTTPS source to bypass FTP corporate firewalls
        url_nasdaq = 'https://datahub.io/core/nasdaq-listings/r/nasdaq-listed-symbols.csv'
        url_nyse = 'https://datahub.io/core/nyse-other-listings/r/nyse-listed.csv'
        
        df_nasdaq = pd.read_csv(url_nasdaq)
        df_nyse = pd.read_csv(url_nyse)
        
        symbols = df_nasdaq['Symbol'].tolist() + df_nyse['ACT Symbol'].tolist()
        cleaned = [str(s).replace('.', '-') for s in symbols if isinstance(s, str) and not pd.isna(s)]
        return list(set(cleaned))
    except Exception as e:
        console.print(f"[red]HTTP fetch failed: {e}[/red]")
        return []

def detect_whale_print(contract_symbol):
    """
    Fetches intraday minute data for an options contract to determine if the volume 
    occurred in a single massive spike (Block/Sweep) or spread out (Drip).
    """
    try:
        opt_tk = yf.Ticker(contract_symbol)
        hist = opt_tk.history(period='1d', interval='1m')
        if hist.empty or 'Volume' not in hist.columns:
            return "UNKNOWN"
            
        total_vol = hist['Volume'].sum()
        if total_vol == 0:
            return "UNKNOWN"
            
        max_vol = hist['Volume'].max()
        if max_vol / total_vol >= 0.5:
            return "WHALE 🐋"
        else:
            return "DRIP 💧"
    except Exception:
        return "UNKNOWN"

def analyze_ticker(ticker_symbol, min_volume=1000, vol_oi_ratio=3.0, min_price=0.05):
    """
    Analyzes option chains for a single ticker.
    """
    unusual_options = []
    try:
        tk = yf.Ticker(ticker_symbol)
        expirations = tk.options
        
        if not expirations:
            return unusual_options
            
        # Check all expirations to catch LEAPs
        for exp in expirations:
            opt = tk.option_chain(exp)
            
            for opt_type, df in [("CALL", opt.calls), ("PUT", opt.puts)]:
                if df.empty:
                    continue
                
                df = df.fillna(0)
                # Formula for unusual activity
                unusual = df[
                    (df['volume'] >= min_volume) & 
                    ((df['volume'] / (df['openInterest'] + 1e-9)) >= vol_oi_ratio) &
                    (df['lastPrice'] >= min_price)
                ]
                
                for _, row in unusual.iterrows():
                    oi = int(row['openInterest'])
                    vol = int(row['volume'])
                    ratio = vol / oi if oi > 0 else vol
                    
                    contract_symbol = row.get('contractSymbol', '')
                    exec_type = "UNKNOWN"
                    if contract_symbol:
                        exec_type = detect_whale_print(contract_symbol)
                    
                    unusual_options.append({
                        "Ticker": ticker_symbol,
                        "Type": opt_type,
                        "Exp": exp,
                        "Strike": row['strike'],
                        "Volume": vol,
                        "OI": oi,
                        "Vol/OI": round(ratio, 2),
                        "Last Price": row['lastPrice'],
                        "IV": f"{row['impliedVolatility']:.2%}",
                        "Execution": exec_type
                    })
    except Exception:
        # Silently skip tickers that fail to keep the progress bar clean
        pass
        
    return unusual_options

def scan_market(tickers):
    """
    Scans the market concurrently for extreme speed.
    """
    all_results = []
    
    # Process concurrently
    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as executor:
        # submit all tasks
        futures = {executor.submit(analyze_ticker, t): t for t in tickers}
        
        for future in track(concurrent.futures.as_completed(futures), total=len(tickers), description="Scanning the internet for options data..."):
            try:
                res = future.result()
                if res:
                    all_results.extend(res)
            except Exception:
                continue
                
    return all_results

def main():
    parser = argparse.ArgumentParser(description="Internet-Based Unusual Options Scanner")
    parser.add_argument("--source", type=str, choices=['default', 'nasdaq'], default='default', 
                        help="Choose ticker source: 'default' (S&P 1500 + custom) or 'nasdaq' (All 8000+ US stocks)")
    args = parser.parse_args()

    console.print("\n[bold]🚀 Internet-Based Unusual Options Scanner 🚀[/bold]")
    console.print("[dim]Note: Free options scanners are usually blocked by captchas.\nWe are dynamically pulling S&P 500 tickers from the internet and live-scanning their option chains.[/dim]\n")
    
    if args.source == 'nasdaq':
        tickers = get_nasdaq_tickers()
    else:
        tickers = get_dynamic_tickers()
        
    if not tickers:
        return
        
    console.print(f"Loaded {len(tickers)} major market tickers. Scanning for insider-like activity...\n", style="green")
    
    # Scan with very strict criteria to only find "Insider-trading" like activity
    results = scan_market(tickers)
    
    if not results:
        console.print("\nNo highly unusual options activity found based on current criteria.", style="yellow")
        return
    
    # Sort by the highest Vol/OI ratio
    results.sort(key=lambda x: x["Vol/OI"], reverse=True)
    
    table = Table(title="🔥 Highly Unusual Options Volume (Top 50 - Sorted by Vol/OI) 🔥")
    table.add_column("Ticker", style="bold cyan")
    table.add_column("Type", style="bold magenta")
    table.add_column("Expiry", style="yellow")
    table.add_column("Strike", style="green")
    table.add_column("Wait/Exec", style="bold white")
    table.add_column("Volume", justify="right")
    table.add_column("OI", justify="right")
    table.add_column("Vol/OI Ratio", justify="right", style="bold red")
    table.add_column("Last Price", justify="right")
    table.add_column("Implied Vol.", justify="right")
    
    # Show Top 50 results
    for r in results[:50]:
        table.add_row(
            r["Ticker"], 
            r["Type"], 
            r["Exp"], 
            f"${r['Strike']:.2f}", 
            r.get("Execution", "UNKNOWN"),
            str(r["Volume"]), 
            str(r["OI"]), 
            f"{r['Vol/OI']}x", 
            f"${r['Last Price']:.2f}", 
            r["IV"]
        )
        
    console.print("\n")
    console.print(table)
    
    # Save the results to the database
    try:
        conn = sqlite3.connect("trading_log.db")
        import pytz
        est_tz = pytz.timezone("US/Eastern")
        current_time = datetime.datetime.now(est_tz).strftime("%Y-%m-%d %H:%M:%S")
        for r in results[:50]:
            r["scan_time"] = current_time
            
        df_results = pd.DataFrame(results[:50])
        df_results.to_sql("unusual_options", conn, if_exists="append", index=False)
        conn.close()
        console.print("[green]Successfully saved results to 'unusual_options' table in trading_log.db.[/green]")
    except Exception as e:
        console.print(f"[red]Failed to save to database: {e}[/red]")

if __name__ == "__main__":
    main()
