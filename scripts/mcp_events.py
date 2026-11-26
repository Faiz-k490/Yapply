"""Durable MCP webhook subscriptions; no browser actions or candidate data."""
from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import ipaddress
import json
import secrets
import socket
import sqlite3
import ssl
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from standardwebhooks import Webhook

NAMES = ('yapply.command.ready', 'yapply.connection.test')
MAX_BODY = 256 * 1024


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False)


def iso(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat().replace('+00:00', 'Z')


class CallbackError(ValueError):
    pass


def validate_secret(secret):
    try:
        if not isinstance(secret, str) or not secret.startswith('whsec_'):
            raise ValueError()
        decoded = base64.b64decode(secret[6:], validate=True)
        if not 24 <= len(decoded) <= 64:
            raise ValueError()
    except (ValueError, TypeError) as exc:
        raise ValueError('Webhook secret must encode 24–64 random bytes with whsec_ prefix') from exc


def public_target(url):
    """Resolve on every connection; reject mixed public/private DNS answers."""
    p = urlsplit(url)
    if (p.scheme != 'https' or not p.hostname or p.username or p.password or p.fragment
            or p.port not in (None, 443) or any(c.isspace() for c in url)):
        raise CallbackError('unsafe_callback_url')
    try:
        addresses = list(dict.fromkeys(r[4][0] for r in socket.getaddrinfo(
            p.hostname, 443, type=socket.SOCK_STREAM)))
    except OSError as exc:
        raise CallbackError('dns_failure') from exc
    if not addresses:
        raise CallbackError('dns_failure')
    for address in addresses:
        ip = ipaddress.ip_address(address)
        if not ip.is_global or ip.is_multicast or ip.is_reserved or getattr(ip, 'ipv4_mapped', None):
            raise CallbackError('nonpublic_callback_address')
    return p, addresses[0]


class PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, hostname, address):
        super().__init__(hostname, timeout=10, context=ssl.create_default_context())
        self.address = address

    def connect(self):
        raw = socket.create_connection((self.address, 443), timeout=self.timeout)
        try:
            # DNS is not consulted again; certificate and SNI use the original host.
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


def post_webhook(url, body, headers):
    if len(body) > MAX_BODY:
        raise CallbackError('payload_too_large')
    p, address = public_target(url)
    connection = PinnedHTTPS(p.hostname, address)
    try:
        connection.request('POST', (p.path or '/') + ('?' + p.query if p.query else ''), body, headers)
        response = connection.getresponse()
        data = response.read(MAX_BODY + 1)
        if len(data) > MAX_BODY:
            raise CallbackError('response_too_large')
        # No redirects, cookies, proxies or ambient authorization headers.
        return response.status, data
    finally:
        connection.close()


def signed_headers(event_id, body, secret_list, subscription=None):
    now = datetime.now(timezone.utc)
    out = {'Content-Type': 'application/json', 'webhook-id': event_id,
           'webhook-timestamp': str(int(now.timestamp())),
           'webhook-signature': ' '.join(Webhook(s).sign(event_id, now, body.decode()) for s in secret_list)}
    if subscription:
        out['X-MCP-Subscription-Id'] = subscription
    return out


