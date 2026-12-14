import os
import py_compile
import re
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def test_all_python_files_compile():
    py_files = list(ROOT.glob("*.py")) + list((ROOT / "tests").glob("*.py"))
    assert len(py_files) > 0
    for f in py_files:
        py_compile.compile(str(f), doraise=True)


def test_no_hardcoded_secrets_or_insecure_tls_or_sigalrm():
    forbidden_patterns = [
        (r"Daoy\s+jA3E", "Hardcoded WordPress password found"),
        (r"alok572@gmail\.com", "Hardcoded email credential found"),
        (r"quarx\.ca", "Hardcoded external WordPress URL found"),
        (r"verify\s*=\s*False", "Insecure TLS verify=False found"),
        (r"signal\.alarm\(", "Unix-only signal.alarm found (breaks Windows)"),
        (r"signal\.signal\(\s*signal\.SIGALRM", "Unix-only signal.SIGALRM handler found (breaks Windows)"),
    ]
    for f in ROOT.glob("*.py"):
        content = f.read_text(encoding="utf-8", errors="ignore")
        for pattern, msg in forbidden_patterns:
            assert not re.search(pattern, content), f"{msg} in {f.name}"


def test_gitignore_protects_tokens_and_env():
    gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
    for entry in ["questrade_token.json", ".env", "*.db", "__pycache__/"]:
        assert entry in gitignore, f"{entry} missing from .gitignore"


def test_watchdog_timer_windows_compatible():
    from runtime_utils import cancel_watchdog_timer, start_watchdog_timer

    t = start_watchdog_timer(60, "test")
    assert t.daemon is True
    cancel_watchdog_timer(t)


def test_contract_anomaly_score_ordering():
    from providers import UnderlyingSnapshot
    from scoring import classify_underlying_context, compute_contract_anomaly_score

    low_score = compute_contract_anomaly_score(
        volume=100, open_interest=1000, premium=5000.0, bid=0.80, ask=1.00
    )
    high_score = compute_contract_anomaly_score(
        volume=5000, open_interest=200, premium=2_500_000.0, bid=4.95, ask=5.00
    )
    assert 0.0 <= low_score < high_score <= 100.0

    quiet = UnderlyingSnapshot(ticker="AAPL", relative_volume=0.85)
    elevated = UnderlyingSnapshot(ticker="AAPL", relative_volume=1.5)
    hot = UnderlyingSnapshot(ticker="AAPL", relative_volume=2.4)
    assert classify_underlying_context(quiet) == "QUIET_UNDERLYING"
    assert classify_underlying_context(elevated) == "ELEVATED_UNDERLYING"
    assert classify_underlying_context(hot) == "HIGH_REL_VOL"


def test_dashboard_query_helpers(tmp_path, monkeypatch):
    import dashboard_api

    db_path = tmp_path / "test_dash.db"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE unusual_options (Ticker TEXT, AnomalyScore REAL)")
    conn.execute("INSERT INTO unusual_options VALUES ('NVDA', 88.5)")
    conn.commit()
    conn.close()

    monkeypatch.setattr(dashboard_api, "DB_NAME", str(db_path))
    rows = dashboard_api._query_rows("SELECT * FROM unusual_options")
    assert len(rows) == 1
    assert rows[0]["Ticker"] == "NVDA"
    assert rows[0]["AnomalyScore"] == 88.5


