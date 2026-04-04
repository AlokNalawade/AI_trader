import yfinance as yf
import pandas as pd
from rich.console import Console
from rich.table import Table
from rich.progress import track
import concurrent.futures
import requests
import sqlite3
import datetime

console = Console()

def get_dynamic_tickers():
    """
    Fetches the list of S&P 500 companies from Wikipedia to dynamically scan the 
    most actively traded US market stocks, avoiding the need for an input file.
    """
    console.print("Fetching S&P 500 stock tickers from the internet...", style="cyan")
    try:
        url = 'https://en.wikipedia.org/wiki/List_of_S%26P_500_companies'
        # Pass a User-Agent to prevent 403 Forbidden on Wikipedia
        headers = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'}
        import urllib3
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        response = requests.get(url, headers=headers, verify=False)
        response.raise_for_status()
        
        try:
            # Read the table from the HTML text using pandas
            tables = pd.read_html(response.text)
            sp500_df = tables[0]
            
            # Get symbols and clean them (yfinance uses '-' instead of '.')
            tickers = sp500_df['Symbol'].astype(str).str.replace('.', '-').tolist()
            
            # For speed in this demonstration, we'll scan the first 100 largest/most active S&P 500 stocks.
            sp500_scan = tickers[:100]
            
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
            
            # Combine S&P 500 scan list with the additional stocks list
            combined_tickers = list(set(sp500_scan + additional_stocks))
            return combined_tickers
        except Exception as e:
            err_str = str(e)
            if len(err_str) > 200:
                err_str = "You are missing the required HTML parsing libraries for pandas. Please run: pip install lxml html5lib"
            raise ValueError(err_str)
            
    except Exception as e:
        console.print(f"[red]Failed to fetch tickers from internet: {e}[/red]")
        # Fallback to some highly active stocks if internet parsing completely fails
        return ["AAPL", "MSFT", "NVDA", "TSLA", "META", "AMZN", "GOOGL", "AMD", "SPY", "QQQ"]

def analyze_ticker(ticker_symbol, min_volume=1000, vol_oi_ratio=3.0, max_expirations=3):
    """
    Analyzes option chains for a single ticker.
    """
    unusual_options = []
    try:
        tk = yf.Ticker(ticker_symbol)
        expirations = tk.options
        
        if not expirations:
            return unusual_options
            
        # Check nearest expirations
        for exp in expirations[:max_expirations]:
            opt = tk.option_chain(exp)
            
            for opt_type, df in [("CALL", opt.calls), ("PUT", opt.puts)]:
                if df.empty:
                    continue
                
                df = df.fillna(0)
                # Formula for unusual activity
                unusual = df[
                    (df['volume'] >= min_volume) & 
                    ((df['volume'] / (df['openInterest'] + 1e-9)) >= vol_oi_ratio)
                ]
                
                for _, row in unusual.iterrows():
                    oi = int(row['openInterest'])
                    vol = int(row['volume'])
                    ratio = vol / oi if oi > 0 else vol
                    
                    unusual_options.append({
                        "Ticker": ticker_symbol,
                        "Type": opt_type,
                        "Exp": exp,
                        "Strike": row['strike'],
                        "Volume": vol,
                        "OI": oi,
                        "Vol/OI": round(ratio, 2),
                        "Last Price": row['lastPrice'],
                        "IV": f"{row['impliedVolatility']:.2%}"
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
    console.print("\n[bold]🚀 Internet-Based Unusual Options Scanner 🚀[/bold]")
    console.print("[dim]Note: Free options scanners are usually blocked by captchas.\nWe are dynamically pulling S&P 500 tickers from the internet and live-scanning their option chains.[/dim]\n")
    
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
    
    table = Table(title="🔥 Highly Unusual Options Volume (Sorted by Highest Vol/OI Ratio) 🔥")
    table.add_column("Ticker", style="bold cyan")
    table.add_column("Type", style="bold magenta")
    table.add_column("Expiry", style="yellow")
    table.add_column("Strike", style="green")
    table.add_column("Volume", justify="right")
    table.add_column("OI", justify="right")
    table.add_column("Vol/OI Ratio", justify="right", style="bold red")
    table.add_column("Last Price", justify="right")
    table.add_column("Implied Vol.", justify="right")
    
    # Show Top 20 results to avoid massive output
    for r in results[:20]:
        table.add_row(
            r["Ticker"], 
            r["Type"], 
            r["Exp"], 
            f"${r['Strike']:.2f}", 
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
        current_time = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        for r in results:
            r["scan_time"] = current_time
            
        df_results = pd.DataFrame(results)
        df_results.to_sql("unusual_options", conn, if_exists="append", index=False)
        conn.close()
        console.print("[green]Successfully saved results to 'unusual_options' table in trading_log.db.[/green]")
    except Exception as e:
        console.print(f"[red]Failed to save to database: {e}[/red]")

if __name__ == "__main__":
    main()
