import yfinance as yf
import pandas as pd
from rich.console import Console
from rich.table import Table

console = Console()

def get_tickers(file_path):
    """Read tickers from the text file."""
    tickers = []
    try:
        with open(file_path, 'r') as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith('#'):
                    tickers.append(line)
    except FileNotFoundError:
        console.print(f"Error: {file_path} not found.", style="red")
    return tickers

def detect_whale_print(contract_symbol):
    try:
        import yfinance as yf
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

def scan_options(tickers, min_volume=500, vol_oi_ratio=3.0, min_price=0.05):
    """
    Scans option chains for each ticker for unusually high volume relative to open interest.
    """
    results = []
    for ticker_symbol in tickers:
        console.print(f"Scanning {ticker_symbol} for unusual options activity...", style="cyan")
        try:
            tk = yf.Ticker(ticker_symbol)
            expirations = tk.options
            
            if not expirations:
                # Some international tickers or specific assets might not have options data on Yahoo Finance
                continue
            
            # Check all expirations to catch LEAP options (far out dates)
            for exp in expirations:
                opt = tk.option_chain(exp)
                
                for opt_type, df in [("CALL", opt.calls), ("PUT", opt.puts)]:
                    if df.empty:
                        continue
                    
                    # Fill NaNs with 0 to avoid errors in calculation
                    df = df.fillna(0)
                    
                    # Identify unusual activity: Volume is significantly higher than Open Interest
                    unusual = df[
                        (df['volume'] >= min_volume) & 
                        ((df['volume'] / (df['openInterest'] + 1e-9)) >= vol_oi_ratio) &
                        (df['lastPrice'] >= min_price)
                    ]
                    
                    for _, row in unusual.iterrows():
                        contract_symbol = row.get('contractSymbol', '')
                        exec_type = "UNKNOWN"
                        if contract_symbol:
                            exec_type = detect_whale_print(contract_symbol)
                            
                        results.append({
                            "Ticker": ticker_symbol,
                            "Type": opt_type,
                            "Exp": exp,
                            "Strike": row['strike'],
                            "Volume": row['volume'],
                            "OI": row['openInterest'],
                            "Vol/OI": round(row['volume'] / row['openInterest'] if row['openInterest'] > 0 else row['volume'], 2),
                            "Last Price": row['lastPrice'],
                            "IV": f"{row['impliedVolatility']:.2%}",
                            "Execution": exec_type
                        })
        except Exception as e:
            console.print(f"[yellow]Could not retrieve options for {ticker_symbol}: {e}[/yellow]")
            
    return results

def main():
    file_path = 'custom_tickers.txt'
    tickers = get_tickers(file_path)
    if not tickers:
        return
        
    console.print(f"Loaded {len(tickers)} tickers. Beginning scan...\n", style="green")
    
    # You can adjust the parameters:
    # min_volume: Minimum options contracts traded today
    # vol_oi_ratio: Volume / Open Interest ratio threshold
    results = scan_options(tickers, min_volume=1000, vol_oi_ratio=1.5)
    
    if not results:
        console.print("\nNo highly unusual options activity found based on current criteria.", style="yellow")
        return
    
    # Sort by the highest Volume / OI ratio
    results.sort(key=lambda x: x["Vol/OI"], reverse=True)
    
    table = Table(title="🚨 Unusual Options Activity (Top 50 - High Vol/OI Ratio) 🚨")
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
    
    for r in results[:50]:
        table.add_row(
            r["Ticker"], 
            r["Type"], 
            r["Exp"], 
            f"${r['Strike']:.2f}", 
            r.get("Execution", "UNKNOWN"),
            str(int(r["Volume"])), 
            str(int(r["OI"])), 
            f"{r['Vol/OI']}x", 
            f"${r['Last Price']:.2f}", 
            r["IV"]
        )
        
    console.print("\n")
    console.print(table)
    console.print("\n[dim]Note: High Vol/OI can indicate strong conviction trades, institutional positioning, or news speculation.[/dim]")

    # Save ONLY Top 30 to the database to prevent bloat
    try:
        import sqlite3
        import datetime
        conn = sqlite3.connect("trading_log.db")
        import pytz
        est_tz = pytz.timezone("US/Eastern")
        current_time = datetime.datetime.now(est_tz).strftime("%Y-%m-%d %H:%M:%S")
        for r in results[:50]:
            r["scan_time"] = current_time
            
        df_results = pd.DataFrame(results[:50])
        df_results.to_sql("unusual_options", conn, if_exists="append", index=False)
        conn.close()
        console.print("\n[green]Successfully saved Top 50 results to 'unusual_options' table in trading_log.db.[/green]")
    except Exception as e:
        console.print(f"\n[red]Failed to save to database: {e}[/red]")

if __name__ == "__main__":
    main()
