"""Fictional multi-page employer with durable server-side acceptance."""
from __future__ import annotations

import base64
import hashlib
import html
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import socket
import sqlite3
import threading
from urllib.parse import urlsplit
import uuid

from .state import ClosingConnection, atomic_json, canonical, digest

APP = "synthetic-intern"
IDENTITY = {"employer": "Example Robotics", "requisition": "SYN-001"}
DECLARATION = "I confirm these fictional test answers are accurate."


def make_packet(root):
    from reportlab.pdfgen import canvas
    root = Path(root)
    doc = root / "fictional-resume.pdf"
    c = canvas.Canvas(str(doc))
    c.drawString(60, 760, "Jordan Lee - Fictional applicant")
    c.drawString(60, 735, "jordan@example.test - Synthetic application test only")
    c.save()
    doc.chmod(0o600)
    packet = {"schema_version": 1, "environment": "synthetic", "identity": IDENTITY,
              "answers": {k: {"value": v, "source": "synthetic:fixture-v1"} for k, v in
                          {"name": "Jordan Lee", "email": "jordan@example.test", "relocate": "Yes"}.items()},
              "document": {"kind": "resume", "path": str(doc.resolve()),
                           "sha256": hashlib.sha256(doc.read_bytes()).hexdigest()},
              "declaration": DECLARATION}
    atomic_json(root / "packet.json", packet)
    return packet


