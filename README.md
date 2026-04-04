# Local-First Swing Trading Application

A powerful, entirely local swing trading application that uses local LLMs for sentiment analysis, and established technical indicators to generate trading signals without relying on paid APIs.

## Features
- **Local AI Context**: Uses Ollama to safely and cost-effectively analyze news headlines for market sentiment.
- **Multi-Market Support**: Seamlessly analyzes tickers from NYSE, NASDAQ, TSX (Canada), and NSE (India), including market open/close validation.
- **Technical Analysis**: Automatically computes RSI, MACD, and EMAs via `pandas_ta`, and applies a custom Swing Signal strategy.
- **Historical Tracking**: Features a SQLite database that records every run's predictions and tracks historical PnL of previous picks.
- **Interactive Visualization**: Generates dark-themed, interactive HTML equity curve charts utilizing `plotly`.

## Prerequisites & Installation

1. **Install Ollama**
   Download and install [Ollama](https://ollama.com/). This is required to run the local LLM.

2. **Pull an LLM Model**
   Once Ollama is installed, open your terminal/command prompt and run:
   ```bash
   ollama run llama3
   ```
   *(Note: You can use `mistral` or any other model. `llama3` is the default).*

3. **Install Python Dependencies**
   In the project folder, install the required python packages:
   ```bash
   pip install -r requirements.txt
   ```

## Usage

Run the script from the command line, providing a list of ticker symbols you want to analyze. Follow the standard Yahoo Finance symbols (e.g., `.NS` for India, `.TO` for Canada).

```bash
python trading_app.py --tickers AAPL MSFT RELIANCE.NS ATD.TO
```

### Options
- `--tickers`: Give one or multiple space-separated tickers.
- `--file`: Path to a text file containing a list of ticker symbols, one per line.
- `--model`: Optionally specify a different Ollama model (e.g., `--model mistral`).

## How the 'BUY' Signal works
A stock is recommended as a 'BUY' if:
1. Current Price is greater than the 50-day EMA.
2. RSI(14) is less than 40 (Oversold territory).
3. The AI Sentiment score (from -1.0 to 1.0) is greater than `0.4` based on recent news headlines.

### Outputs
- **Terminal UI**: A well-formatted table utilizing `rich` showing current prices, indicator status, and the recommended action.
- **`performance_chart.html`**: A locally-generated interactive Plotly chart showing the PnL of past `BUY` recommendations.
- **`trading_log.db`**: An SQLite database documenting all historical runs and AI reasoning.
