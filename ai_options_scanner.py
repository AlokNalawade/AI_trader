import yfinance as yf
import pandas as pd
from rich.console import Console
from rich.table import Table
from rich.progress import track
import concurrent.futures
import requests
import sqlite3
import datetime
import ollama
import json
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
            if os.path.exists('my_tickers.txt'):
                with open('my_tickers.txt', 'r') as f:
                    for line in f:
                        cleaned = line.strip()
                        if cleaned and not cleaned.startswith('#'):
                            additional_stocks.append(cleaned)
        except Exception as e:
            console.print(f"[yellow]Could not read my_tickers.txt: {e}[/yellow]")
        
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
        # If over 50% of the daily volume happened in a single 1-minute candle, it's a whale print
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
        
        try:
            stock_price = tk.fast_info['lastPrice']
            import pandas as pd
            if pd.isna(stock_price) or not stock_price:
                raise ValueError("fast_info failed")
        except:
            try:
                hist = tk.history(period="1d")
                stock_price = hist['Close'].iloc[-1] if not hist.empty else 0.0
            except:
                stock_price = 0.0
                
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
                        "Stock Price": round(stock_price, 2) if stock_price else 0.0,
                        "Type": opt_type,
                        "Exp": exp,
                        "Strike": row['strike'],
                        "Volume": vol,
                        "OI": oi,
                        "Vol/OI": round(ratio, 2),
                        "Last Price": row['lastPrice'],
                        "IV": f"{row['impliedVolatility']:.2%}",
                        "Execution": exec_type,
                        "Premium": vol * row['lastPrice'] * 100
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

def fetch_headlines(ticker_symbol):
    try:
        ticker = yf.Ticker(ticker_symbol)
        news = ticker.news
        headlines = []
        if news:
            for item in news[:5]: # Get last 5 headlines
                if 'content' in item and 'title' in item['content']:
                    headlines.append(item['content']['title'])
                elif 'title' in item:
                    headlines.append(item['title'])
        return headlines
    except:
        return []

def get_ai_trade_idea(model, ticker, stock_price, anomalies, headlines):
    if not headlines:
        return {"action": "AVOID", "reason": "No recent news found to justify the volume anomaly."}
        
    anomalies_str = ""
    for a in anomalies:
        anomalies_str += f"- {a['Type']} at Strike ${a['Strike']} (Volume: {a['Volume']}, OI: {a['OI']}, Ratio: {a['Vol/OI']}x)\n"
        
    prompt = f"""
    You are an expert, unbiased quantitative options trader.
    We just detected massive unusual options volume for {ticker} (Current Stock Price: ${stock_price}).
    
    The following anomalous options activity was detected:
{anomalies_str}
    
    Recent Headlines for {ticker}:
    {', '.join(headlines)}
    
    CRITICAL INSTRUCTIONS:
    1. Look at the Type of the anomalies above. If they are predominantly PUTs, you MUST strongly consider bearish actions (BUY PUTS or SHORT SHARES).
    2. If they are predominantly CALLs, you MUST strongly consider bullish actions (BUY CALLS or BUY SHARES).
    3. You must cross-reference this directional bias with the sentiment of the recent headlines. If the headlines contradict the option activity, choose 'AVOID'.
    4. DO NOT default to 'BUY CALLS'. You will be penalized for bullish bias if the data points to PUTs.
    
    Return ONLY a valid JSON object with the keys:
    - 'action': 'BUY CALLS', 'BUY PUTS', 'BUY SHARES', 'SHORT SHARES', or 'AVOID'
    - 'reason': 'a concise 1-2 sentence explanation of why the news and the specific CALL/PUT anomalies support this action'
    """
    
    try:
        response = ollama.chat(
            model=model,
            messages=[{'role': 'user', 'content': prompt}],
            format='json'
        )
        result = json.loads(response['message']['content'])
        return result
    except Exception as e:
        return {"action": "ERROR", "reason": f"AI Error: {str(e)}"}

