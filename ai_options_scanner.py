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
import signal
import os
import numpy as np
import time
import warnings

# Disable HF warning and telemetry
os.environ["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"
os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
try:
    import logging
    logging.getLogger("transformers").setLevel(logging.ERROR)
    logging.getLogger("huggingface_hub").setLevel(logging.ERROR)
except ImportError:
    pass
warnings.filterwarnings("ignore", category=UserWarning, module="huggingface_hub")
try:
    import py_vollib.black_scholes.implied_volatility as iv
    import py_vollib.black_scholes.greeks.analytical as greeks
except ImportError:
    pass
try:
    from transformers import pipeline
except ImportError:
    pass
import plotly.graph_objects as go
import plotly.io as pio

def global_timeout(signum, frame):
    raise SystemExit("CRITICAL: Script exceeded maximum runtime limit (3 hours). Force killing to prevent zombie processes.")
signal.signal(signal.SIGALRM, global_timeout)
signal.alarm(10800)

console = Console()

# Initialize FinBERT
try:
    sentiment_pipeline = pipeline("sentiment-analysis", model="ProsusAI/finbert")
except Exception:
    sentiment_pipeline = None

def get_dynamic_tickers():
    """
    Fetches the list of S&P 500, S&P 400 (MidCap), and S&P 600 (SmallCap) companies 
    from a local file, or Wikipedia if the file doesn't exist.
    """
    import os
    all_market_tickers = []
    
    if os.path.exists('sp1500_tickers.txt'):
        console.print("Loading S&P 1500 tickers from local file (sp1500_tickers.txt)...", style="cyan")
        try:
            with open('sp1500_tickers.txt', 'r') as f:
                all_market_tickers = [line.strip() for line in f if line.strip()]
        except Exception as e:
            console.print(f"[yellow]Could not read sp1500_tickers.txt: {e}[/yellow]")
            
    if not all_market_tickers:
        console.print("Fetching S&P 1500 (Large, Mid, Small Cap) stock tickers from the internet...", style="cyan")
        urls = [
            'https://en.wikipedia.org/wiki/List_of_S%26P_500_companies',
            'https://en.wikipedia.org/wiki/List_of_S%26P_400_companies',
            'https://en.wikipedia.org/wiki/List_of_S%26P_600_companies'
        ]
        
        headers = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'}
        import urllib3
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        
        try:
            for url in urls:
                try:
                    response = requests.get(url, headers=headers, verify=False, timeout=30)
                    response.raise_for_status()
                    
                    import io
                    tables = pd.read_html(BytesIO(response.content) if isinstance(response.content, bytes) else io.StringIO(response.text))
                    df = tables[0]
                    
                    col_name = 'Symbol'
                    if 'Ticker symbol' in df.columns: col_name = 'Ticker symbol'
                    elif 'Ticker' in df.columns: col_name = 'Ticker'
                    
                    tickers = df[col_name].astype(str).str.replace('.', '-').tolist()
                    all_market_tickers.extend(tickers)
                except Exception as e:
                    console.print(f"[yellow]Could not fetch from {url}: {e}[/yellow]")
            
            if all_market_tickers:
                try:
                    with open('sp1500_tickers.txt', 'w') as f:
                        for t in sorted(list(set(all_market_tickers))):
                            f.write(t + '\n')
                except Exception:
                    pass
        except Exception as e:
            console.print(f"[red]Failed to fetch tickers from internet: {e}[/red]")
            all_market_tickers = ["AAPL", "MSFT", "NVDA", "TSLA", "META", "AMZN", "GOOGL", "AMD", "SPY", "QQQ", "RRC"]

    additional_stocks = []
    try:
        if os.path.exists('my_tickers.txt'):
            with open('my_tickers.txt', 'r') as f:
                for line in f:
                    cleaned = line.strip()
                    if cleaned and not cleaned.startswith('#'):
                        additional_stocks.append(cleaned)
    except Exception as e:
        console.print(f"[yellow]Could not read my_tickers.txt: {e}[/yellow]")
        
    combined_tickers = list(set(all_market_tickers + additional_stocks))
    return combined_tickers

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
    Now upgraded to use Questrade API since Yahoo Finance broke their options history!
    """
    if os.path.exists("questrade_token.json"):
        try:
            import questrade_api
            return questrade_api.check_whale_or_drip(contract_symbol)
        except Exception:
            pass
            
    # Fallback to yfinance if Questrade is not configured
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

def analyze_ticker(ticker_symbol, min_volume=500, vol_oi_ratio=2.0, min_price=0.05, max_price=100.0):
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
            
        earnings_date = "Unknown"
        earnings_fetched = False
            
        # Check all expirations to catch LEAPs
        for exp in expirations:
            opt = tk.option_chain(exp)
            
            for opt_type, df in [("CALL", opt.calls), ("PUT", opt.puts)]:
                if df.empty:
                    continue
                
                df = df.fillna(0)
                # Calculate estimated premium for each option row
                df['est_premium'] = df['volume'] * df['lastPrice'] * 100
                
                # Formula for unusual activity (with liquidity and bid-ask spread filters)
                unusual = df[
                    (df['lastPrice'] >= min_price) &
                    (df['bid'] > 0) & 
                    (df['ask'] > 0) & 
                    (
                        (((df['ask'] - df['bid']) / df['ask']) <= 0.20) | 
                        ((df['ask'] - df['bid']) <= 0.05)
                    ) & (
                        # Condition A: Standard unusual volume relative to open interest
                        ((df['volume'] >= min_volume) & ((df['volume'] / (df['openInterest'] + 1e-9)) >= vol_oi_ratio)) |
                        # Condition B: Whale block trade (high volume and premium, regardless of existing OI)
                        ((df['volume'] >= 5000) & (df['est_premium'] >= 1000000))
                    )
                ]
                
                if max_price is not None:
                    unusual = unusual[unusual['lastPrice'] <= max_price]
                
                if not unusual.empty and not earnings_fetched:
                    try:
                        cal = tk.calendar
                        if cal and 'Earnings Date' in cal and cal['Earnings Date']:
                            dates = cal['Earnings Date']
                            if isinstance(dates, list) and len(dates) > 0:
                                earnings_date = dates[0].strftime('%Y-%m-%d')
                            elif hasattr(dates, 'strftime'):
                                earnings_date = dates.strftime('%Y-%m-%d')
                            else:
                                earnings_date = str(dates)
                    except:
                        pass
                    earnings_fetched = True
                
                for _, row in unusual.iterrows():
                    oi = int(row['openInterest'])
                    vol = int(row['volume'])
                    ratio = vol / oi if oi > 0 else vol
                    
                    contract_symbol = row.get('contractSymbol', '')
                    # NOTE: Whale detection is deferred to the final top-20 phase
                    # to avoid thousands of extra HTTP calls during the full market scan.
                    exec_type = "PENDING"
                        
                    delta = 0.0
                    gamma = 0.0
                    theta = 0.0
                    try:
                        flag = 'c' if opt_type == 'CALL' else 'p'
                        S = float(stock_price)
                        K = float(row['strike'])
                        try:
                            exp_date = datetime.datetime.strptime(exp, '%Y-%m-%d')
                            now = datetime.datetime.now()
                            t = (exp_date - now).days / 365.0
                            if t <= 0: t = 0.001
                        except:
                            t = 0.1
                        r = 0.04
                        sigma = float(row['impliedVolatility'])
                        # Fallback: if yfinance impliedVolatility is 0/missing, calculate using py_vollib
                        if sigma <= 0.01:
                            try:
                                opt_price = row['lastPrice']
                                if row.get('bid', 0) > 0 and row.get('ask', 0) > 0:
                                    opt_price = (row['bid'] + row['ask']) / 2.0
                                if opt_price > 0 and S > 0 and K > 0 and t > 0:
                                    sigma = iv.implied_volatility(opt_price, S, K, t, r, flag)
                            except Exception:
                                pass
                        
                        if sigma > 0 and S > 0 and K > 0:
                            delta = greeks.delta(flag, S, K, t, r, sigma)
                            gamma = greeks.gamma(flag, S, K, t, r, sigma)
                            theta = greeks.theta(flag, S, K, t, r, sigma)
                    except Exception:
                        pass
                    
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
                        "Bid": row.get('bid', 0),
                        "Ask": row.get('ask', 0),
                        "IV": f"{sigma:.2%}" if sigma > 0.001 else "Glitch ⚠️",
                        "Delta": round(delta, 2),
                        "Gamma": round(gamma, 4),
                        "Theta": round(theta, 2),
                        "Execution": exec_type,
                        "ContractSymbol": contract_symbol,
                        "Premium": vol * row['lastPrice'] * 100,
                        "Earnings": earnings_date
                    })
    except Exception as e:
        err_str = str(e)
        if any(x in err_str for x in ["Rate limited", "Too Many Requests", "403", "401", "404", "Forbidden"]) or "RateLimitError" in type(e).__name__:
            console.print(f"[red]Yahoo Finance Blocked/Rate Limited on {ticker_symbol} (Error: {err_str})! Wait a while before scanning again.[/red]")
        # Silently skip other errors that fail to keep the progress bar clean
        pass
        
    return unusual_options

def scan_market(tickers, max_price=100.0):
    """
    Scans the market concurrently for extreme speed.
    Throttled to run in batches of 2 tickers, waiting 1.0 second between each to avoid rate limits.
    """
    import time
    all_results = []
    
    total_tickers = len(tickers)
    batch_size = 2
    
    # Process concurrently (Reduced to 4 workers to avoid Yahoo Finance IP Bans)
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
        for i in range(0, total_tickers, batch_size):
            batch = tickers[i:i+batch_size]
            console.print(f"[cyan]Scanning batch {i//batch_size + 1}/{(total_tickers + batch_size - 1)//batch_size} ({len(batch)} tickers)...[/cyan]")
            
            futures = {executor.submit(analyze_ticker, t, max_price=max_price): t for t in batch}
            
            for future in track(concurrent.futures.as_completed(futures), total=len(batch), description="Scanning the internet for options data..."):
                try:
                    res = future.result()
                    if res:
                        all_results.extend(res)
                except Exception:
                    continue
                    
            if i + batch_size < total_tickers:
                time.sleep(1.0)
                
    return all_results

def fetch_headlines(ticker_symbol):
    try:
        ticker = yf.Ticker(ticker_symbol)
        news = ticker.news
        headlines = []
        if news:
            for item in news[:5]: # Get last 5 headlines
                text = ""
                if 'content' in item and 'title' in item['content']:
                    text = item['content']['title']
                elif 'title' in item:
                    text = item['title']
                    
                if text:
                    sentiment = "Neutral"
                    score = 0.0
                    if sentiment_pipeline:
                        try:
                            res = sentiment_pipeline(text)[0]
                            sentiment = res['label']
                            score = res['score']
                        except Exception:
                            pass
                    headlines.append(f"{text} (Sentiment: {sentiment} {score:.2f})")
        return headlines
    except:
        return []

def fetch_technical_data(ticker_symbol):
    data = {
        "RSI_14": "Unknown",
        "SMA_50": "Unknown",
        "SMA_200": "Unknown",
        "Trend": "Unknown",
        "MACD": "Unknown",
        "MACD_Signal": "Unknown",
        "Short_Interest": "Unknown",
        "Analyst_Target": "Unknown",
        "Analyst_Rating": "Unknown",
        "Next_Earnings": "Unknown",
        "BB_Upper": "Unknown",
        "BB_Lower": "Unknown",
        "ATR_14": "Unknown",
        "VWAP": "Unknown",
        "IV_Rank": "Unknown",
        "IV_Percentile": "Unknown",
        "Institutional_Accumulation": "Unknown"
    }
    try:
        tk = yf.Ticker(ticker_symbol)
        
        # Fundamental and Calendar Data
        try:
            info = tk.fast_info if hasattr(tk, 'fast_info') else {}
            info_full = tk.info
            if 'shortPercentOfFloat' in info_full and info_full['shortPercentOfFloat'] is not None:
                data["Short_Interest"] = f"{info_full['shortPercentOfFloat'] * 100:.2f}%"
            if 'targetMeanPrice' in info_full and info_full['targetMeanPrice'] is not None:
                data["Analyst_Target"] = f"${info_full['targetMeanPrice']:.2f}"
            if 'recommendationKey' in info_full and info_full['recommendationKey'] is not None:
                data["Analyst_Rating"] = str(info_full['recommendationKey']).upper()
                
            cal = tk.calendar
            if cal and 'Earnings Date' in cal and cal['Earnings Date']:
                dates = cal['Earnings Date']
                if isinstance(dates, list) and len(dates) > 0:
                    data["Next_Earnings"] = dates[0].strftime('%Y-%m-%d')
                else:
                    data["Next_Earnings"] = str(dates)
        except Exception:
            pass

        # Technical Data
        hist = tk.history(period="1y")
        if hist.empty or len(hist) < 26:
            return data
            
        close = hist['Close']
        
        # IV Rank / Percentile approximation using 20-day historical volatility
        try:
            log_returns = np.log(close / close.shift(1))
            rolling_vol = log_returns.rolling(window=20).std() * np.sqrt(252) * 100
            rolling_vol = rolling_vol.dropna()
            if not rolling_vol.empty:
                current_vol = rolling_vol.iloc[-1]
                min_vol = rolling_vol.min()
                max_vol = rolling_vol.max()
                
                iv_rank = ((current_vol - min_vol) / (max_vol - min_vol + 1e-9)) * 100
                iv_percentile = (rolling_vol < current_vol).sum() / len(rolling_vol) * 100
                
                data["IV_Rank"] = f"{iv_rank:.2f}%"
                data["IV_Percentile"] = f"{iv_percentile:.2f}%"
        except Exception:
            pass
            
        # Volume-Price Analysis (Accumulation vs Distribution)
        try:
            vpa_df = hist.iloc[-20:].copy()
            # Calculate daily percentage returns
            vpa_df['Daily_Return'] = vpa_df['Close'].pct_change()
            vol_ma_20 = vpa_df['Volume'].mean()
            
            # Filter days with above-average volume
            high_vol_days = vpa_df[vpa_df['Volume'] > vol_ma_20]
            
            accum_days = len(high_vol_days[high_vol_days['Daily_Return'] > 0])
            dist_days = len(high_vol_days[high_vol_days['Daily_Return'] < 0])
            
            if dist_days == 0 and accum_days > 0:
                data["Institutional_Accumulation"] = "Strong Accumulation (Pure Buying)"
            elif accum_days == 0 and dist_days > 0:
                data["Institutional_Accumulation"] = "Strong Distribution (Pure Selling)"
            elif dist_days == 0 and accum_days == 0:
                data["Institutional_Accumulation"] = "Neutral (Low Volume)"
            else:
                ratio = accum_days / dist_days
                if ratio >= 1.5:
                    data["Institutional_Accumulation"] = f"Bullish Accumulation (Ratio: {ratio:.1f}x)"
                elif ratio <= 0.67:
                    data["Institutional_Accumulation"] = f"Bearish Distribution (Ratio: {ratio:.1f}x)"
                else:
                    data["Institutional_Accumulation"] = f"Neutral (Ratio: {ratio:.1f}x)"
        except Exception:
            pass
            
        if len(close) >= 50:
            data["SMA_50"] = round(close.rolling(window=50).mean().iloc[-1], 2)
        if len(close) >= 200:
            data["SMA_200"] = round(close.rolling(window=200).mean().iloc[-1], 2)
            
        # RSI
        delta = close.diff()
        gain = delta.clip(lower=0)
        loss = -1 * delta.clip(upper=0)
        ema_gain = gain.ewm(com=13, adjust=False).mean()
        ema_loss = loss.ewm(com=13, adjust=False).mean()
        rs = ema_gain / ema_loss
        rsi = 100 - (100 / (1 + rs))
        if not pd.isna(rsi.iloc[-1]):
            data["RSI_14"] = round(rsi.iloc[-1], 2)
            
        # MACD
        exp1 = close.ewm(span=12, adjust=False).mean()
        exp2 = close.ewm(span=26, adjust=False).mean()
        macd = exp1 - exp2
        signal = macd.ewm(span=9, adjust=False).mean()
        if not pd.isna(macd.iloc[-1]) and not pd.isna(signal.iloc[-1]):
            data["MACD"] = round(macd.iloc[-1], 2)
            data["MACD_Signal"] = round(signal.iloc[-1], 2)
        
        if data["SMA_50"] != "Unknown" and data["SMA_200"] != "Unknown":
            if data["SMA_50"] > data["SMA_200"]:
                data["Trend"] = "Bullish (50 SMA > 200 SMA)"
            else:
                data["Trend"] = "Bearish (50 SMA < 200 SMA)"
                
        # Bollinger Bands
        if len(close) >= 20:
            sma_20 = close.rolling(window=20).mean()
            std_20 = close.rolling(window=20).std()
            data["BB_Upper"] = round((sma_20 + 2 * std_20).iloc[-1], 2)
            data["BB_Lower"] = round((sma_20 - 2 * std_20).iloc[-1], 2)
            
        # ATR
        if len(hist) >= 14:
            high_low = hist['High'] - hist['Low']
            high_close = (hist['High'] - hist['Close'].shift()).abs()
            low_close = (hist['Low'] - hist['Close'].shift()).abs()
            ranges = pd.concat([high_low, high_close, low_close], axis=1)
            true_range = np.max(ranges, axis=1)
            atr = true_range.rolling(14).mean()
            data["ATR_14"] = round(atr.iloc[-1], 2)
            
        # VWAP
        if 'Volume' in hist.columns and len(hist) > 0:
            typical_price = (hist['High'] + hist['Low'] + hist['Close']) / 3
            vwap = (typical_price * hist['Volume']).cumsum() / hist['Volume'].cumsum()
            data["VWAP"] = round(vwap.iloc[-1], 2)
                
    except Exception:
        pass
    return data
def get_ai_trade_idea(model, ticker, stock_price, anomalies, headlines, tech_data):
    if not headlines:
        return {"action": "AVOID", "reason": "No recent news found to justify the volume anomaly."}
        
    # Enforce directional consistency based on options premium predominance
    call_premium = sum(a.get('Premium', 0) for a in anomalies if a['Type'] == 'CALL')
    put_premium = sum(a.get('Premium', 0) for a in anomalies if a['Type'] == 'PUT')
    
    constraint_str = ""
    if call_premium > 1.5 * put_premium:
        constraint_str = f"PREDOMINANCE RULE: The anomalies detected are predominantly CALLS by premium (CALL Premium: ${call_premium:,.2f} vs. PUT Premium: ${put_premium:,.2f}). You are strictly RESTRICTED to choosing from: ['BUY CALLS', 'SELL PUTS', 'BUY SHARES', 'AVOID']. You MUST NOT choose bearish actions (like BUY PUTS, SHORT SHARES, or SELL SHARES)."
    elif put_premium > 1.5 * call_premium:
        constraint_str = f"PREDOMINANCE RULE: The anomalies detected are predominantly PUTS by premium (PUT Premium: ${put_premium:,.2f} vs. CALL Premium: ${call_premium:,.2f}). You are strictly RESTRICTED to choosing from: ['BUY PUTS', 'SHORT SHARES', 'AVOID']. You MUST NOT choose bullish actions (like BUY CALLS, SELL PUTS, or BUY SHARES)."
        
    anomalies_str = ""
    call_price = 0.0
    put_price = 0.0
    
    for a in anomalies:
        a_price = a.get('Last Price', 0.0)
        anomalies_str += f"- {a['Type']} at Strike ${a['Strike']} (Option Price: ${a_price:.2f}, Volume: {a['Volume']}, OI: {a['OI']}, Ratio: {a['Vol/OI']}x)\n"
        if a['Type'] == 'CALL' and not call_price:
            call_price = a_price
        elif a['Type'] == 'PUT' and not put_price:
            put_price = a_price
            
    # Fallbacks in case one type is not present in anomalies
    if not call_price and anomalies:
        call_price = anomalies[0].get('Last Price', 0.0)
    if not put_price and anomalies:
        put_price = anomalies[0].get('Last Price', 0.0)
        
    # Pre-calculate mathematical targets in Python to assist the LLM
    tp_call = call_price * 1.40
    sl_call = call_price * 0.80
    tp_put = put_price * 1.40
    sl_put = put_price * 0.80
    
    # credit/short option targets
    tp_sell_put = put_price * 0.10
    sl_sell_put = put_price * 2.00
    
    tp_stock_3 = stock_price * 1.03
    sl_stock_2 = stock_price * 0.98
    
    prompt = f"""
    You are an expert, unbiased quantitative options trader.
    We just detected massive unusual options volume for {ticker} (Current Stock Price: ${stock_price}).
    
    Technical & Fundamental Indicators:
    - 14-Day RSI: {tech_data.get('RSI_14', 'Unknown')} (Over 70 is overbought, under 30 is oversold)
    - MACD: {tech_data.get('MACD', 'Unknown')} | Signal: {tech_data.get('MACD_Signal', 'Unknown')}
    - Macro Trend: {tech_data.get('Trend', 'Unknown')} (50-Day SMA vs 200-Day SMA)
    - Short Interest: {tech_data.get('Short_Interest', 'Unknown')} (High short interest = squeeze potential)
    - Analyst Consensus: {tech_data.get('Analyst_Rating', 'Unknown')} (Target: {tech_data.get('Analyst_Target', 'Unknown')})
    - Next Earnings Date: {tech_data.get('Next_Earnings', 'Unknown')} (Watch for IV crush)
    - ATR (Average True Range): {tech_data.get('ATR_14', 'Unknown')}
    - VWAP: {tech_data.get('VWAP', 'Unknown')}
    - Bollinger Bands: Upper {tech_data.get('BB_Upper', 'Unknown')} / Lower {tech_data.get('BB_Lower', 'Unknown')}
    - IV Rank / Percentile: {tech_data.get('IV_Rank', 'Unknown')} / {tech_data.get('IV_Percentile', 'Unknown')} (If IV Rank is high (>70%), options are expensive; prefer selling options or credit spreads. If low (<30%), options are cheap; prefer buying options.)
    - Institutional Accumulation (VPA): {tech_data.get('Institutional_Accumulation', 'Unknown')} (Bullish Accumulation means institutions are buying on heavy volume; Bearish Distribution means they are dumping.)
    
    The following anomalous options activity was detected:
{anomalies_str}
    
    Recent Headlines for {ticker}:
    {', '.join(headlines)}
    
    REFERENCE MATHEMATICAL TARGETS (Calculated from entry prices):
    If your chosen action is BUY CALLS:
      - Entry CALL Option Price: ${call_price:.2f}
      - Target Take Profit (+40%): "Option ${tp_call:.2f}"
      - Target Stop Loss (-20%): "Option ${sl_call:.2f}"
    If your chosen action is BUY PUTS:
      - Entry PUT Option Price: ${put_price:.2f}
      - Target Take Profit (+40%): "Option ${tp_put:.2f}"
      - Target Stop Loss (-20%): "Option ${sl_put:.2f}"
    If your chosen action is SELL PUTS:
      - Entry PUT Option Price: ${put_price:.2f}
      - Target Take Profit (90% profit): "Option ${tp_sell_put:.2f}"
      - Target Stop Loss (100% loss): "Option ${sl_sell_put:.2f}"
    If your chosen action is BUY SHARES or SHORT SHARES:
      - Entry Stock Price: ${stock_price:.2f}
      - Target Take Profit (+3%): "Stock ${tp_stock_3:.2f}"
      - Target Stop Loss (-2%): "Stock ${sl_stock_2:.2f}"
      
    CRITICAL INSTRUCTIONS:
    - {constraint_str}
    1. Look at the Type of the anomalies above. Massive unusual volume often indicates institutional front-running BEFORE news breaks or technicals shift.
    2. If the anomalies are predominantly PUTs, strongly consider bearish actions. If they are CALLs, strongly consider bullish actions.
    3. CONFLUENCE FILTER: For a BUY trade, the news sentiment and the primary options anomaly must align (e.g. positive news + CALL anomalies). If they conflict, choose 'AVOID' (as it may be a hedge).
    4. IV RANK RULES: If IV Rank is high (>60%), avoid buying straight CALLs or PUTs due to theta decay and IV crush. Under bullish conditions with high IV, recommend 'SELL PUTS' to collect premium; otherwise, choose 'AVOID'.
    5. TREND ALIGNMENT: Avoid buying CALLS in a strong downtrend (50 SMA < 200 SMA) unless RSI is extremely oversold (<30). Avoid buying PUTS in a strong uptrend (50 SMA > 200 SMA) unless RSI is extremely overbought (>70).
    6. SELECTIVITY: If the setup lacks multi-factor confluence, default to 'AVOID'. Be extremely selective.
    
    Return ONLY a valid JSON object with the keys:
    - 'action': 'BUY CALLS', 'BUY PUTS', 'BUY SHARES', 'SHORT SHARES', 'SELL PUTS', 'SELL SHARES', or 'AVOID'
    - 'take_profit': 'Use the absolute value provided in the REFERENCE MATHEMATICAL TARGETS corresponding to your chosen action. Use "N/A" if action is AVOID.'
    - 'stop_loss': 'Use the absolute value provided in the REFERENCE MATHEMATICAL TARGETS corresponding to your chosen action. Use "N/A" if action is AVOID.'
    - 'reason': 'a concise 1-2 sentence explanation combining the news, technicals, and specific CALL/PUT anomalies to support this action'
    """
    
    try:
        client = ollama.Client(timeout=180.0)
        response = client.chat(
            model=model,
            messages=[{'role': 'user', 'content': prompt}],
            format='json',
            options={
                'temperature': 0.3,
                'num_ctx': 8192
            }
        )
        result = json.loads(response['message']['content'])
        
        # Programmatic Predominance Rule Enforcement
        action = result.get("action", "AVOID")
        allowed_actions = ['BUY CALLS', 'BUY PUTS', 'BUY SHARES', 'SHORT SHARES', 'SELL PUTS', 'SELL SHARES', 'AVOID']
        violation_msg = ""
        
        if call_premium > 1.5 * put_premium:
            allowed_actions = ['BUY CALLS', 'SELL PUTS', 'BUY SHARES', 'AVOID']
            violation_msg = f"bullish predominance rule (CALL Premium ${call_premium:,.2f} > 1.5 * PUT Premium ${put_premium:,.2f})"
        elif put_premium > 1.5 * call_premium:
            allowed_actions = ['BUY PUTS', 'SHORT SHARES', 'AVOID']
            violation_msg = f"bearish predominance rule (PUT Premium ${put_premium:,.2f} > 1.5 * CALL Premium ${call_premium:,.2f})"
            
        if action not in allowed_actions:
            result["action"] = "AVOID"
            result["take_profit"] = "N/A"
            result["stop_loss"] = "N/A"
            override_msg = f"[Programmatic Override: AI recommended '{action}' which violates the {violation_msg}]"
            result["reason"] = f"{override_msg} {result.get('reason', '')}"
            
        return result
    except Exception as e:
        return {"action": "ERROR", "reason": f"AI Error: {str(e)}"}

def publish_to_wordpress(results, ai_log):
    """Publishes the HTML fragment directly to a WordPress page via REST API with premium UI."""
    import requests
    import urllib3
    
    WP_URL = 'https://quarx.ca/index.php?rest_route=/wp/v2/pages/601'
    WP_USERNAME = 'REDACTED_WP_USER'
    WP_APP_PASSWORD = 'REDACTED_WP_APP_PASSWORD'
    console.print('[cyan]Publishing interactive dashboard to WordPress (quarx.ca/?page_id=601)...[/cyan]')
    
    css = """
    <style>
        .ai-trader-dashboard { font-family: 'Inter', system-ui, sans-serif; background-color: #0f172a; color: #f8fafc; padding: 20px; border-radius: 12px; }
        .ai-trader-dashboard h2 { color: #38bdf8; font-size: 24px; margin-bottom: 16px; border-bottom: 1px solid #334155; padding-bottom: 8px; }
        .ai-table-wrapper { overflow-x: auto; background: #1e293b; border-radius: 8px; box-shadow: 0 4px 6px -1px rgb(0 0 0 / 0.1); margin-bottom: 32px; }
        .ai-trader-table { width: 100%; border-collapse: collapse; text-align: left; font-size: 14px; }
        .ai-trader-table th { background-color: #0f172a; color: #94a3b8; font-weight: 600; padding: 12px 16px; text-transform: uppercase; letter-spacing: 0.05em; font-size: 12px; }
        .ai-trader-table td { padding: 12px 16px; border-bottom: 1px solid #334155; }
        .ai-trader-table tr:hover { background-color: #334155; }
        .badge-buy { background-color: #059669; color: #fff; padding: 4px 8px; border-radius: 4px; font-weight: bold; font-size: 12px; }
        .badge-sell { background-color: #dc2626; color: #fff; padding: 4px 8px; border-radius: 4px; font-weight: bold; font-size: 12px; }
        .badge-avoid { background-color: #d97706; color: #fff; padding: 4px 8px; border-radius: 4px; font-weight: bold; font-size: 12px; }
        .ticker-highlight { color: #38bdf8; font-weight: bold; }
        .ai-reason { color: #cbd5e1; font-size: 13px; line-height: 1.4; }
    </style>
    """
    
    import pytz
    est_tz = pytz.timezone("US/Eastern")
    current_time = datetime.datetime.now(est_tz).strftime("%Y-%m-%d %I:%M:%S %p")
    
    html_content = f"<div class='ai-trader-dashboard'>{css}"
    html_content += f"""
    <div style='background: #1e293b; border: 1px solid #334155; border-radius: 8px; padding: 12px 16px; margin-bottom: 24px; display: flex; justify-content: space-between; align-items: center; font-size: 13px; color: #94a3b8;'>
        <div>🤖 <strong>AI Options Conviction Engine</strong></div>
        <div>📅 Last Run: <span style='color: #38bdf8; font-weight: bold;'>{current_time} EST</span></div>
    </div>
    """
    html_content += "<h2>🤖 AI High-Conviction Trades</h2>"
    html_content += "<div class='ai-table-wrapper'><table class='ai-trader-table'>"
    html_content += "<tr><th>Ticker</th><th>Stock Price</th><th>Strike</th><th>Option Price</th><th>Action</th><th>Target TP/SL</th><th>Reasoning (FinBERT + Llama3)</th><th>Expiry</th></tr>"
    
    for r in ai_log:
        opt_price = r.get('Last Price', 0)
        if r.get('Bid', 0) > 0 and r.get('Ask', 0) > 0:
            opt_price = (r.get('Bid', 0) + r.get('Ask', 0)) / 2
            
        action = r.get('ai_action', 'AVOID')
        badge_class = "badge-avoid"
        if "BUY" in action: badge_class = "badge-buy"
        elif "SHORT" in action or "SELL" in action: badge_class = "badge-sell"
            
        tp_sl_html = f"<div style='font-size: 11px; font-weight: 500;'><span style='color: #10b981;'>TP: {r.get('take_profit', 'N/A')}</span><br><span style='color: #f87171;'>SL: {r.get('stop_loss', 'N/A')}</span></div>"
        
        html_content += f"<tr>"
        html_content += f"<td><span class='ticker-highlight'>{r['Ticker']}</span></td>"
        html_content += f"<td>${r.get('Stock Price', 0):.2f}</td>"
        html_content += f"<td>${r.get('Strike', 0):.2f}</td>"
        html_content += f"<td>${opt_price:.2f}</td>"
        html_content += f"<td><span class='{badge_class}'>{action}</span></td>"
        html_content += f"<td>{tp_sl_html}</td>"
        html_content += f"<td><div class='ai-reason'>{r['ai_reason']}</div></td>"
        html_content += f"<td>{r['Exp']}</td>"
        html_content += f"</tr>"
    html_content += "</table></div>"
    
    html_content += "<h2>🔥 Unusual Options Volume (Whale Activity)</h2>"
    html_content += "<div class='ai-table-wrapper'><table class='ai-trader-table'>"
    html_content += "<tr><th>Ticker</th><th>Premium</th><th>Type</th><th>Strike</th><th>Volume/OI</th><th>Delta</th><th>Gamma</th><th>Theta</th><th>Earnings</th></tr>"
    for r in results[:30]:
        premium_str = f"${r.get('Premium', 0):,.0f}"
        exec_type = r.get('Execution', 'UNKNOWN')
        type_color = "#059669" if r['Type'] == 'CALL' else "#dc2626"
        html_content += f"<tr>"
        html_content += f"<td><span class='ticker-highlight'>{r['Ticker']}</span></td>"
        html_content += f"<td style='color: #eab308; font-weight: bold;'>{premium_str}</td>"
        html_content += f"<td style='color: {type_color}; font-weight: bold;'>{r['Type']}</td>"
        html_content += f"<td>${r['Strike']:.2f}</td>"
        html_content += f"<td>{r['Volume']} / {r['OI']} <br><span style='color: #ef4444; font-size: 11px;'>({r['Vol/OI']}x)</span></td>"
        html_content += f"<td>{r.get('Delta', 'N/A')}</td>"
        html_content += f"<td>{r.get('Gamma', 'N/A')}</td>"
        html_content += f"<td>{r.get('Theta', 'N/A')}</td>"
        html_content += f"<td>{r.get('Earnings', 'Unknown')}</td>"
        html_content += f"</tr>"
    html_content += "</table></div>"
    
    html_content += "</div>" # close ai-trader-dashboard
    
    wp_block_content = f'<!-- wp:html -->\n{html_content}\n<!-- /wp:html -->'
    data = {'content': wp_block_content}
    
    try:
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        response = requests.post(WP_URL, json=data, auth=(WP_USERNAME, WP_APP_PASSWORD), verify=False, timeout=30)
        response.raise_for_status()
        console.print('[bold green]Successfully updated WordPress dashboard! (https://quarx.ca/?page_id=601)[/bold green]')
    except Exception as e:
        response_text = getattr(response, 'text', '') if 'response' in locals() else 'No response object'
        console.print(f'[bold red]Error publishing to WordPress: {e}\\nResponse body: {response_text}[/bold red]')

def main():
    parser = argparse.ArgumentParser(description="AI Options Scanner")
    parser.add_argument("--source", type=str, choices=['default', 'nasdaq', 'watchlist'], default='default', 
                        help="Choose ticker source: 'default' (S&P 1500), 'nasdaq' (All 8000+ US stocks), or 'watchlist' (my_tickers.txt)")
    parser.add_argument("--ai_limit", type=int, default=20,
                        help="Number of top unique anomalies to run through AI sentiment analysis (default: 20)")
    parser.add_argument("--max_price", type=float, default=100.0,
                        help="Maximum options price to scan (default: 100.0 for contract cost < $10,000)")
    parser.add_argument("--llm_model", type=str, default="llama3",
                        help="Local LLM model name for Ollama (default: llama3)")
    args = parser.parse_args()

    console.print("\n[bold]🤖 AI Options Scanner (Market Sentiment + Volume Anomalies) 🤖[/bold]")
    console.print(f"[dim]Scanning the market for unusual volume, then using Llama3 to analyze the top {args.ai_limit} anomalies.[/dim]\n")
    
    if args.source == 'nasdaq':
        tickers = get_nasdaq_tickers()
    elif args.source == 'watchlist':
        tickers = []
        if os.path.exists('/Users/alok/Documents/GitHub/AI_trader/my_tickers.txt'):
            try:
                with open('/Users/alok/Documents/GitHub/AI_trader/my_tickers.txt', 'r') as f:
                    tickers = [line.strip().upper() for line in f if line.strip() and not line.startswith('#')]
            except Exception as e:
                console.print(f"[yellow]Could not read my_tickers.txt: {e}[/yellow]")
        if not tickers:
            console.print("[yellow]my_tickers.txt not found or empty. Falling back to S&P 1500.[/yellow]")
            tickers = get_dynamic_tickers()
    else:
        tickers = get_dynamic_tickers()
        
    if not tickers:
        return
        
    console.print(f"Loaded {len(tickers)} major market tickers. Scanning for insider-like activity...\n", style="green")
    
    results = scan_market(tickers, max_price=args.max_price)
    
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
    table.add_column("Scan Time", style="dim", justify="center")
    table.add_column("Ticker", style="bold cyan")
    table.add_column("Stock Price", justify="right", style="cyan")
    table.add_column("Type", style="bold magenta")
    table.add_column("Strategy", justify="center", style="bold green")
    table.add_column("Expiry", style="yellow")
    table.add_column("Earnings", style="cyan")
    table.add_column("Strike", style="green")
    table.add_column("Wait/Exec", style="bold white")
    table.add_column("Premium", justify="right", style="bold yellow")
    table.add_column("Volume", justify="right")
    table.add_column("OI", justify="right")
    table.add_column("Vol/OI Ratio", justify="right", style="bold red")
    table.add_column("Option Price", justify="right")
    table.add_column("Implied Vol.", justify="right")
    
    for r in results[:50]:
        premium_str = f"${r['Premium']:,.0f}"
        scan_timestamp = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        opt_price = r.get('Last Price', 0)
        if r.get('Bid', 0) > 0 and r.get('Ask', 0) > 0:
            opt_price = (r.get('Bid', 0) + r.get('Ask', 0)) / 2
            
        table.add_row(
            scan_timestamp,
            r["Ticker"], f"${r.get('Stock Price', 0.0):.2f}", r["Type"], r["Strategy"], r["Exp"], r.get("Earnings", "Unknown"), f"${r['Strike']:.2f}", 
            r.get("Execution", "UNKNOWN"), premium_str, str(r["Volume"]), str(r["OI"]), f"{r['Vol/OI']}x", 
            f"${opt_price:.2f}", r["IV"]
        )
        
    console.print("\n")
    console.print(table)
    
    # AI Sentiment Analysis on Top Unique Tickers
    top_20 = []
    seen_for_top = set()
    for r in results:
        if r["Ticker"] not in seen_for_top:
            seen_for_top.add(r["Ticker"])
            top_20.append(r)
            if len(top_20) == args.ai_limit:
                break
    
    # --- Deferred Whale Detection: Only run on the final top picks ---
    console.print(f"\n[bold cyan]🐋 Running whale/drip detection on top {len(top_20)} anomalies...[/bold cyan]")
    whale_tickers_done = set()
    for r in top_20:
        ticker = r["Ticker"]
        if ticker in whale_tickers_done:
            continue
        whale_tickers_done.add(ticker)
        # Detect whale prints for ALL results of this ticker (not just the top entry)
        for res_item in results:
            if res_item["Ticker"] == ticker and res_item.get("Execution") == "PENDING":
                cs = res_item.get("ContractSymbol", "")
                if cs:
                    res_item["Execution"] = detect_whale_print(cs)
                else:
                    res_item["Execution"] = "UNKNOWN"
    # Mark any remaining PENDING entries as UNKNOWN (not in top picks)
    for r in results:
        if r.get("Execution") == "PENDING":
            r["Execution"] = "UNKNOWN"
                
    console.print(f"\n[bold magenta]🧠 Running AI Market Analysis on Top {args.ai_limit} Unique Anomalies ({args.llm_model})...[/bold magenta]")
    
    ai_table = Table(title=f"🤖 AI Trade Suggestions (Top {args.ai_limit})", show_lines=True)
    ai_table.add_column("Ticker", style="bold cyan")
    ai_table.add_column("Stock Price", style="cyan")
    ai_table.add_column("Strike", style="green")
    ai_table.add_column("Option Price", style="magenta")
    ai_table.add_column("Expiry", style="yellow")
    ai_table.add_column("Earnings", style="cyan")
    ai_table.add_column("Anomaly", justify="left")
    ai_table.add_column("AI Action", justify="center", style="bold")
    ai_table.add_column("AI Reasoning", justify="left")
    
    ai_log = []
    
    # Extract unique tickers from top 20 anomalies
    top_20_tickers = list({r["Ticker"]: True for r in top_20}.keys())
    ticker_groups = {t: [] for t in top_20_tickers}
    
    for r in top_20:
        ticker_groups[r["Ticker"]].append(r)
        
    ticker_ai_actions = {}
    for ticker in track(top_20_tickers, description="Asking AI for directional biases..."):
        anomalies = [a for a in results if a["Ticker"] == ticker] # Get all anomalies for the top tickers to paint a full picture
        stock_price = anomalies[0].get('Stock Price', 0.0) if anomalies else 0.0
        headlines = fetch_headlines(ticker)
        tech_data = fetch_technical_data(ticker)
        ai_suggestion = get_ai_trade_idea(args.llm_model, ticker, stock_price, anomalies, headlines, tech_data)
        ticker_ai_actions[ticker] = ai_suggestion
        time.sleep(2) # 2-second delay between tickers to avoid Yahoo Finance rate limiting
        
    seen_tickers = set()
    for r in top_20:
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
            
        # Determine target option type based on recommended action
        target_type = None
        if "CALL" in action:
            target_type = "CALL"
        elif "PUT" in action:
            target_type = "PUT"
            
        matching_r = r
        if target_type:
            matches = [a for a in results if a["Ticker"] == ticker and a["Type"] == target_type]
            if matches:
                matching_r = matches[0]

        stock_price = matching_r.get('Stock Price', 0.0)
        stock_price_str = f"${stock_price:.2f}"
        expiry_str = matching_r['Exp']
        strike_val = matching_r['Strike']
        opt_price = matching_r.get('Last Price', 0)
        if matching_r.get('Bid', 0) > 0 and matching_r.get('Ask', 0) > 0:
            opt_price = (matching_r.get('Bid', 0) + matching_r.get('Ask', 0)) / 2
        anomaly_str = f"[bold]{matching_r['Type']}[/bold]\nVol/OI: {matching_r['Vol/OI']}x"
        ai_table.add_row(
            matching_r["Ticker"], 
            stock_price_str, 
            f"${strike_val:.2f}", 
            f"${opt_price:.2f}", 
            expiry_str, 
            matching_r.get("Earnings", "Unknown"), 
            anomaly_str, 
            action_colored, 
            reason
        )
        
        ai_log_entry = matching_r.copy()
        ai_log_entry["ai_action"] = action
        ai_log_entry["ai_reason"] = reason
        ai_log_entry["take_profit"] = ai_suggestion.get("take_profit", "N/A")
        ai_log_entry["stop_loss"] = ai_suggestion.get("stop_loss", "N/A")
        import pytz
        est_tz = pytz.timezone("US/Eastern")
        ai_log_entry["scan_time"] = datetime.datetime.now(est_tz).strftime("%Y-%m-%d %H:%M:%S")
        ai_log.append(ai_log_entry)
        
    console.print("\n")
    console.print(ai_table)
    
    try:
        conn = sqlite3.connect("trading_log.db", timeout=30.0)
        import pytz
        est_tz = pytz.timezone("US/Eastern")
        current_time = datetime.datetime.now(est_tz).strftime("%Y-%m-%d %H:%M:%S")
        
        for r in results[:50]:
            r["scan_time"] = current_time
        # Save ONLY the Top 50 results into unusual_options to prevent DB bloat
        df_results = pd.DataFrame(results[:50])
        unusual_cols = ["Ticker", "Stock Price", "Type", "Exp", "Strike", "Volume", "OI", 
                        "Vol/OI", "Last Price", "IV", "Execution", "scan_time", 
                        "Premium", "Strategy", "Delta", "Gamma", "Theta"]
        df_results = df_results[[c for c in unusual_cols if c in df_results.columns]]
        df_results.to_sql("unusual_options", conn, if_exists="append", index=False)
        
        df_ai = pd.DataFrame(ai_log)
        ai_cols = ["Ticker", "Stock Price", "Type", "Exp", "Strike", "Volume", "OI", 
                   "Vol/OI", "Last Price", "IV", "Execution", "ai_action", "ai_reason", 
                   "scan_time", "Premium", "Strategy", "take_profit", "stop_loss"]
        df_ai = df_ai[[c for c in ai_cols if c in df_ai.columns]]
        df_ai.to_sql("ai_options_analysis", conn, if_exists="append", index=False)
        
        conn.close()
        console.print("[green]Successfully saved results to 'unusual_options' and 'ai_options_analysis' in trading_log.db.[/green]")
    except Exception as e:
        console.print(f"[red]Failed to save to database: {e}[/red]")
        
    # Publish the results to WordPress
    try:
        publish_to_wordpress(results, ai_log)
    except Exception as e:
        console.print(f"[red]Failed to trigger WordPress publish: {e}[/red]")

if __name__ == "__main__":
    try:
        main()
    finally:
        import os
        os._exit(0)
