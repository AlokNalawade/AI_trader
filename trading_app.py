import os
import json
import sqlite3
import datetime
import pytz
import argparse
import warnings

# Suppress pandas and yfinance deprecation warnings so they don't break the rich table UI
warnings.filterwarnings("ignore", category=FutureWarning)
warnings.filterwarnings("ignore", module="yfinance")
warnings.filterwarnings("ignore", message=".*Timestamp.utcnow is deprecated.*")

import pandas as pd
import pandas_ta as ta
import yfinance as yf
import ollama
import plotly.express as px
from rich.console import Console
from rich.table import Table

console = Console()

DB_NAME = "trading_log.db"
DEFAULT_MODEL = "llama3"

def init_db():
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS daily_signals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp DATETIME,
            ticker TEXT,
            exchange TEXT,
            price_at_time REAL,
            ai_sentiment REAL,
            ai_reason TEXT,
            ai_risk TEXT,
            rsi REAL,
            macd REAL,
            ema_50 REAL,
            ema_200 REAL,
            action_suggested TEXT,
            current_pnl REAL DEFAULT 0.0
        )
    """)
    conn.commit()
    return conn

def get_market_info(ticker_symbol):
    if ticker_symbol.endswith(".NS"):
        exchange = "NSE"
        tz = pytz.timezone("Asia/Kolkata")
        open_time = datetime.time(9, 15)
        close_time = datetime.time(15, 30)
        currency = "₹"
    elif ticker_symbol.endswith(".TO"):
        exchange = "TSX"
        tz = pytz.timezone("America/Toronto")
        open_time = datetime.time(9, 30)
        close_time = datetime.time(16, 0)
        currency = "C$"
    else:
        exchange = "NYSE/NASDAQ"
        tz = pytz.timezone("America/New_York")
        open_time = datetime.time(9, 30)
        close_time = datetime.time(16, 0)
        currency = "$"
        
    now = datetime.datetime.now(tz)
    is_open = (now.weekday() < 5) and (open_time <= now.time() <= close_time)
    
    return exchange, is_open, currency

def fetch_data(ticker_symbol):
    try:
        ticker = yf.Ticker(ticker_symbol)
        df = ticker.history(period="1y")
        if df.empty:
            return None, None, None
            
        news = ticker.news
        headlines = []
        if news:
            for item in news:
                if 'content' in item and 'title' in item['content']:
                    headlines.append(item['content']['title'])
                elif 'title' in item:
                    headlines.append(item['title'])
        
        info = ticker.info
        name = info.get("shortName", ticker_symbol)
        return df, headlines, name
    except Exception as e:
        console.print(f"[red]Error fetching data for {ticker_symbol}: {e}[/red]")
        return None, None, None

def calculate_technical_indicators(df):
    df.ta.rsi(length=14, append=True)
    df.ta.macd(fast=12, slow=26, signal=9, append=True)
    df.ta.ema(length=50, append=True)
    df.ta.ema(length=200, append=True)
    
    latest = df.iloc[-1]
    # RSI_14, MACD_12_26_9, MACDh_12_26_9, MACDs_12_26_9, EMA_50, EMA_200
    rsi = latest.get("RSI_14", 0)
    macd = latest.get("MACD_12_26_9", 0)
    ema_50 = latest.get("EMA_50", 0)
    ema_200 = latest.get("EMA_200", 0)
    price = latest["Close"]
    
    return price, rsi, macd, ema_50, ema_200

def get_ai_sentiment(model, name, headlines):
    if not headlines:
        return {"sentiment_score": 0.0, "reason": "No news available", "risk_factor": "unknown"}
        
    prompt = f"""
    Analyze these headlines for {name}. 
    Headlines: {', '.join(headlines[:5])}
    
    Return ONLY a valid JSON object with the following keys:
    - 'sentiment_score': float between -1.0 (very negative) to 1.0 (very positive)
    - 'reason': 'a concise one sentence summary'
    - 'risk_factor': 'high', 'med', or 'low'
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
        console.print(f"[yellow]Ollama AI fallback or error: {e}[/yellow]")
        return {"sentiment_score": 0.0, "reason": "AI Error", "risk_factor": "unknown"}

def evaluate_signal(price, ema_50, ema_200, rsi, macd, sentiment_score):
    # BUY Criteria (Swing Trade Entry):
    # 1. Price in uptrend (Price > 200-EMA)
    # 2. Pullback / Oversold (RSI < 45)
    # 3. Momentum turning positive (MACD > 0)
    # 4. Positive AI Sentiment (> 0.3)
    if price > ema_200 and rsi < 45 and macd > 0 and sentiment_score > 0.3:
        return "BUY"
        
    # SELL Criteria (Swing Trade Exit):
    # 1. Overbought (RSI > 70) 
    # 2. Trend broken (Price < 50-EMA) 
    # 3. Negative AI Sentiment (< -0.3)
    if rsi > 70 or price < ema_50 or sentiment_score < -0.3:
        return "SELL"
        
    return "HOLD"

