import sqlite3
import pandas as pd
import datetime
import yfinance as yf
from rich.console import Console
from rich.table import Table

console = Console()

DB_NAME = "trading_log.db"
STARTING_BALANCE = 100000.0
POSITION_SIZE_PCT = 0.03  # 3%

def load_signals():
    conn = sqlite3.connect(DB_NAME)
    
    # Load Equity Signals
    try:
        equity_df = pd.read_sql_query("SELECT timestamp as time, ticker, price_at_time as entry_price, action_suggested as signal, 'stock' as asset_type FROM daily_signals", conn)
        # Keep only BUY/SELL signals for initial logic, though SELLs in backtest could close positions
        equity_df = equity_df[equity_df['signal'].isin(['BUY', 'SELL'])]
    except pd.io.sql.DatabaseError:
        equity_df = pd.DataFrame()
        
    # Load Options Signals
    try:
        options_df = pd.read_sql_query("""
            SELECT scan_time as time, Ticker as ticker, "Last Price" as entry_price, ai_action as signal, 'option' as asset_type, Type as opt_type, Strike as opt_strike, Exp as opt_exp
            FROM ai_options_analysis
        """, conn)
        options_df = options_df[options_df['signal'].str.contains('BUY', na=False)] 
    except pd.io.sql.DatabaseError:
        options_df = pd.DataFrame()
        
    conn.close()
    
    # Combine and sort chronologically
    combined = pd.concat([equity_df, options_df], ignore_index=True)
    if not combined.empty:
        combined['time'] = pd.to_datetime(combined['time'], format='mixed', utc=True)
        combined = combined.sort_values('time')
        
    return combined

def get_current_stock_price(ticker):
    try:
        tk = yf.Ticker(ticker)
        return tk.fast_info.last_price
    except:
        return None

def get_current_option_price(ticker, opt_type, strike, exp_date):
    """
    Attempts to fetch the current price of an option from yfinance.
    If expired or unavailable, it will return an estimate based on intrinsic value
    to gracefully handle the portfolio gap.
    """
    try:
        tk = yf.Ticker(ticker)
        stock_price = tk.fast_info.last_price
        
        # Check if expiration date has passed
        exp = datetime.datetime.strptime(exp_date, "%Y-%m-%d").date()
        import pytz
        today = datetime.datetime.now(pytz.timezone("US/Eastern")).date()
        
        # intrinsic value estimate
        intrinsic = 0
        if opt_type.upper() == "CALL":
            intrinsic = max(0, stock_price - strike)
        elif opt_type.upper() == "PUT":
            intrinsic = max(0, strike - stock_price)
            
        if exp < today:
            return round(intrinsic, 2)
            
        # Try to find the actual option chain if it hasn't expired
        chains = tk.option_chain(exp_date)
        df_chain = chains.calls if opt_type.upper() == "CALL" else chains.puts
        match = df_chain[df_chain['strike'] == strike]
        if not match.empty:
            return match.iloc[0]['lastPrice']
            
        return round(intrinsic, 2)
    except Exception as e:
        return None

