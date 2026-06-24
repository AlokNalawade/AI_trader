import json
import sqlite3
from http.server import HTTPServer, BaseHTTPRequestHandler

DB_NAME = "trading_log.db"

class DashboardAPIHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/api/dashboard-items":
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Access-Control-Allow-Origin', '*') # Allow our file:// index.html to fetch
            self.end_headers()
            
            try:
                conn = sqlite3.connect(DB_NAME)
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()
                
                # Fetch the most recent signal for each ticker
                query = """
                SELECT t1.* FROM daily_signals t1
                JOIN (SELECT ticker, MAX(timestamp) as max_ts FROM daily_signals GROUP BY ticker) t2
                ON t1.ticker = t2.ticker AND t1.timestamp = t2.max_ts
                ORDER BY t1.timestamp DESC
                LIMIT 20
                """
                cursor.execute(query)
                rows = cursor.fetchall()
                
                dashboard_items = []
                for i, row in enumerate(rows):
                    ticker = row['ticker']
                    
                    # Formatting the AI Trader DB row into our UI Plugin format
                    item = {
                        "id": i + 1,
                        "type": "stock",
                        "title": ticker,
                        "data": {
                            "ticker": ticker,
                            "price": row['price_at_time'] or 0.0,
                            "change": row['current_pnl'] or 0.0, # Using PnL as change
                            "action": row['action_suggested'],
                            "rsi": round(row['rsi'], 2) if row['rsi'] else 0.0,
                            "ai_sentiment": row['ai_sentiment'] or 0.0,
                            "ai_reason": row['ai_reason'] or "N/A"
                        }
                    }
                    dashboard_items.append(item)
                    
                conn.close()
                self.wfile.write(json.dumps(dashboard_items).encode('utf-8'))
            except Exception as e:
                print(f"Error: {e}")
                self.wfile.write(json.dumps({"error": str(e)}).encode('utf-8'))
        elif self.path == "/":
            try:
                self.send_response(200)
                self.send_header('Content-Type', 'text/html')
                self.end_headers()
                with open("/Users/alok/Documents/GitHub/OpenFramework/index.html", "rb") as f:
                    self.wfile.write(f.read())
            except Exception as e:
                self.send_response(500)
                self.end_headers()
                self.wfile.write(b"Error loading index.html")
        else:
            self.send_response(404)
            self.end_headers()

if __name__ == "__main__":
    port = 8080
    server = HTTPServer(('localhost', port), DashboardAPIHandler)
    print(f"AI Trader Dashboard API running on http://localhost:{port}")
    print("Keep this running, then open your index.html in the browser!")
    server.serve_forever()
