"""Loopback-only synthetic employer. No real profiles, accounts or services."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
class Handler(BaseHTTPRequestHandler):
    receipts = []
    def do_GET(self):
        route = self.path.split('?', 1)[0]
        if route == '/receipts':
            body = json.dumps(self.receipts).encode(); content_type = 'application/json'
        else:
            file = ROOT / route.lstrip('/')
            if not file.is_file() or ROOT not in file.resolve().parents:
                self.send_error(404); return
            body = file.read_bytes(); content_type = 'text/html'
        self.send_response(200); self.send_header('Content-Type', content_type); self.end_headers(); self.wfile.write(body)
    def do_POST(self):
        if self.path != '/submit': self.send_error(404); return
        payload = json.loads(self.rfile.read(int(self.headers.get('Content-Length', '0'))))
        if any(x['id'] == payload.get('id') for x in self.receipts): self.send_error(409); return
        self.receipts.append(payload)
        self.send_response(200); self.send_header('Content-Type','application/json'); self.end_headers()
        self.wfile.write(json.dumps({'confirmed': True, 'receipt': len(self.receipts)}).encode())
    def log_message(self, fmt, *args):
        pass
if __name__ == '__main__':
    HTTPServer(('127.0.0.1', 8766), Handler).serve_forever()
