"""Authenticated loopback review controls for one application packet."""
import hmac
import html
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import secrets
from urllib.parse import parse_qs, urlsplit

from .fixture import APP
from .state import ExecutionError, canonical


def review_server(service, port=0):
    token = secrets.token_urlsafe(32)
    app = service.app

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def authorized(self):
            provided = self.headers.get("Authorization", "").removeprefix("Bearer ")
            return hmac.compare_digest(provided, token)

        def send(self, body, status=200, content_type="application/json"):
            encoded = body.encode() if isinstance(body, str) else body
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(encoded)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; img-src 'self'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self):
            if self.headers.get("Host") != origin.removeprefix("http://"):
                return self.send('{"error":"invalid_host"}', 403)
            parsed = urlsplit(self.path)
            if parsed.path == "/api/status":
                if not self.authorized():
                    return self.send('{"error":"unauthorized"}', 403)
                return self.send(canonical(service.state.status(app)))
            supplied = parse_qs(parsed.query).get("token", [""])[0]
            if not hmac.compare_digest(supplied, token):
                return self.send('{"error":"unauthorized"}', 403)
            packet = service.state.packet(app)
            if parsed.path == "/document":
                service.state.validate_packet(packet)
                from pathlib import Path
                kind = parse_qs(parsed.query).get('kind',['resume'])[0]
                document = packet.get('documents',{}).get(kind) if packet.get('environment')=='live' else packet['document']
                if document is None:return self.send('{"error":"unknown_document"}',404)
                return self.send(Path(document['path']).read_bytes(), content_type="application/pdf")
            if parsed.path == "/evidence":
                path = service.root / "review.png"
                if path.is_file():
                    return self.send(path.read_bytes(), content_type="image/png")
                return self.send('{"error":"prepare_first"}', 404)
            if parsed.path != "/":
                return self.send('{"error":"not_found"}', 404)
            fingerprint = service.state.status(app)["hash"]
            live = packet.get('environment') == 'live'
            notice = 'Live employer application. Review every answer and document before approving.' if live else 'Synthetic local application only. Real employers are disabled in this version.'
            identity_text = ' · '.join(str(v) for v in packet['identity'].values())
            answer_rows = ''.join('<dt>'+html.escape(v.get('label',k))+'</dt><dd>'+html.escape(str(v['value']) if v['value'] is not None else 'Left blank')+'<br><small>'+html.escape(str(v.get('source','')))+'</small></dd>' for k,v in packet['answers'].items())
            document_links = ''.join('<a target="_blank" rel="noreferrer" href="/document?token='+token+'&amp;kind='+kind+'">Review '+html.escape(kind.replace('_',' '))+' PDF</a> · ' for kind in packet.get('documents',{'resume':packet.get('document')}))
            body = ('''<!doctype html><meta charset="utf-8"><title>Yapply execution review</title>
<style>body{font:17px system-ui;max-width:900px;margin:40px auto;padding:24px;background:#f6f7fb;color:#172033}button{font:inherit;padding:10px;margin:5px}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:white;padding:20px} .notice{padding:18px;background:#fff1b9}</style>
<h1>Application packet review</h1><p class="notice">NOTICE</p>
<p>IDENTITY</p>''' +
                   '<dl>' + answer_rows +
                   '</dl><p>' + html.escape(packet.get("declaration", "Approval covers only this exact packet.")) + '</p><p>' + document_links + '<a target="_blank" rel="noreferrer" href="/evidence?token=' + token + '">View prepared form</a></p>' +
                   '<details><summary>Packet sources and document hash</summary><pre>' + html.escape(json.dumps(packet, indent=2)) + '''</pre></details>
<p>Preparation enters answers and uploads documents. Approval authorizes submission of the displayed packet to the displayed destination.</p>
<button data-action="prepare">Prepare form</button><button data-action="approve">Approve this packet</button>
<button data-action="submit">Submit approved packet</button><button data-action="revoke">Revoke approval</button>
<button data-action="takeover">Take over browser</button><button data-action="resume">Return control</button>
<button data-action="stop">Stop browser</button><button data-action="reconcile">Reconcile outcome</button>
<button data-action="status">Refresh status</button><pre id="status">Ready</pre><script>
const token=TOKEN, packetHash=HASH;
history.replaceState(null,'','/');
for(const b of document.querySelectorAll('button'))b.onclick=async()=>{
const action=b.dataset.action; b.disabled=true;
try{const r=await fetch('/api/'+action,{method:action==='status'?'GET':'POST',headers:{Authorization:'Bearer '+token,'Content-Type':'application/json'},body:action==='status'?undefined:JSON.stringify({packet_hash:packetHash})});
const result=await r.json();document.querySelector('#status').textContent=JSON.stringify(result,null,2);if(r.ok&&['prepare','resume'].includes(action))location.href='/?token='+encodeURIComponent(token);}catch(e){document.querySelector('#status').textContent='Service unavailable';}finally{b.disabled=false;}};
</script>''')
            body = body.replace("TOKEN", json.dumps(token)).replace("HASH", json.dumps(fingerprint)).replace('NOTICE',html.escape(notice)).replace('IDENTITY',html.escape(identity_text))
            self.send(body, content_type="text/html; charset=utf-8")

        def do_POST(self):
            if (self.headers.get("Host") != origin.removeprefix("http://")
                    or self.headers.get("Origin") != origin or not self.authorized()
                    or self.headers.get("Content-Type") != "application/json"):
                return self.send('{"error":"unauthorized_origin"}', 403)
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 8192:
                    return self.send('{"error":"invalid_body"}', 400)
                body = json.loads(self.rfile.read(length))
                action = self.path.removeprefix("/api/")
                if action == "approve":
                    result = service.state.approve(app, body["packet_hash"], "local-user")
                elif action == "revoke":
                    service.state.revoke(app)
                    result = {"revoked": True}
                elif action in ("prepare", "submit", "takeover", "resume", "stop", "reconcile"):
                    result = getattr(service, action)()
                else:
                    return self.send('{"error":"unknown_operation"}', 404)
                self.send(canonical({"result": result, "state": service.state.status(app)["state"]}))
            except (ExecutionError, KeyError, ValueError) as exc:
                self.send(canonical({"error": str(exc) if isinstance(exc, ExecutionError) else "invalid_request"}), 409)

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    origin = "http://127.0.0.1:" + str(server.server_port)
    return server, origin + "/?token=" + token