def main():
    parser = argparse.ArgumentParser(description="AI Options Scanner")
    parser.add_argument("--source", type=str, choices=['default', 'nasdaq'], default='default', 
                        help="Choose ticker source: 'default' (S&P 1500 + custom) or 'nasdaq' (All 8000+ US stocks)")
    args = parser.parse_args()

    console.print("\n[bold]🤖 AI Options Scanner (Market Sentiment + Volume Anomalies) 🤖[/bold]")
    console.print("[dim]Scanning the market for unusual volume, then using Llama3 to analyze the top 5 anomalies.[/dim]\n")
    
    if args.source == 'nasdaq':
        tickers = get_nasdaq_tickers()
    else:
        tickers = get_dynamic_tickers()
        
    if not tickers:
        return
        
    console.print(f"Loaded {len(tickers)} major market tickers. Scanning for insider-like activity...\n", style="green")
    
    results = scan_market(tickers)
    
    if not results:
        console.print("\nNo highly unusual options activity found based on current criteria.", style="yellow")
        return
    
    # --- Multi-Leg Strategy Detection ---
    from collections import defaultdict
    strategy_groups = defaultdict(list)
    for r in results:
        strategy_groups[(r["Ticker"], r["Exp"])].append(r)
        
    for r in results:
        group = strategy_groups[(r["Ticker"], r["Exp"])]
        if len(group) > 1:
            r["Strategy"] = "Spread/Multi"
        else:
            r["Strategy"] = "Single"
            
    # Sort by the highest Premium (Dollar Volume)
    results.sort(key=lambda x: x["Premium"], reverse=True)
    
    table = Table(title="🔥 Highly Unusual Options Volume (Top 50) 🔥")
    table.add_column("Ticker", style="bold cyan")
    table.add_column("Stock Price", justify="right", style="cyan")
    table.add_column("Type", style="bold magenta")
    table.add_column("Strategy", justify="center", style="bold green")
    table.add_column("Expiry", style="yellow")
    table.add_column("Strike", style="green")
    table.add_column("Wait/Exec", style="bold white")
    table.add_column("Premium", justify="right", style="bold yellow")
    table.add_column("Volume", justify="right")
    table.add_column("OI", justify="right")
    table.add_column("Vol/OI Ratio", justify="right", style="bold red")
    table.add_column("Last Price", justify="right")
    table.add_column("Implied Vol.", justify="right")
    
    for r in results[:50]:
        premium_str = f"${r['Premium']:,.0f}"
        table.add_row(
            r["Ticker"], f"${r.get('Stock Price', 0.0):.2f}", r["Type"], r["Strategy"], r["Exp"], f"${r['Strike']:.2f}", 
            r.get("Execution", "UNKNOWN"), premium_str, str(r["Volume"]), str(r["OI"]), f"{r['Vol/OI']}x", 
            f"${r['Last Price']:.2f}", r["IV"]
        )
        
    console.print("\n")
    console.print(table)
    
    # AI Sentiment Analysis on Top 7 Unique Tickers
    top_7 = []
    seen_for_top = set()
    for r in results:
        if r["Ticker"] not in seen_for_top:
            seen_for_top.add(r["Ticker"])
            top_7.append(r)
            if len(top_7) == 7:
                break
                
    console.print("\n[bold magenta]🧠 Running AI Market Analysis on Top 7 Unique Anomalies (llama3)...[/bold magenta]")
    
    ai_table = Table(title="🤖 AI Trade Suggestions (Top 7)", show_lines=True)
    ai_table.add_column("Ticker", style="bold cyan")
    ai_table.add_column("Stock Price", style="cyan")
    ai_table.add_column("Expiry", style="yellow")
    ai_table.add_column("Anomaly", justify="left")
    ai_table.add_column("AI Action", justify="center", style="bold")
    ai_table.add_column("AI Reasoning", justify="left")
    
    ai_log = []
    
    # Extract unique tickers from top 7 anomalies
    top_7_tickers = list({r["Ticker"]: True for r in top_7}.keys())
    ticker_groups = {t: [] for t in top_7_tickers}
    
    for r in top_7:
        ticker_groups[r["Ticker"]].append(r)
        
    ticker_ai_actions = {}
    for ticker in track(top_7_tickers, description="Asking AI for directional biases..."):
        anomalies = [a for a in results if a["Ticker"] == ticker] # Get all anomalies for the top tickers to paint a full picture
        stock_price = anomalies[0].get('Stock Price', 0.0) if anomalies else 0.0
        headlines = fetch_headlines(ticker)
        ai_suggestion = get_ai_trade_idea("llama3", ticker, stock_price, anomalies, headlines)
        ticker_ai_actions[ticker] = ai_suggestion
        
    seen_tickers = set()
    for r in top_7:
        ticker = r["Ticker"]
        if ticker in seen_tickers:
            continue
        seen_tickers.add(ticker)
        
        ai_suggestion = ticker_ai_actions[ticker]
        
        action = ai_suggestion.get("action", "AVOID")
        reason = ai_suggestion.get("reason", "No reason provided")
        
        if "BUY" in action:
            action_colored = f"[bold green]{action}[/bold green]"
        elif "SHORT" in action or "AVOID" in action:
            action_colored = f"[bold yellow]{action}[/bold yellow]"
        else:
            action_colored = f"[red]{action}[/red]"
            
        stock_price = r.get('Stock Price', 0.0)
        stock_price_str = f"${stock_price:.2f}"
        expiry_str = r['Exp']
        strike_val = r['Strike']
        anomaly_str = f"[bold]{r['Type']}[/bold]\nVol/OI: {r['Vol/OI']}x\nStrike: ${strike_val:.2f}"
        ai_table.add_row(r["Ticker"], stock_price_str, expiry_str, anomaly_str, action_colored, reason)
        
        ai_log_entry = r.copy()
        ai_log_entry["ai_action"] = action
        ai_log_entry["ai_reason"] = reason
        ai_log_entry["scan_time"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        ai_log.append(ai_log_entry)
        
    console.print("\n")
    console.print(ai_table)
    
    try:
        conn = sqlite3.connect("trading_log.db")
        current_time = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        
        for r in results[:50]:
            r["scan_time"] = current_time
        # Save ONLY the Top 50 results into unusual_options to prevent DB bloat
        df_results = pd.DataFrame(results[:50])
        df_results.to_sql("unusual_options", conn, if_exists="append", index=False)
        
        df_ai = pd.DataFrame(ai_log)
        df_ai.to_sql("ai_options_analysis", conn, if_exists="append", index=False)
        
        conn.close()
        console.print("[green]Successfully saved results to 'unusual_options' and 'ai_options_analysis' in trading_log.db.[/green]")
    except Exception as e:
        console.print(f"[red]Failed to save to database: {e}[/red]")

if __name__ == "__main__":
    main()