class Portal:
    def __init__(self, root, packet, mode="normal", port=0):
        self.root, self.packet, self.mode = Path(root), packet, mode
        self.path = self.root / "portal.sqlite3"
        self.nonce = uuid.uuid4().hex
        with sqlite3.connect(self.path, factory=ClosingConnection) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS drafts (application TEXT PRIMARY KEY, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS receipts (id INTEGER PRIMARY KEY, application TEXT NOT NULL, data TEXT NOT NULL);
            """)
        self.path.chmod(0o600)
        portal = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def send(self, body, status=200, content_type="text/html; charset=utf-8"):
                encoded = body.encode()
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(encoded)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Yapply-Synthetic", portal.nonce)
                self.end_headers()
                try:
                    self.wfile.write(encoded)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def do_GET(self):
                path = urlsplit(self.path).path
                if path == "/health":
                    self.send(canonical({"environment": "synthetic", "nonce": portal.nonce}), content_type="application/json")
                elif path == "/apply":
                    self.send(portal.form())
                elif path == "/review":
                    self.send(portal.review())
                elif path == "/receipt":
                    receipt = portal.receipt()
                    if receipt:
                        self.send(portal.page('<h2>Application received</h2><pre id="receipt">' + html.escape(canonical(receipt)) + '</pre>'))
                    else:
                        self.send(portal.page('<h2>No confirmed receipt available</h2>'), 404)
                else:
                    self.send("Not found", 404)

            def do_POST(self):
                if self.headers.get("Origin") != portal.origin:
                    return self.send("Invalid origin", 403)
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= 2_000_000:
                        return self.send("Invalid body size", 413)
                    body = json.loads(self.rfile.read(length))
                    if self.path == "/draft":
                        data = portal.save_draft(body)
                        self.send(canonical(data), content_type="application/json")
                    elif self.path == "/submit":
                        receipt = portal.accept(body)
                        if portal.mode == "drop_response":
                            self.close_connection = True
                            try:
                                self.connection.shutdown(socket.SHUT_RDWR)
                            except OSError:
                                pass
                            self.connection.close()
                        else:
                            self.send(canonical(receipt), content_type="application/json")
                    else:
                        self.send("Not found", 404)
                except (ValueError, KeyError, TypeError):
                    self.send("Validation rejected", 422)

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.origin = "http://127.0.0.1:" + str(self.server.server_port)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def start(self):
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    def page(self, body):
        return ('<!doctype html><meta charset="utf-8"><title>Yapply synthetic employer</title>'
                '<style>body{font:17px system-ui;max-width:760px;margin:40px auto;padding:24px}'
                'label{display:block;margin:16px 0}input,select,button{font:inherit;padding:8px}'
                'pre{white-space:pre-wrap;overflow-wrap:anywhere} .notice{background:#fff3c5;padding:16px}</style>'
                '<p class="notice">Synthetic local test. No real application is sent.</p>'
                '<h1>Example Robotics</h1><p id="requisition">SYN-001</p>' + body)

    def form(self):
        return self.page('''<h2>Applicant information</h2><form id="application">
<label>Full name<input id="name" required></label>
<label>Email<input id="email" type="email" required></label>
<label for="relocate">Willing to relocate</label><select id="relocate" required><option value="">Choose</option><option>Yes</option><option>No</option></select>
<label>Resume<input id="resume" type="file" accept=".pdf" required></label>
<button type="submit">Continue to review</button></form><p id="error"></p>
<script>document.querySelector('form').onsubmit=async e=>{e.preventDefault();
try{const f=document.querySelector('#resume').files[0];
const bytes=new Uint8Array(await f.arrayBuffer()); let binary=''; for(const b of bytes)binary+=String.fromCharCode(b);
const body={name:document.querySelector('#name').value,email:document.querySelector('#email').value,
relocate:document.querySelector('#relocate').value,filename:f.name,document:btoa(binary)};
const r=await fetch('/draft',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
if(!r.ok)throw Error('Validation rejected');location.href='/review';
}catch(err){document.querySelector('#error').textContent=err.message;}};</script>''')

    def save_draft(self, body):
        if (not body["name"] or not body["email"].endswith("@example.test")
                or body["relocate"] not in ("Yes", "No")):
            raise ValueError("invalid_answers")
        raw = base64.b64decode(body["document"], validate=True)
        if not raw.startswith(b"%PDF-"):
            raise ValueError("invalid_document")
        data = {k: body[k] for k in ("name", "email", "relocate", "filename")}
        data["document_sha256"] = hashlib.sha256(raw).hexdigest()
        with sqlite3.connect(self.path, factory=ClosingConnection) as db:
            db.execute("INSERT INTO drafts VALUES (?,?) ON CONFLICT(application) DO UPDATE SET data=excluded.data", (APP, canonical(data)))
        return data

    def draft(self):
        with sqlite3.connect(self.path, factory=ClosingConnection) as db:
            row = db.execute("SELECT data FROM drafts WHERE application=?", (APP,)).fetchone()
            return json.loads(row[0]) if row else None

    def review(self):
        draft = self.draft()
        if not draft:
            return self.page("<h2>No draft</h2>")
        fields = ''.join('<label>' + label + '<input id="' + key + '" readonly value="' + html.escape(draft[key], quote=True) + '"></label>'
                         for key, label in (("name", "Full name"), ("email", "Email"), ("relocate", "Willing to relocate")))
        return self.page('<h2>Review application</h2>' + fields +
                         '<p id="upload" data-sha256="' + draft["document_sha256"] + '">Uploaded: ' + html.escape(draft["filename"]) + '</p>' +
                         '<form><label><input id="declaration" type="checkbox" required>' + DECLARATION + '</label>' +
                         '<button type="submit">Submit application</button></form><p id="error"></p>' +
                         '<script>document.querySelector("form").onsubmit=async e=>{e.preventDefault();try{' +
                         'const r=await fetch("/submit",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({packet_hash:' +
                         json.dumps(digest(self.packet)) + ',declaration:document.querySelector("#declaration").checked})});' +
                         'if(!r.ok)throw Error("Validation rejected");location.href="/receipt";' +
                         '}catch(err){document.querySelector("#error").textContent="Outcome uncertain";}};</script>')

    def accept(self, body):
        draft = self.draft()
        if not draft or body.get("declaration") is not True or body.get("packet_hash") != digest(self.packet):
            raise ValueError("invalid_submission")
        expected = {k: v["value"] for k, v in self.packet["answers"].items()}
        if any(draft[k] != v for k, v in expected.items()) or draft["document_sha256"] != self.packet["document"]["sha256"]:
            raise ValueError("packet_mismatch")
        receipt = {"application": APP, "identity": IDENTITY, "packet_hash": digest(self.packet),
                   "confirmation_id": "SYN-" + uuid.uuid4().hex, "answers": expected,
                   "document_sha256": draft["document_sha256"]}
        # Deliberately accepts each valid POST separately: tests must detect duplicate clicks.
        with sqlite3.connect(self.path, factory=ClosingConnection) as db:
            db.execute("INSERT INTO receipts(application,data) VALUES (?,?)", (APP, canonical(receipt)))
        return receipt

    def receipt(self):
        with sqlite3.connect(self.path, factory=ClosingConnection) as db:
            row = db.execute("SELECT data FROM receipts WHERE application=? ORDER BY id DESC LIMIT 1", (APP,)).fetchone()
            return json.loads(row[0]) if row else None

    def count(self):
        with sqlite3.connect(self.path, factory=ClosingConnection) as db:
            return db.execute("SELECT COUNT(*) FROM receipts").fetchone()[0]
