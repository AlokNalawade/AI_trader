import argparse
import datetime
import os
import sqlite3
from dataclasses import dataclass
from typing import Optional, Tuple

import pandas as pd
import pytz
from rich.console import Console
from rich.table import Table

console = Console()

OPTION_CONTRACT_MULTIPLIER = 100


@dataclass
class PaperTradingConfig:
    """Configurable paper-trading parameters (env-var and CLI overridable)."""

    db_name: str = os.getenv("AI_TRADER_DB", "trading_log.db")
    starting_balance: float = float(os.getenv("PAPER_STARTING_BALANCE", "100000.0"))
    position_size_pct: float = float(os.getenv("PAPER_POSITION_SIZE_PCT", "0.03"))
    max_open_positions: int = int(os.getenv("PAPER_MAX_OPEN_POSITIONS", "20"))
    option_multiplier: int = OPTION_CONTRACT_MULTIPLIER
    stock_tp_pct: float = float(os.getenv("PAPER_STOCK_TP_PCT", "50.0"))
    stock_sl_pct: float = float(os.getenv("PAPER_STOCK_SL_PCT", "-10.0"))
    option_tp_pct: float = float(os.getenv("PAPER_OPTION_TP_PCT", "50.0"))
    option_sl_pct: float = float(os.getenv("PAPER_OPTION_SL_PCT", "-25.0"))
    option_time_limit_days: int = int(os.getenv("PAPER_OPTION_TIME_LIMIT_DAYS", "5"))