class Events:
    def __init__(self, directory: Path, principal: str, batches: list[str], post=post_webhook):
        self.path = directory / 'mcp.sqlite3'
        self.principal, self.batches, self.post = principal, set(batches), post
        directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        with self.db() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS subscriptions (
                    id TEXT PRIMARY KEY, owner TEXT NOT NULL, name TEXT NOT NULL,
                    arguments TEXT NOT NULL, url TEXT NOT NULL, secret TEXT NOT NULL,
                    old_secret TEXT, overlap REAL, expires REAL NOT NULL, active INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS events (
                    id TEXT PRIMARY KEY, owner TEXT NOT NULL, name TEXT NOT NULL,
                    data TEXT NOT NULL, payload TEXT NOT NULL, created REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS deliveries (
                    subscription TEXT NOT NULL, event TEXT NOT NULL, state TEXT NOT NULL,
                    attempts INTEGER NOT NULL, due REAL NOT NULL, status INTEGER,
                    PRIMARY KEY(subscription,event));
                CREATE TABLE IF NOT EXISTS acknowledgments (
                    event TEXT PRIMARY KEY, owner TEXT NOT NULL, at REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS verified_callbacks (
                    owner TEXT NOT NULL, url TEXT NOT NULL, secret_hash TEXT NOT NULL,
                    expires REAL NOT NULL, PRIMARY KEY(owner,url,secret_hash));
            ''')
        self.path.chmod(0o600)

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def authorize(self, name, arguments):
        if name not in NAMES or not isinstance(arguments, dict) or set(arguments) - {'batch', 'slug'}:
            raise ValueError('Unknown event or filter')
        if arguments.get('batch') not in self.batches:
            raise ValueError('Batch is outside this connection scope')
        if 'slug' in arguments and (not isinstance(arguments['slug'], str) or not arguments['slug']):
            raise ValueError('Invalid slug filter')

    def identity(self, name, arguments, url):
        return 'sub_' + hashlib.sha256(encoded([self.principal, name, arguments, url]).encode()).hexdigest()

    def subscribe(self, name, arguments, delivery, ttl_ms=None, cursor=None):
        self.authorize(name, arguments)
        if cursor is not None:
            raise ValueError('Cursor replay is not supported; inspect pending commands after reconnect')
        if set(delivery) != {'mode', 'url', 'secret'} or delivery['mode'] != 'webhook':
            raise ValueError('Only signed webhook delivery is supported')
        validate_secret(delivery['secret'])
        identity = self.identity(name, arguments, delivery['url'])
        if ttl_ms is not None and (isinstance(ttl_ms, bool) or not isinstance(ttl_ms, int) or ttl_ms <= 0):
            raise ValueError('ttlMs must be positive or null')
        secret_hash = hashlib.sha256(delivery['secret'].encode()).hexdigest()
        with self.db() as db:
            db.execute('DELETE FROM verified_callbacks WHERE expires<=?', (time.time(),))
            cached = db.execute('SELECT 1 FROM verified_callbacks WHERE owner=? AND url=? AND secret_hash=?',
                                (self.principal, delivery['url'], secret_hash)).fetchone()
        if not cached:
            challenge = secrets.token_urlsafe(32)
            body = encoded({'type': 'verification', 'challenge': challenge}).encode()
            try:
                status, response = self.post(delivery['url'], body,
                    signed_headers('verify_' + uuid.uuid4().hex, body, [delivery['secret']], identity))
                echoed = json.loads(response).get('challenge')
                if not 200 <= status < 300 or not isinstance(echoed, str) or not hmac.compare_digest(echoed, challenge):
                    raise CallbackError('challenge_mismatch')
            except (OSError, ValueError, AttributeError, http.client.HTTPException) as exc:
                reason = str(exc) if isinstance(exc, CallbackError) else 'verification_failed'
                raise CallbackError(reason) from exc
            with self.db() as db:
                db.execute('INSERT OR REPLACE INTO verified_callbacks VALUES (?,?,?,?)',
                           (self.principal, delivery['url'], secret_hash, time.time() + 300))
        now = time.time()
        expires = now + min(ttl_ms / 1000 if ttl_ms is not None else 86400, 86400)
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT * FROM subscriptions WHERE id=?', (identity,)).fetchone()
            rotating = old and old['active'] and old['expires'] > now and old['secret'] != delivery['secret']
            previous_secret = old['secret'] if rotating else (old['old_secret'] if old else None)
            overlap = now + 300 if rotating else (old['overlap'] if old else None)
            db.execute('INSERT OR REPLACE INTO subscriptions VALUES (?,?,?,?,?,?,?,?,?,1)',
                (identity, self.principal, name, encoded(arguments), delivery['url'], delivery['secret'],
                 previous_secret if overlap and overlap > now else None,
                 overlap if overlap and overlap > now else None, expires))
        return {'id': identity, 'refreshBefore': iso(expires), 'cursor': None, 'truncated': False}

    def unsubscribe(self, name, arguments, delivery):
        self.authorize(name, arguments)
        if set(delivery) != {'mode', 'url'} or delivery['mode'] != 'webhook':
            raise ValueError('Expected webhook mode and URL')
        identity = self.identity(name, arguments, delivery['url'])
        with self.db() as db:
            db.execute("UPDATE subscriptions SET active=0,secret='',old_secret=NULL WHERE id=? AND owner=?",
                       (identity, self.principal))
            db.execute('DELETE FROM verified_callbacks WHERE owner=? AND url=?', (self.principal, delivery['url']))
            db.execute("UPDATE deliveries SET state='cancelled' WHERE subscription=? AND state IN ('pending','sending')", (identity,))
        return {}

    def emit(self, name, data, key):
        self.authorize(name, {'batch': data['batch']})
        if set(data) != {'batch', 'slug', 'command_id'}:
            raise ValueError('Events contain identifiers only')
        identity = 'evt_' + hashlib.sha256(encoded([self.principal, name, key]).encode()).hexdigest()
        now = time.time()
        payload = encoded({'eventId': identity, 'name': name, 'timestamp': iso(now), 'data': data, 'cursor': None})
        with self.db() as db:
            old = db.execute('SELECT data FROM events WHERE id=?', (identity,)).fetchone()
            if old and old[0] != encoded(data):
                raise ValueError('Event key already exists with different data')
            db.execute('INSERT OR IGNORE INTO events VALUES (?,?,?,?,?,?)',
                       (identity, self.principal, name, encoded(data), payload, now))
        return {'event_id': identity}

    def acknowledge(self, event_id):
        with self.db() as db:
            if not db.execute('SELECT 1 FROM events WHERE id=? AND owner=?', (event_id, self.principal)).fetchone():
                raise ValueError('Unknown event')
            db.execute('INSERT OR IGNORE INTO acknowledgments VALUES (?,?,?)', (event_id, self.principal, time.time()))
        return {'event_id': event_id, 'tool_acknowledged': True,
                'meaning': 'Authenticated client called this tool; client identity is not proof that it is a Dot.'}

    def pump(self):
        """At-least-once delivery, durable leases, bounded retry; never executes work."""
        now = time.time()
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            # Retain pending work across server restarts. Subscription filters also apply to backlog.
            subscriptions = db.execute('SELECT * FROM subscriptions WHERE owner=? AND active=1 AND expires>?',
                                       (self.principal, now)).fetchall()
            for sub in subscriptions:
                filters = json.loads(sub['arguments'])
                if filters['batch'] not in self.batches:
                    db.execute("UPDATE subscriptions SET active=0,secret='',old_secret=NULL WHERE id=?", (sub['id'],))
                    continue
                for event in db.execute('SELECT * FROM events WHERE owner=? AND name=? AND created>?',
                                        (self.principal, sub['name'], now - 86400)).fetchall():
                    data = json.loads(event['data'])
                    if all(data.get(k) == v for k, v in filters.items()):
                        db.execute("INSERT OR IGNORE INTO deliveries VALUES (?,?,'pending',0,?,NULL)",
                                   (sub['id'], event['id'], now))
            row = db.execute('''SELECT d.*,s.url,s.secret,s.old_secret,s.overlap,e.payload
                FROM deliveries d JOIN subscriptions s ON s.id=d.subscription JOIN events e ON e.id=d.event
                WHERE s.owner=? AND s.active=1 AND s.expires>? AND d.due<=?
                  AND d.state IN ('pending','sending') ORDER BY d.due LIMIT 1''', (self.principal, now, now)).fetchone()
            if not row:
                return False
            db.execute("UPDATE deliveries SET state='sending',attempts=attempts+1,due=? WHERE subscription=? AND event=?",
                       (now + 60, row['subscription'], row['event']))
        body = row['payload'].encode()
        secret_list = [row['secret']]
        if row['old_secret'] and row['overlap'] > now:
            secret_list.append(row['old_secret'])
        status = None
        try:
            status, _ = self.post(row['url'], body, signed_headers(row['event'], body, secret_list, row['subscription']))
        except (OSError, ValueError, http.client.HTTPException):
            pass
        attempts = row['attempts'] + 1
        retry = status is None or status in (408, 425, 429) or status >= 500
        state = 'delivered' if status and 200 <= status < 300 else ('pending' if retry and attempts < 8 else 'failed')
        with self.db() as db:
            db.execute("UPDATE deliveries SET state=?,due=?,status=? WHERE subscription=? AND event=? AND state='sending'",
                       (state, time.time() + min(3600, 2 ** attempts), status, row['subscription'], row['event']))
            if status == 410:
                db.execute("UPDATE subscriptions SET active=0,secret='',old_secret=NULL WHERE id=?", (row['subscription'],))
        return True

    def status(self):
        with self.db() as db:
            return {'subscriptions': [dict(r) for r in db.execute(
                        'SELECT id,name,arguments,expires,active FROM subscriptions WHERE owner=?', (self.principal,))],
                    'deliveries': [dict(r) for r in db.execute('''SELECT d.event,d.state,d.attempts,d.status
                        FROM deliveries d JOIN subscriptions s ON s.id=d.subscription WHERE s.owner=?''', (self.principal,))],
                    'acknowledgments': [dict(r) for r in db.execute('SELECT event,at FROM acknowledgments WHERE owner=?', (self.principal,))],
                    'dot_connection_verified': False}
