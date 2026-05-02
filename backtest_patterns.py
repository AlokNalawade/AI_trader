import yfinance as yf
import pandas as pd
from rich.console import Console
from rich.table import Table
from rich.progress import track
import sys

# Force UTF-8 encoding for standard output on Windows
if sys.platform == 'win32':
    sys.stdout.reconfigure(encoding='utf-8')

# Import from the existing scanner to ensure 1:1 logic accuracy
from pattern_scanner import find_extrema, detect_patterns, load_tickers

console = Console()

def backtest():
    console.print("[cyan]Starting Pattern Backtesting Engine (60 Days, 15m Timeframe)...[/cyan]")
    tickers = load_tickers('my_tickers.txt')
    if not tickers:
        console.print("[red]No tickers found in my_tickers.txt[/red]")
        return

    all_trades = []

    with console.status("[bold green]Downloading historical data & simulating...[/bold green]") as status:
        for ticker in track(tickers, description="Backtesting Tickers..."):
            try:
                # Fetch 60 days of 15m data (max allowed by yfinance for intraday 15m)
                data = yf.download(ticker, period="60d", interval="15m", progress=False)
                if data.empty or len(data) < 100:
                    continue
                
                if isinstance(data.columns, pd.MultiIndex):
                    data.columns = data.columns.droplevel(1)
                    
                data.ffill(inplace=True)

                # We need a minimum number of bars to establish history for the initial scan
                min_bars = 50
                in_trade = False
                active_trade = None

                # Iterate through time, simulating live market
                for i in range(min_bars, len(data)):
                    # Simulating the exact moment "i"
                    current_bar = data.iloc[i]
                    current_price = current_bar['Close']
                    current_time = data.index[i]
                    
                    if in_trade:
                        # Manage open trade
                        high = current_bar['High']
                        low = current_bar['Low']
                        
                        action = active_trade['Action']
                        entry = active_trade['Entry']
                        tp = active_trade['TP']
                        sl = active_trade['SL']
                        
                        outcome = None
                        exit_price = 0
                        
                        if action == "Buy":
                            if low <= sl: # Hit stop loss
                                outcome = "Loss"
                                exit_price = sl
                            elif high >= tp: # Hit take profit
                                outcome = "Win"
                                exit_price = tp
                        elif action == "Short":
                            if high >= sl:
                                outcome = "Loss"
                                exit_price = sl
                            elif low <= tp:
                                outcome = "Win"
                                exit_price = tp
                                
                        if outcome:
                            active_trade['Outcome'] = outcome
                            active_trade['Exit Time'] = current_time
                            active_trade['Exit Price'] = exit_price
                            
                            bars_held = i - active_trade['Entry Index']
                            active_trade['Bars Held'] = bars_held
                            
                            # Calculate P/L percentage
                            if action == "Buy":
                                pct_profit = (exit_price - entry) / entry * 100
                            else:
                                pct_profit = (entry - exit_price) / entry * 100
                                
                            active_trade['Profit %'] = pct_profit
                            
                            all_trades.append(active_trade)
                            in_trade = False
                            active_trade = None
                        
                        continue # If in a trade, we wait for it to close before looking for new ones
                        
                    # If not in trade, scan for patterns up to this moment
                    # We pass the slice up to current bar to avoid looking ahead into the future!
                    window = data.iloc[i-min_bars:i+1]
                    peaks, valleys = find_extrema(window, order=4)
                    
                    result = detect_patterns(window, peaks, valleys, current_price)
                    if result:
                        pattern, action, entry, tp, sl, _ = result
                        
                        # Open new trade
                        in_trade = True
                        active_trade = {
                            "Ticker": ticker,
                            "Pattern": pattern,
                            "Action": action,
                            "Entry Time": current_time,
                            "Entry": entry,
                            "TP": tp,
                            "SL": sl,
                            "Entry Index": i
                        }
                        
            except Exception as e:
                # print(f"Error processing {ticker}: {e}")
                pass

    # Process Results
    if not all_trades:
        console.print("[yellow]No trades were generated during the backtest period.[/yellow]")
        return
        
    df_results = pd.DataFrame(all_trades)
    
    total_trades = len(df_results)
    total_wins = len(df_results[df_results['Outcome'] == 'Win'])
    overall_win_rate = (total_wins / total_trades) * 100
    
    avg_profit = df_results['Profit %'].mean()
    avg_hold_time = df_results['Bars Held'].mean() * 15 / 60 # in hours
    
    console.print("\n[bold magenta]📊 Backtest Summary (Last 60 Days)[/bold magenta]")
    summary_table = Table(show_header=False, box=None)
    summary_table.add_row("Total Trades Simulated:", f"[bold]{total_trades}[/bold]")
    summary_table.add_row("Overall Win Rate:", f"[bold {'green' if overall_win_rate >= 50 else 'red'}]{overall_win_rate:.1f}%[/]")
    summary_table.add_row("Avg Profit per Trade:", f"[bold {'green' if avg_profit > 0 else 'red'}]{avg_profit:.2f}%[/]")
    summary_table.add_row("Avg Hold Time:", f"{avg_hold_time:.1f} hours")
    console.print(summary_table)
    
    console.print("\n[bold cyan]📈 Performance by Pattern[/bold cyan]")
    pattern_table = Table(show_header=True, header_style="bold yellow")
    pattern_table.add_column("Pattern", width=25)
    pattern_table.add_column("Trades", justify="right")
    pattern_table.add_column("Win Rate", justify="right")
    pattern_table.add_column("Avg Return", justify="right")
    
    # Sort patterns by Win Rate for display
    pattern_stats = []
    for pattern in df_results['Pattern'].unique():
        p_df = df_results[df_results['Pattern'] == pattern]
        p_trades = len(p_df)
        p_wins = len(p_df[p_df['Outcome'] == 'Win'])
        p_win_rate = (p_wins / p_trades) * 100
        p_avg_return = p_df['Profit %'].mean()
        pattern_stats.append((pattern, p_trades, p_win_rate, p_avg_return))
        
    pattern_stats.sort(key=lambda x: x[2], reverse=True)
    
    for stat in pattern_stats:
        pattern, p_trades, p_win_rate, p_avg_return = stat
        color = "green" if p_win_rate >= 50 else "red"
        ret_color = "green" if p_avg_return > 0 else "red"
        pattern_table.add_row(
            pattern,
            str(p_trades),
            f"[{color}]{p_win_rate:.1f}%[/{color}]",
            f"[{ret_color}]{p_avg_return:.2f}%[/{ret_color}]"
        )
        
    console.print(pattern_table)
    console.print("\n[dim]* Note: Assumes perfect execution at exact calculated Entry, SL, and TP prices without slippage.[/dim]")

if __name__ == "__main__":
    backtest()
