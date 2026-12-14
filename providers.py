"""
Market data provider interface for AI_trader.

Designing against OptionsDataProvider keeps Yahoo Finance chain snapshots
decoupled from scanning/scoring logic so a real-time or trade-level provider
can be plugged in later without rewriting the pipeline.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass
import os
from typing import Any, List, Optional

import numpy as np


@dataclass
class UnderlyingSnapshot:
    """Baseline underlying equity metrics used for context and lead/lag analysis."""

    ticker: str
    price: float = 0.0
    volume: float = 0.0
    avg_volume_20d: float = 0.0
    relative_volume: float = 1.0
    hist_vol_20d: float = 0.0
    trend: str = "Unknown"
    earnings_date: str = "Unknown"


@dataclass
class OptionChainData:
    """Normalized option chain snapshot for a single expiration."""

    expiration: str
    calls: Any
    puts: Any


class OptionsDataProvider(ABC):
    """Abstract provider interface for options and underlying market data."""

    name: str = "base"
    data_granularity: str = "chain_snapshot"
    supports_trade_level_flow: bool = False

    @abstractmethod
    def get_underlying_snapshot(self, ticker: str) -> UnderlyingSnapshot:
        """Fetch current underlying price, volume, and baseline metrics."""

    @abstractmethod
    def get_expirations(self, ticker: str) -> List[str]:
        """Return available option expiration dates (YYYY-MM-DD)."""

    @abstractmethod
    def get_option_chain(self, ticker: str, expiration: str) -> OptionChainData:
        """Return calls and puts DataFrames for an expiration."""

    def get_intraday_volume_profile(self, contract_symbol: str) -> str:
        """
        Return intraday candle volume concentration label if supported.
        Note: Candle concentration is NOT trade-by-trade sweep detection.
        """
        return "UNKNOWN"


class YahooFinanceProvider(OptionsDataProvider):
    """
    Free/local Yahoo Finance provider.
    Transparently reports chain-snapshot granularity (no trade-by-trade OPRA flow).
    """

    name = "yfinance"
    data_granularity = "chain_snapshot"
    supports_trade_level_flow = False

    def get_underlying_snapshot(self, ticker: str) -> UnderlyingSnapshot:
        import pandas as pd
        import yfinance as yf

        tk = yf.Ticker(ticker)
        price = 0.0
        volume = 0.0
        avg_vol_20d = 0.0
        rel_vol = 1.0
        hv_20d = 0.0
        trend = "Unknown"
        earnings_date = "Unknown"

        try:
            last_price = tk.fast_info["lastPrice"]
            if last_price and not pd.isna(last_price):
                price = float(last_price)
        except Exception:
            pass

        try:
            hist = tk.history(period="3mo")
            if not hist.empty:
                close = hist["Close"]
                if price <= 0:
                    price = float(close.iloc[-1])
                if "Volume" in hist.columns and not hist["Volume"].empty:
                    volume = float(hist["Volume"].iloc[-1])
                    avg_vol = hist["Volume"].tail(20).mean()
                    if avg_vol and not pd.isna(avg_vol) and avg_vol > 0:
                        avg_vol_20d = float(avg_vol)
                        rel_vol = round(volume / avg_vol_20d, 2)
                if len(close) >= 21:
                    log_ret = np.log(close / close.shift(1)).dropna()
                    if len(log_ret) >= 20:
                        hv_20d = round(float(log_ret.tail(20).std() * np.sqrt(252) * 100), 2)
                if len(close) >= 50:
                    sma_50 = float(close.rolling(50).mean().iloc[-1])
                    trend = "Bullish (>50 SMA)" if price > sma_50 else "Bearish (<50 SMA)"
        except Exception:
            pass

        try:
            cal = tk.calendar
            if cal and "Earnings Date" in cal and cal["Earnings Date"]:
                dates = cal["Earnings Date"]
                if isinstance(dates, list) and len(dates) > 0:
                    earnings_date = dates[0].strftime("%Y-%m-%d")
                elif hasattr(dates, "strftime"):
                    earnings_date = dates.strftime("%Y-%m-%d")
                else:
                    earnings_date = str(dates)
        except Exception:
            pass

        return UnderlyingSnapshot(
            ticker=ticker,
            price=round(price, 2) if price else 0.0,
            volume=volume,
            avg_volume_20d=avg_vol_20d,
            relative_volume=rel_vol,
            hist_vol_20d=hv_20d,
            trend=trend,
            earnings_date=earnings_date,
        )

    def get_expirations(self, ticker: str) -> List[str]:
        import yfinance as yf

        tk = yf.Ticker(ticker)
        return list(tk.options or [])

    def get_option_chain(self, ticker: str, expiration: str) -> OptionChainData:
        import pandas as pd
        import yfinance as yf

        tk = yf.Ticker(ticker)
        opt = tk.option_chain(expiration)
        return OptionChainData(
            expiration=expiration,
            calls=opt.calls if opt and opt.calls is not None else pd.DataFrame(),
            puts=opt.puts if opt and opt.puts is not None else pd.DataFrame(),
        )

    def get_intraday_volume_profile(self, contract_symbol: str) -> str:
        import yfinance as yf

        try:
            opt_tk = yf.Ticker(contract_symbol)
            hist = opt_tk.history(period="1d", interval="1m")
            if hist.empty or "Volume" not in hist.columns:
                return "UNKNOWN"
            total_vol = hist["Volume"].sum()
            if total_vol == 0:
                return "UNKNOWN"
            max_vol = hist["Volume"].max()
            if max_vol / total_vol >= 0.5:
                return "1M_CONCENTRATED"
            return "1M_DISTRIBUTED"
        except Exception:
            return "UNKNOWN"


class QuestradeEnhancedProvider(YahooFinanceProvider):
    """
    Uses Yahoo Finance for option-chain snapshots and Questrade 1-minute
    option-candle data for intraday volume concentration (still not trade-level).
    """

    name = "yfinance+questrade_1m"
    data_granularity = "chain_snapshot+1m_candles"
    supports_trade_level_flow = False

    def get_intraday_volume_profile(self, contract_symbol: str) -> str:
        if os.path.exists("questrade_token.json"):
            try:
                import questrade_api

                res = questrade_api.check_candle_volume_concentration(contract_symbol)
                if res != "UNKNOWN":
                    return res
            except Exception:
                pass
        return super().get_intraday_volume_profile(contract_symbol)


def get_default_provider() -> OptionsDataProvider:
    """Return the best available local provider within the $0-$15/month budget."""
    if os.path.exists("questrade_token.json"):
        return QuestradeEnhancedProvider()
    return YahooFinanceProvider()