def run_simulation():
    console.print(f"[bold cyan]Starting Paper Trading Simulation...[/bold cyan]")
    console.print(f"Starting Balance: [bold green]${STARTING_BALANCE:,.2f}[/bold green]")
    console.print(f"Position Sizing: [bold yellow]{POSITION_SIZE_PCT*100}%[/bold yellow] per trade\n")
    
    signals = load_signals()
    if signals.empty:
        console.print("[yellow]No historical signals found to paper trade.[/yellow]")
        return
        
    cash = STARTING_BALANCE
    portfolio = {}  # { "uid": {"type", "ticker", "shares", "entry"} }
    trade_id = 0
    trade_log = []
    
    for _, row in signals.iterrows():
        action = row['signal']
        asset_type = row['asset_type']
        ticker = row['ticker']
        price = row['entry_price']
        
        if "BUY" in action:
            trade_id += 1
            uid = f"{ticker}_{trade_id}"
            
            # Position Sizing
            total_invested = STARTING_BALANCE * POSITION_SIZE_PCT # 3% of original capital
            if total_invested <= cash:
                if price and price > 0:
                    shares_to_buy = total_invested / price
                    cash -= total_invested
                    
                    if asset_type == 'stock':
                        portfolio[uid] = {
                            "type": "stock",
                            "ticker": ticker,
                            "shares": shares_to_buy,
                            "entry_price": price,
                            "date": row['time']
                        }
                    else: # Option
                        portfolio[uid] = {
                            "type": "option",
                            "ticker": ticker,
                            "opt_type": row.get('opt_type'),
                            "strike": row.get('opt_strike'),
                            "exp": row.get('opt_exp'),
                            "shares": shares_to_buy,
                            "entry_price": price,
                            "date": row['time']
                        }
                    
                    trade_log.append({
                        "Action": action,
                        "Asset": f"{ticker} {asset_type}",
                        "Entry": price,
                        "Exit": None,
                        "Date": row['time']
                    })
                    
        elif action == "SELL" and asset_type == 'stock':
            # rudimentary closing logic: sell any open stock position for this ticker
            to_remove = []
            for pid, pos in portfolio.items():
                if pos['ticker'] == ticker and pos['type'] == 'stock':
                    # assume sold at current row price
                    if price and price > 0:
                        cash += (pos['shares'] * price)
                        to_remove.append(pid)
                        trade_log.append({
                            "Action": "SELL (Signal)",
                            "Asset": f"{ticker} stock",
                            "Entry": pos['entry_price'],
                            "Exit": price,
                            "Date": row['time']
                        })
            for pid in to_remove:
                del portfolio[pid]
                
    # Print execution log
    if trade_log:
        log_table = Table(title="Historical Trade Execution Log")
        log_table.add_column("Date", style="dim")
        log_table.add_column("Action", style="bold")
        log_table.add_column("Asset", style="cyan")
        log_table.add_column("Buy Price", justify="right", style="green")
        log_table.add_column("Sell Price", justify="right", style="magenta")
        
        for t in trade_log:
            dt = t['Date'].strftime("%Y-%m-%d") if pd.notnull(t['Date']) else "Unknown"
            action = t['Action']
            asset = t['Asset']
            buy_price = f"${t['Entry']:.2f}" if t['Entry'] else "-"
            sell_price = f"${t['Exit']:.2f}" if t['Exit'] else "-"
            
            action_color = "green" if "BUY" in action else "red"
            log_table.add_row(dt, f"[{action_color}]{action}[/{action_color}]", asset, buy_price, sell_price)
            
        console.print(log_table)
        console.print("\n")
                
    # End of simulation. Evaluate Current Portfolio value.
    console.print(f"[dim]Replayed {len(trade_log)} historical trades based on DB records.[/dim]")
    console.print("[dim]Evaluating current portfolio value from live Yahoo Finance prices...[/dim]\n")
    
    closed_summary = {"TP": 0, "SL": 0}
    closed_trades_table = Table(title="Risk Management Executions (TP / SL)")
    closed_trades_table.add_column("Action", style="bold")
    closed_trades_table.add_column("Asset", style="cyan")
    closed_trades_table.add_column("Buy Price", justify="right")
    closed_trades_table.add_column("Sell Price", justify="right")
    closed_trades_table.add_column("PnL %", justify="right")
    has_rm_executions = False
    
    # Process Risk Management (TP +50%, SL -20%)
    for uid, pos in list(portfolio.items()):
        if pos['type'] == 'stock':
            cur_price = get_current_stock_price(pos['ticker'])
        else:
            cur_price = get_current_option_price(pos['ticker'], pos['opt_type'], pos['strike'], pos['exp'])
            
        if cur_price is not None:
            pnl_pct = ((cur_price - pos['entry_price']) / pos['entry_price']) * 100
            
            # Risk Management Triggers
            if pos['type'] == 'stock':
                tp_threshold = 50.0
                sl_threshold = -10.0
                tp_mult = 1.50
                sl_mult = 0.90
                time_limit_days = 999  # hold indefinitely
            else:
                tp_threshold = 50.0
                sl_threshold = -25.0
                tp_mult = 1.50
                sl_mult = 0.75
                time_limit_days = 5  # sell options after 5 days to avoid theta decay
                
            # Time Stop Check
            days_held = (pd.Timestamp.utcnow() - pos['date']).days
            
            if days_held > time_limit_days:
                # Sell at current market price because time limit reached
                cash += pos['shares'] * cur_price
                closed_summary['SL'] += 1  # count as an exit
                closed_trades_table.add_row("[yellow]TIME STOP[/yellow]", pos['ticker'], f"${pos['entry_price']:.2f}", f"${cur_price:.2f}", f"[{'green' if pnl_pct >= 0 else 'red'}]{pnl_pct:.1f}%[/]")
                has_rm_executions = True
                del portfolio[uid]
            elif pnl_pct >= tp_threshold:
                exit_price = pos['entry_price'] * tp_mult
                cash += pos['shares'] * exit_price
                closed_summary['TP'] += 1
                closed_trades_table.add_row("[green]TAKE PROFIT[/green]", pos['ticker'], f"${pos['entry_price']:.2f}", f"${exit_price:.2f}", f"[green]+{tp_threshold:.1f}%[/green]")
                has_rm_executions = True
                del portfolio[uid]
            elif pnl_pct <= sl_threshold:
                exit_price = pos['entry_price'] * sl_mult
                cash += pos['shares'] * exit_price
                closed_summary['SL'] += 1
                closed_trades_table.add_row("[red]STOP LOSS[/red]", pos['ticker'], f"${pos['entry_price']:.2f}", f"${exit_price:.2f}", f"[red]{sl_threshold:.1f}%[/red]")
                has_rm_executions = True
                del portfolio[uid]
            else:
                pos['current_price'] = cur_price
                pos['pnl_pct'] = pnl_pct
        else:
            pos['current_price'] = pos['entry_price']
            pos['pnl_pct'] = 0.0
            
    if has_rm_executions:
        console.print(closed_trades_table)
        console.print(f"[bold yellow]Risk Management Summary: {closed_summary['TP']} Take-Profits hit, {closed_summary['SL']} Stop-Losses hit.[/bold yellow]\n")
    
    table = Table(title="Open Positions (Paper Trades)")
    table.add_column("Asset", style="cyan")
    table.add_column("Type", justify="center")
    table.add_column("Entry Details", style="yellow")
    table.add_column("Current Price", justify="right")
    table.add_column("PnL %", justify="right")
    table.add_column("Current Value", justify="right")
    
    total_portfolio_value = cash
    
    for uid, pos in portfolio.items():
        if pos['type'] == 'stock':
            entry_details = f"@ ${pos['entry_price']:.2f}"
            asset_display = pos['ticker']
        else:
            entry_details = f"{pos['opt_type']} ${pos['strike']} {pos['exp']} @ ${pos['entry_price']:.2f}"
            asset_display = f"{pos['ticker']} OPT"
            
        cur_price = pos['current_price']
        pos_val = pos['shares'] * cur_price
        total_portfolio_value += pos_val
        pnl_pct = pos['pnl_pct']
        
        pnl_color = "green" if pnl_pct >= 0 else "red"
        
        table.add_row(
            asset_display,
            pos['type'],
            entry_details,
            f"${cur_price:.2f}",
            f"[{pnl_color}]{pnl_pct:.1f}%[/{pnl_color}]",
            f"${pos_val:,.2f}"
        )
            
    if not portfolio:
        table.add_row("No Open Positions", "-", "-", "-", "-", "-")
            
    console.print(table)
    
    gain = total_portfolio_value - STARTING_BALANCE
    pct = (gain / STARTING_BALANCE) * 100
    color = "green" if gain >= 0 else "red"
    
    console.print("\n[bold]--------------------------------------------------[/bold]")
    console.print("[bold]            PORTFOLIO SUMMARY[/bold]")
    console.print("[bold]--------------------------------------------------[/bold]")
    console.print(f"Cash Remaining         : ${cash:,.2f}")
    console.print(f"Total Portfolio Value  : [{color}]${total_portfolio_value:,.2f}[/{color}]")
    console.print(f"Total Gain/Loss        : [{color}]${gain:,.2f} ({pct:.2f}%)[/{color}]\n")


if __name__ == "__main__":
    run_simulation()
