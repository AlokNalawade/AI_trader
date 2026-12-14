import os
import requests
import json
import re
from datetime import datetime, timedelta

TOKEN_FILE = "questrade_token.json"

def save_token(access_token, api_server, refresh_token):
    with open(TOKEN_FILE, "w") as f:
        json.dump({
            "access_token": access_token,
            "api_server": api_server,
            "refresh_token": refresh_token
        }, f)

def load_token():
    if not os.path.exists(TOKEN_FILE):
        return None
    with open(TOKEN_FILE, "r") as f:
        return json.load(f)

def refresh_questrade_token(refresh_token):
    # Questrade refresh URL
    url = f"https://login.questrade.com/oauth2/token?grant_type=refresh_token&refresh_token={refresh_token}"
    resp = requests.post(url, timeout=15)
    resp.raise_for_status()
    data = resp.json()
    save_token(data['access_token'], data['api_server'], data['refresh_token'])
    return data

def get_auth_headers():
    token_data = load_token()
    if not token_data:
        raise ValueError("Questrade not authenticated. Please run the setup.")
    return {"Authorization": f"Bearer {token_data['access_token']}"}, token_data['api_server']

def _get(endpoint, params=None):
    headers, server = get_auth_headers()
    url = f"{server}{endpoint}"
    resp = requests.get(url, headers=headers, params=params, timeout=15)
    
    if resp.status_code == 401:
        # Token expired, try to refresh
        token_data = load_token()
        refresh_questrade_token(token_data['refresh_token'])
        headers, server = get_auth_headers()
        url = f"{server}{endpoint}"
        resp = requests.get(url, headers=headers, params=params, timeout=15)
        
    resp.raise_for_status()
    return resp.json()

def parse_yf_option_symbol(symbol):
    match = re.match(r'^([A-Z]+)(\d{2})(\d{2})(\d{2})([CP])(\d{8})$', symbol)
    if not match: 
        return None
    ticker, yy, mm, dd, cp, strike = match.groups()
    strike_price = int(strike) / 1000.0
    expiry = f"20{yy}-{mm}-{dd}"
    option_type = "Call" if cp == "C" else "Put"
    return ticker, expiry, option_type, strike_price

def get_symbol_id(ticker):
    data = _get("v1/symbols/search", params={"prefix": ticker})
    symbols = data.get("symbols", [])
    for s in symbols:
        if s['symbol'] == ticker and s['securityType'] == 'Stock':
            return s['symbolId']
    return None

def get_option_id(stock_id, expiry, option_type, strike_price):
    # Fetch option chain for the stock
    data = _get(f"v1/symbols/{stock_id}/options")
    option_chain = data.get("optionChain", [])
    
    for chain in option_chain:
        if chain['expiryDate'].startswith(expiry):
            for opt in chain.get('chainPerRoot', [])[0].get('chainPerStrikePrice', []):
                if float(opt['strikePrice']) == strike_price:
                    if option_type == "Call":
                        return opt['callSymbolId']
                    else:
                        return opt['putSymbolId']
    return None

def get_1m_candles(symbol_id):
    # Get today's start and end time in ISO-8601
    now = datetime.now()
    start_time = now.replace(hour=9, minute=30, second=0, microsecond=0).isoformat() + "-04:00"
    end_time = now.replace(hour=16, minute=0, second=0, microsecond=0).isoformat() + "-04:00"
    
    data = _get(f"v1/markets/candles/{symbol_id}", params={
        "startTime": start_time,
        "endTime": end_time,
        "interval": "OneMinute"
    })
    return data.get("candles", [])

def check_candle_volume_concentration(yf_option_symbol):
    """
    Classify 1-minute option candle volume concentration.

    NOTE: This measures intraday 1-minute candle volume concentration
    (whether >= 50% of observed volume occurred in a single 1-minute bar).
    It is NOT trade-by-trade sweep detection; reliable sweep classification
    requires tick/trade-level execution data with bid/ask aggressor flags.
    """
    try:
        parsed = parse_yf_option_symbol(yf_option_symbol)
        if not parsed:
            return "UNKNOWN"
        ticker, expiry, option_type, strike_price = parsed

        stock_id = get_symbol_id(ticker)
        if not stock_id:
            return "UNKNOWN"

        opt_id = get_option_id(stock_id, expiry, option_type, strike_price)
        if not opt_id:
            return "UNKNOWN"

        candles = get_1m_candles(opt_id)
        if not candles:
            return "UNKNOWN"

        total_vol = sum(c['volume'] for c in candles)
        if total_vol == 0:
            return "UNKNOWN"

        max_vol = max(c['volume'] for c in candles)

        if max_vol / total_vol >= 0.5:
            return "1M_CONCENTRATED"
        return "1M_DISTRIBUTED"

    except Exception:
        return "UNKNOWN"


def check_whale_or_drip(yf_option_symbol):
    """Backward-compatible alias for check_candle_volume_concentration."""
    return check_candle_volume_concentration(yf_option_symbol)

if __name__ == "__main__":
    print("Welcome to the Questrade API Setup!")
    print("Go to your Questrade Account -> App Hub -> Personal Access Tokens.")
    print("Generate a token and paste it here.")
    refresh_token = input("Enter your Questrade Refresh Token: ").strip()
    
    try:
        data = refresh_questrade_token(refresh_token)
        print("✅ Authentication successful! Token saved to questrade_token.json")
    except Exception as e:
        print(f"❌ Authentication failed: {e}")