def calculate_option_position_size(
    entry_price: float,
    target_allocation: float,
    available_cash: float,
    multiplier: int = OPTION_CONTRACT_MULTIPLIER,
) -> Tuple[int, float]:
    """
    Calculate integer number of option contracts and total cost basis.
    Each option contract represents `multiplier` (100) shares of the underlying.
    """
    if entry_price is None or entry_price <= 0 or target_allocation <= 0 or available_cash <= 0:
        return 0, 0.0
    contract_cost = entry_price * multiplier
    budget = min(target_allocation, available_cash)
    contracts = int(budget // contract_cost)
    if contracts < 1:
        return 0, 0.0
    return contracts, contracts * contract_cost


def calculate_position_value(pos: dict, current_price: float) -> float:
    """Calculate current dollar value of a stock or option position."""
    if pos["type"] == "option":
        return pos["contracts"] * current_price * pos.get("multiplier", OPTION_CONTRACT_MULTIPLIER)
    return pos["shares"] * current_price


def load_signals(db_name: str = "trading_log.db") -> pd.DataFrame:
    if not os.path.exists(db_name):
        return pd.DataFrame()

    conn = sqlite3.connect(db_name)

    try:
        equity_df = pd.read_sql_query(
            "SELECT timestamp as time, ticker, price_at_time as entry_price, action_suggested as signal, 'stock' as asset_type FROM daily_signals",
            conn,
        )
        equity_df = equity_df[equity_df["signal"].isin(["BUY", "SELL"])]
    except Exception:
        equity_df = pd.DataFrame()

    try:
        options_df = pd.read_sql_query(
            """
            SELECT scan_time as time, Ticker as ticker, "Last Price" as entry_price, ai_action as signal,
                   'option' as asset_type, Type as opt_type, Strike as opt_strike, Exp as opt_exp
            FROM ai_options_analysis
            """,
            conn,
        )
        options_df = options_df[options_df["signal"].str.contains("BUY", na=False)]
    except Exception:
        options_df = pd.DataFrame()

    conn.close()

    combined = pd.concat([equity_df, options_df], ignore_index=True)
    if not combined.empty:
        combined["time"] = pd.to_datetime(combined["time"], format="mixed", utc=True)
        combined = combined.sort_values("time")

    return combined


def get_current_stock_price(ticker: str) -> Optional[float]:
    try:
        import yfinance as yf

        tk = yf.Ticker(ticker)
        return float(tk.fast_info.last_price)
    except Exception:
        return None


def get_current_option_price(ticker: str, opt_type: str, strike: float, exp_date: str) -> Optional[float]:
    """
    Fetch current per-share option price from yfinance, falling back to intrinsic
    value if expired or unavailable.
    """
    try:
        import yfinance as yf

        tk = yf.Ticker(ticker)
        stock_price = float(tk.fast_info.last_price)

        exp = datetime.datetime.strptime(exp_date, "%Y-%m-%d").date()
        today = datetime.datetime.now(pytz.timezone("US/Eastern")).date()

        intrinsic = 0.0
        if str(opt_type).upper() == "CALL":
            intrinsic = max(0.0, stock_price - float(strike))
        elif str(opt_type).upper() == "PUT":
            intrinsic = max(0.0, float(strike) - stock_price)

        if exp < today:
            return round(intrinsic, 2)

        chains = tk.option_chain(exp_date)
        df_chain = chains.calls if str(opt_type).upper() == "CALL" else chains.puts
        match = df_chain[df_chain["strike"] == float(strike)]
        if not match.empty:
            return float(match.iloc[0]["lastPrice"])

        return round(intrinsic, 2)
    except Exception:
        return None


def run_simulation(
    config: Optional[PaperTradingConfig] = None,
    signals: Optional[pd.DataFrame] = None,
    stock_price_fn=get_current_stock_price,
    option_price_fn=get_current_option_price,
) -> dict:
    """
    Run paper trading simulation with proper 100-share options contract multiplier
    and configurable capital / position sizing.
    """
    cfg = config or PaperTradingConfig()

    console.print("[bold cyan]Starting Paper Trading Simulation...[/bold cyan]")
    console.print(f"Starting Balance: [bold green]${cfg.starting_balance:,.2f}[/bold green]")
    console.print(
        f"Position Sizing: [bold yellow]{cfg.position_size_pct * 100:.1f}%[/bold yellow] per trade "
        f"(Max Open: {cfg.max_open_positions}, Option Multiplier: {cfg.option_multiplier}x)\n"
    )

    if signals is None:
        signals = load_signals(cfg.db_name)

    if signals.empty:
        console.print("[yellow]No historical signals found to paper trade.[/yellow]")
        return {
            "starting_balance": cfg.starting_balance,
            "cash": cfg.starting_balance,
            "total_portfolio_value": cfg.starting_balance,
            "gain": 0.0,
            "gain_pct": 0.0,
            "open_positions": {},
            "trade_log": [],
        }

    cash = cfg.starting_balance
    portfolio = {}
    trade_id = 0
    trade_log = []

    for _, row in signals.iterrows():
        action = str(row["signal"])
        asset_type = row["asset_type"]
        ticker = row["ticker"]
        price = float(row["entry_price"]) if pd.notnull(row["entry_price"]) else 0.0

        if "BUY" in action:
            if len(portfolio) >= cfg.max_open_positions:
                continue
            if price <= 0:
                continue

            target_allocation = cfg.starting_balance * cfg.position_size_pct

            if asset_type == "stock":
                if target_allocation > cash:
                    continue
                shares_to_buy = target_allocation / price
                cash -= target_allocation
                trade_id += 1
                uid = f"{ticker}_{trade_id}"
                portfolio[uid] = {
                    "type": "stock",
                    "ticker": ticker,
                    "shares": shares_to_buy,
                    "entry_price": price,
                    "cost_basis": target_allocation,
                    "date": row["time"],
                }
            else:
                contracts, cost_basis = calculate_option_position_size(
                    entry_price=price,
                    target_allocation=target_allocation,
                    available_cash=cash,
                    multiplier=cfg.option_multiplier,
                )
                if contracts < 1:
                    continue
                cash -= cost_basis
                trade_id += 1
                uid = f"{ticker}_{trade_id}"
                portfolio[uid] = {
                    "type": "option",
                    "ticker": ticker,
                    "opt_type": row.get("opt_type"),
                    "strike": row.get("opt_strike"),
                    "exp": row.get("opt_exp"),
                    "contracts": contracts,
                    "multiplier": cfg.option_multiplier,
                    "entry_price": price,
                    "cost_basis": cost_basis,
                    "date": row["time"],
                }

            trade_log.append(
                {
                    "Action": action,
                    "Asset": f"{ticker} {asset_type}",
                    "Entry": price,
                    "Exit": None,
                    "Date": row["time"],
                    "Qty": portfolio[uid]["shares"] if asset_type == "stock" else portfolio[uid]["contracts"],
                }
            )

        elif action == "SELL" and asset_type == "stock":
            to_remove = []
            for pid, pos in portfolio.items():
                if pos["ticker"] == ticker and pos["type"] == "stock" and price > 0:
                    cash += calculate_position_value(pos, price)
                    to_remove.append(pid)
                    trade_log.append(
                        {
                            "Action": "SELL (Signal)",
                            "Asset": f"{ticker} stock",
                            "Entry": pos["entry_price"],
                            "Exit": price,
                            "Date": row["time"],
                            "Qty": pos["shares"],
                        }
                    )
            for pid in to_remove:
                del portfolio[pid]

    if trade_log:
        log_table = Table(title="Historical Trade Execution Log")
        log_table.add_column("Date", style="dim")
        log_table.add_column("Action", style="bold")
        log_table.add_column("Asset", style="cyan")
        log_table.add_column("Qty", justify="right")
        log_table.add_column("Buy Price", justify="right", style="green")
        log_table.add_column("Sell Price", justify="right", style="magenta")

        for t in trade_log:
            dt = t["Date"].strftime("%Y-%m-%d") if pd.notnull(t["Date"]) else "Unknown"
            buy_price = f"${t['Entry']:.2f}" if t["Entry"] else "-"
            sell_price = f"${t['Exit']:.2f}" if t["Exit"] else "-"
            qty_str = f"{t['Qty']:.2f}" if isinstance(t["Qty"], float) else str(t["Qty"])
            action_color = "green" if "BUY" in t["Action"] else "red"
            log_table.add_row(
                dt,
                f"[{action_color}]{t['Action']}[/{action_color}]",
                t["Asset"],
                qty_str,
                buy_price,
                sell_price,
            )

        console.print(log_table)
        console.print("\n")

    console.print(f"[dim]Replayed {len(trade_log)} historical trades based on DB records.[/dim]")
    console.print("[dim]Evaluating current portfolio value...[/dim]\n")

    closed_summary = {"TP": 0, "SL": 0}
    closed_trades_table = Table(title="Risk Management Executions (TP / SL)")
    closed_trades_table.add_column("Action", style="bold")
    closed_trades_table.add_column("Asset", style="cyan")
    closed_trades_table.add_column("Buy Price", justify="right")
    closed_trades_table.add_column("Sell Price", justify="right")
    closed_trades_table.add_column("PnL %", justify="right")
    has_rm_executions = False

    now_utc = pd.Timestamp.utcnow()
    for uid, pos in list(portfolio.items()):
        if pos["type"] == "stock":
            cur_price = stock_price_fn(pos["ticker"])
            tp_threshold = cfg.stock_tp_pct
            sl_threshold = cfg.stock_sl_pct
            time_limit_days = 999
        else:
            cur_price = option_price_fn(pos["ticker"], pos["opt_type"], pos["strike"], pos["exp"])
            tp_threshold = cfg.option_tp_pct
            sl_threshold = cfg.option_sl_pct
            time_limit_days = cfg.option_time_limit_days

        if cur_price is not None:
            pnl_pct = ((cur_price - pos["entry_price"]) / pos["entry_price"]) * 100
            tp_mult = 1.0 + (tp_threshold / 100.0)
            sl_mult = 1.0 + (sl_threshold / 100.0)

            pos_date = pd.to_datetime(pos["date"], utc=True)
            days_held = (now_utc - pos_date).days

            if days_held > time_limit_days:
                cash += calculate_position_value(pos, cur_price)
                closed_summary["SL"] += 1
                closed_trades_table.add_row(
                    "[yellow]TIME STOP[/yellow]",
                    pos["ticker"],
                    f"${pos['entry_price']:.2f}",
                    f"${cur_price:.2f}",
                    f"[{'green' if pnl_pct >= 0 else 'red'}]{pnl_pct:.1f}%[/]",
                )
                has_rm_executions = True
                del portfolio[uid]
            elif pnl_pct >= tp_threshold:
                exit_price = pos["entry_price"] * tp_mult
                cash += calculate_position_value(pos, exit_price)
                closed_summary["TP"] += 1
                closed_trades_table.add_row(
                    "[green]TAKE PROFIT[/green]",
                    pos["ticker"],
                    f"${pos['entry_price']:.2f}",
                    f"${exit_price:.2f}",
                    f"[green]+{tp_threshold:.1f}%[/green]",
                )
                has_rm_executions = True
                del portfolio[uid]
            elif pnl_pct <= sl_threshold:
                exit_price = pos["entry_price"] * sl_mult
                cash += calculate_position_value(pos, exit_price)
                closed_summary["SL"] += 1
                closed_trades_table.add_row(
                    "[red]STOP LOSS[/red]",
                    pos["ticker"],
                    f"${pos['entry_price']:.2f}",
                    f"${exit_price:.2f}",
                    f"[red]{sl_threshold:.1f}%[/red]",
                )
                has_rm_executions = True
                del portfolio[uid]
            else:
                pos["current_price"] = cur_price
                pos["pnl_pct"] = pnl_pct
        else:
            pos["current_price"] = pos["entry_price"]
            pos["pnl_pct"] = 0.0

    if has_rm_executions:
        console.print(closed_trades_table)
        console.print(
            f"[bold yellow]Risk Management Summary: {closed_summary['TP']} Take-Profits hit, "
            f"{closed_summary['SL']} Stop-Losses hit.[/bold yellow]\n"
        )

    table = Table(title="Open Positions (Paper Trades)")
    table.add_column("Asset", style="cyan")
    table.add_column("Type", justify="center")
    table.add_column("Size", justify="right")
    table.add_column("Entry Details", style="yellow")
    table.add_column("Current Price", justify="right")
    table.add_column("PnL %", justify="right")
    table.add_column("Current Value", justify="right")

    total_portfolio_value = cash

    for uid, pos in portfolio.items():
        if pos["type"] == "stock":
            entry_details = f"@ ${pos['entry_price']:.2f}"
            asset_display = pos["ticker"]
            size_display = f"{pos['shares']:.2f} sh"
        else:
            entry_details = f"{pos['opt_type']} ${pos['strike']} {pos['exp']} @ ${pos['entry_price']:.2f}"
            asset_display = f"{pos['ticker']} OPT"
            size_display = f"{pos['contracts']}x{pos['multiplier']}"

        cur_price = pos["current_price"]
        pos_val = calculate_position_value(pos, cur_price)
        total_portfolio_value += pos_val
        pnl_pct = pos["pnl_pct"]
        pnl_color = "green" if pnl_pct >= 0 else "red"

        table.add_row(
            asset_display,
            pos["type"],
            size_display,
            entry_details,
            f"${cur_price:.2f}",
            f"[{pnl_color}]{pnl_pct:.1f}%[/{pnl_color}]",
            f"${pos_val:,.2f}",
        )

    if not portfolio:
        table.add_row("No Open Positions", "-", "-", "-", "-", "-", "-")

    console.print(table)

    gain = total_portfolio_value - cfg.starting_balance
    pct = (gain / cfg.starting_balance) * 100 if cfg.starting_balance > 0 else 0.0
    color = "green" if gain >= 0 else "red"

    console.print("\n[bold]--------------------------------------------------[/bold]")
    console.print("[bold]            PORTFOLIO SUMMARY[/bold]")
    console.print("[bold]--------------------------------------------------[/bold]")
    console.print(f"Cash Remaining         : ${cash:,.2f}")
    console.print(f"Total Portfolio Value  : [{color}]${total_portfolio_value:,.2f}[/{color}]")
    console.print(f"Total Gain/Loss        : [{color}]${gain:,.2f} ({pct:.2f}%)[/{color}]\n")

    return {
        "starting_balance": cfg.starting_balance,
        "cash": cash,
        "total_portfolio_value": total_portfolio_value,
        "gain": gain,
        "gain_pct": pct,
        "open_positions": portfolio,
        "trade_log": trade_log,
    }


def main():
    parser = argparse.ArgumentParser(description="AI_trader Paper Trading Simulator")
    parser.add_argument("--db", type=str, default=None, help="Path to SQLite database")
    parser.add_argument("--balance", type=float, default=None, help="Starting paper trading balance")
    parser.add_argument("--position-pct", type=float, default=None, help="Position size fraction (e.g. 0.03 for 3%)")
    parser.add_argument("--max-positions", type=int, default=None, help="Maximum concurrent open positions")
    args = parser.parse_args()

    cfg = PaperTradingConfig()
    if args.db is not None:
        cfg.db_name = args.db
    if args.balance is not None:
        cfg.starting_balance = args.balance
    if args.position_pct is not None:
        cfg.position_size_pct = args.position_pct
    if args.max_positions is not None:
        cfg.max_open_positions = args.max_positions

    run_simulation(cfg)


if __name__ == "__main__":
    main()