def test_paper_trading_100x_multiplier_and_config(tmp_path):
    pd = pytest.importorskip("pandas")
    import paper_trader

    contracts, cost = paper_trader.calculate_option_position_size(
        entry_price=2.50, target_allocation=3000.0, available_cash=50000.0
    )
    assert contracts == 12
    assert cost == pytest.approx(3000.0)

    # Cannot buy fractional contracts when 1 contract costs $5,000 > $3,000 budget
    contracts_zero, cost_zero = paper_trader.calculate_option_position_size(
        entry_price=50.0, target_allocation=3000.0, available_cash=50000.0
    )
    assert contracts_zero == 0
    assert cost_zero == 0.0

    cfg = paper_trader.PaperTradingConfig(
        db_name=str(tmp_path / "unused.db"),
        starting_balance=50000.0,
        position_size_pct=0.10,
        max_open_positions=5,
    )
    signals = pd.DataFrame(
        [
            {
                "time": pd.Timestamp("2026-12-10T14:00:00Z"),
                "ticker": "MSFT",
                "entry_price": 2.00,
                "signal": "BUY CALLS",
                "asset_type": "option",
                "opt_type": "CALL",
                "opt_strike": 450.0,
                "opt_exp": "2027-01-15",
            }
        ]
    )
    # 10% of $50,000 = $5,000 -> 25 contracts @ $2.00 * 100 = $5,000
    # If current price is $2.50 (below +50% TP), position value = 25 * 2.50 * 100 = $6,250
    result = paper_trader.run_simulation(
        config=cfg,
        signals=signals,
        stock_price_fn=lambda t: 450.0,
        option_price_fn=lambda t, ot, s, e: 2.50,
    )
    assert result["cash"] == pytest.approx(45000.0)
    assert result["total_portfolio_value"] == pytest.approx(51250.0)
    assert result["gain"] == pytest.approx(1250.0)


def test_independent_options_scanning_preserves_all_contracts():
    pd = pytest.importorskip("pandas")
    pytest.importorskip("yfinance")
    import ai_options_scanner
    from providers import OptionChainData, OptionsDataProvider, UnderlyingSnapshot

    class MockQuietProvider(OptionsDataProvider):
        name = "mock"
        data_granularity = "chain_snapshot"
        supports_trade_level_flow = False

        def get_underlying_snapshot(self, ticker):
            # Underlying is QUIET (relative_volume = 0.7), yet options must still be scanned!
            return UnderlyingSnapshot(ticker=ticker, price=100.0, relative_volume=0.7)

        def get_expirations(self, ticker):
            return ["2027-01-15"]

        def get_option_chain(self, ticker, expiration):
            calls = pd.DataFrame(
                [
                    {
                        "contractSymbol": "TEST270115C00105000",
                        "strike": 105.0,
                        "lastPrice": 2.0,
                        "bid": 1.95,
                        "ask": 2.05,
                        "volume": 1200,
                        "openInterest": 200,
                        "impliedVolatility": 0.35,
                    },
                    {
                        "contractSymbol": "TEST270115C00110000",
                        "strike": 110.0,
                        "lastPrice": 1.2,
                        "bid": 1.15,
                        "ask": 1.25,
                        "volume": 900,
                        "openInterest": 150,
                        "impliedVolatility": 0.38,
                    },
                ]
            )
            return OptionChainData(expiration=expiration, calls=calls, puts=pd.DataFrame())

    results = ai_options_scanner.analyze_ticker("TEST", provider=MockQuietProvider())
    assert len(results) == 2
    assert all(r["UnderlyingContext"] == "QUIET_UNDERLYING" for r in results)
    assert all(r["AnomalyScore"] > 0 for r in results)


def test_lead_lag_analysis(tmp_path):
    pd = pytest.importorskip("pandas")
    import lead_lag_analysis

    db_path = tmp_path / "ll.db"
    conn = sqlite3.connect(db_path)
    df = pd.DataFrame(
        [
            {
                "Ticker": "AAPL",
                "Stock Price": 100.0,
                "UnderlyingContext": "QUIET_UNDERLYING",
                "Type": "CALL",
                "AnomalyScore": 82.0,
                "scan_time": "2026-11-02 10:00:00",
            }
        ]
    )
    df.to_sql("unusual_options", conn, index=False)
    conn.close()

    dates = pd.date_range("2026-11-02", periods=12, freq="B")
    closes = [100, 101, 102, 103, 104, 105, 106, 107, 108, 109, 110, 111]
    hist = pd.DataFrame({"Close": closes}, index=dates)

    out = lead_lag_analysis.run_lead_lag_analysis(
        db_name=str(db_path),
        horizons=(1, 3, 5, 10),
        move_threshold_pct=2.0,
        history_fetcher=lambda t, s: hist,
        persist=True,
    )
    assert len(out["records"]) == 1
    assert out["records"][0]["fwd_ret_5d_pct"] == pytest.approx(5.0)
    assert out["summary"]["QUIET_UNDERLYING"]["hit_rate_5d_pct"] == pytest.approx(100.0)