def update_pnl(conn):
    cursor = conn.cursor()
    cursor.execute("SELECT id, ticker, price_at_time FROM daily_signals")
    rows = cursor.fetchall()
    
    for row in rows:
        row_id, ticker_symbol, initial_price = row
        try:
            ticker = yf.Ticker(ticker_symbol)
            current_price = ticker.fast_info.last_price
            pnl_pct = ((current_price - initial_price) / initial_price) * 100
            
            cursor.execute("UPDATE daily_signals SET current_pnl = ? WHERE id = ?", (pnl_pct, row_id))
        except:
            continue
    conn.commit()

def log_signal(conn, ticker, exchange, price, ai_result, rsi, macd, ema_50, ema_200, action):
    cursor = conn.cursor()
    tz = pytz.timezone("US/Eastern")
    now = datetime.datetime.now(tz)
    
    cursor.execute("""
        INSERT INTO daily_signals 
        (timestamp, ticker, exchange, price_at_time, ai_sentiment, ai_reason, ai_risk, rsi, macd, ema_50, ema_200, action_suggested)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (now, ticker, exchange, price, ai_result.get("sentiment_score"), ai_result.get("reason"), ai_result.get("risk_factor"), 
          rsi, macd, ema_50, ema_200, action))
    conn.commit()

def generate_performance_chart():
    conn = sqlite3.connect(DB_NAME)
    df = pd.read_sql_query("SELECT timestamp, ticker, current_pnl FROM daily_signals WHERE action_suggested='BUY'", conn)
    conn.close()
    
    if df.empty:
        console.print("[dim]No historical BUY signals to chart.[/dim]")
        return
        
    df['timestamp'] = pd.to_datetime(df['timestamp'])
    df = df.sort_values(by='timestamp')
    
    fig = px.line(df, x='timestamp', y='current_pnl', color='ticker', markers=True,
                  title="Cumulative Growth of BUY Signals (%)",
                  labels={'current_pnl': 'PnL (%)', 'timestamp': 'Date'},
                  template="plotly_dark")
    fig.update_layout(hovermode="x unified")
    fig.write_html("performance_chart.html")
    console.print("[green]Generated performance_chart.html[/green]")

def main():
    parser = argparse.ArgumentParser(description="Local-First Swing Trading App")
    parser.add_argument("--tickers", nargs="+", help="List of ticker symbols (e.g. AAPL MSFT RELIANCE.NS ATD.TO)")
    parser.add_argument("--file", type=str, help="Path to a text file containing ticker symbols (one per line)")
    parser.add_argument("--model", type=str, default=DEFAULT_MODEL, help="Local Ollama model to use")
    args = parser.parse_args()
    
    tickers = []
    if args.tickers:
        tickers.extend(args.tickers)
        
    if args.file:
        try:
            with open(args.file, 'r') as f:
                file_tickers = [line.strip() for line in f if line.strip() and not line.startswith('#')]
                tickers.extend(file_tickers)
        except Exception as e:
            console.print(f"[red]Error reading file {args.file}: {e}[/red]")
            return
            
    if not tickers:
        console.print("[red]Error: You must provide tickers via --tickers or --file[/red]")
        return
    
    # Init DB and update PnL
    conn = init_db()
    with console.status("[bold blue]Updating historical PnL..."):
        update_pnl(conn)
        
    table = Table(title="Live Market Swing Signals", caption="* BUY Signal = Price > EMA50 & RSI < 40 & AI > 0.4", show_lines=True)
    table.add_column("Ticker", style="cyan", justify="left")
    table.add_column("Market", justify="center")
    table.add_column("Price", justify="right")
    table.add_column("Technicals", justify="left")
    table.add_column("AI Sentiment", justify="left")
    table.add_column("Action", justify="center", style="bold")
    
    for ticker in tickers:
        with console.status(f"[bold green]Analyzing {ticker}...") as status:
            exchange, is_open, currency = get_market_info(ticker)
            market_status = f"[green]OPEN ({exchange})[/]" if is_open else f"[red]CLOSED ({exchange})[/]"
            
            df, headlines, name = fetch_data(ticker)
            if df is None:
                table.add_row(ticker, market_status, "N/A", "N/A", "N/A", "ERROR")
                continue
                
            price, rsi, macd, ema_50, ema_200 = calculate_technical_indicators(df)
            
            ai_result = get_ai_sentiment(args.model, name, headlines)
            sentiment = ai_result.get("sentiment_score", 0.0)
            reason = ai_result.get("reason", "")
            
            action = evaluate_signal(price, ema_50, ema_200, rsi, macd, sentiment)
            action_colored = f"[green]{action}[/]" if action == "BUY" else f"[red]{action}[/]" if action == "SELL" else f"[yellow]{action}[/]"
            
            tech_str = f"RSI: {rsi:.1f}\nEMA50: {ema_50:.2f}"
            ai_str = f"Score: {sentiment:.2f}\n[dim]{reason[:40]}[/dim]"
            price_str = f"{currency}{price:.2f}"
            
            log_signal(conn, ticker, exchange, price, ai_result, rsi, macd, ema_50, ema_200, action)
            
            table.add_row(ticker, market_status, price_str, tech_str, ai_str, action_colored)
            
    console.print(table)
    conn.close()
    
    generate_performance_chart()

if __name__ == "__main__":
    main()
