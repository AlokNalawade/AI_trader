import json
import os
import sqlite3
from http.server import BaseHTTPRequestHandler, HTTPServer

DB_NAME = os.getenv("AI_TRADER_DB", "trading_log.db")

LOCAL_DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>AI_trader Local Dashboard</title>
  <style>
    body { font-family: system-ui, -apple-system, sans-serif; background: #0f172a; color: #e2e8f0; margin: 0; padding: 24px; }
    h1 { color: #38bdf8; margin-bottom: 4px; }
    .sub { color: #94a3b8; margin-bottom: 24px; font-size: 14px; }
    h2 { color: #7dd3fc; margin-top: 28px; font-size: 18px; }
    table { width: 100%; border-collapse: collapse; background: #1e293b; border-radius: 8px; overflow: hidden; margin-top: 8px; }
    th, td { padding: 10px 12px; border-bottom: 1px solid #334155; text-align: left; font-size: 13px; }
    th { background: #020617; color: #94a3b8; text-transform: uppercase; font-size: 11px; letter-spacing: 0.05em; }
    tr:hover { background: #334155; }
  </style>
</head>
<body>
  <h1>AI_trader Local Dashboard</h1>
  <div class="sub">Local-first options anomaly, AI conviction, and lead/lag tracking (no external publishing).</div>
  <h2>Top Unusual Options Contracts</h2>
  <table id="options-tbl"><thead><tr><th>Ticker</th><th>Type</th><th>Strike</th><th>Exp</th><th>Score</th><th>Vol/OI</th><th>Premium</th><th>Context</th></tr></thead><tbody></tbody></table>
  <h2>AI Trade Suggestions</h2>
  <table id="ai-tbl"><thead><tr><th>Ticker</th><th>Action</th><th>Strike</th><th>Exp</th><th>Reason</th></tr></thead><tbody></tbody></table>
  <h2>Lead/Lag Evaluation</h2>
  <table id="ll-tbl"><thead><tr><th>Ticker</th><th>Type</th><th>Context</th><th>+1d %</th><th>+3d %</th><th>+5d %</th></tr></thead><tbody></tbody></table>
  <script>
    async function load(url, tbodyId, mapper) {
      const res = await fetch(url);
      const data = await res.json();
      const tbody = document.querySelector(`#${tbodyId} tbody`);
      tbody.innerHTML = (Array.isArray(data) ? data : []).map(mapper).join('') || '<tr><td colspan="8">No data yet</td></tr>';
    }
    load('/api/unusual-options', 'options-tbl', r =>
      `<tr><td>${r.Ticker}</td><td>${r.Type}</td><td>$${r.Strike}</td><td>${r.Exp}</td><td>${r.AnomalyScore ?? '-'}</td><td>${r['Vol/OI']}x</td><td>$${Number(r.Premium || 0).toLocaleString()}</td><td>${r.UnderlyingContext ?? '-'}</td></tr>`);
    load('/api/ai-analysis', 'ai-tbl', r =>
      `<tr><td>${r.Ticker}</td><td>${r.ai_action}</td><td>$${r.Strike}</td><td>${r.Exp}</td><td>${r.ai_reason}</td></tr>`);
    load('/api/lead-lag', 'll-tbl', r =>
      `<tr><td>${r.ticker}</td><td>${r.option_type}</td><td>${r.underlying_context}</td><td>${r.fwd_ret_1d_pct ?? '-'}</td><td>${r.fwd_ret_3d_pct ?? '-'}</td><td>${r.fwd_ret_5d_pct ?? '-'}</td></tr>`);
  </script>
</body>
</html>
"""


def _query_rows(query: str) -> list:
    if not os.path.exists(DB_NAME):
        return []
    conn = sqlite3.connect(DB_NAME)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(query).fetchall()
        return [dict(r) for r in rows]
    except Exception:
        return []
    finally:
        conn.close()


class DashboardAPIHandler(BaseHTTPRequestHandler):
    def _send_json(self, payload, status: int = 200):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(json.dumps(payload).encode("utf-8"))

    def do_GET(self):
        if self.path == "/api/unusual-options":
            rows = _query_rows("SELECT * FROM unusual_options ORDER BY scan_time DESC, AnomalyScore DESC LIMIT 100")
            self._send_json(rows)
        elif self.path == "/api/ai-analysis":
            rows = _query_rows("SELECT * FROM ai_options_analysis ORDER BY scan_time DESC LIMIT 50")
            self._send_json(rows)
        elif self.path == "/api/lead-lag":
            rows = _query_rows("SELECT * FROM lead_lag_results ORDER BY scan_time DESC LIMIT 100")
            self._send_json(rows)
        elif self.path == "/api/dashboard-items":
            rows = _query_rows(
                """
                SELECT t1.* FROM daily_signals t1
                JOIN (SELECT ticker, MAX(timestamp) as max_ts FROM daily_signals GROUP BY ticker) t2
                ON t1.ticker = t2.ticker AND t1.timestamp = t2.max_ts
                ORDER BY t1.timestamp DESC
                LIMIT 20
                """
            )
            items = [
                {
                    "id": i + 1,
                    "type": "stock",
                    "title": r["ticker"],
                    "data": {
                        "ticker": r["ticker"],
                        "price": r.get("price_at_time") or 0.0,
                        "change": r.get("current_pnl") or 0.0,
                        "action": r.get("action_suggested"),
                        "rsi": round(r["rsi"], 2) if r.get("rsi") else 0.0,
                        "ai_sentiment": r.get("ai_sentiment") or 0.0,
                        "ai_reason": r.get("ai_reason") or "N/A",
                    },
                }
                for i, r in enumerate(rows)
            ]
            self._send_json(items)
        elif self.path == "/":
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(LOCAL_DASHBOARD_HTML.encode("utf-8"))
        else:
            self.send_response(404)
            self.end_headers()


if __name__ == "__main__":
    port = int(os.getenv("DASHBOARD_PORT", "8080"))
    server = HTTPServer(("127.0.0.1", port), DashboardAPIHandler)
    print(f"AI Trader Local Dashboard running on http://127.0.0.1:{port}")
    server.serve_forever()
