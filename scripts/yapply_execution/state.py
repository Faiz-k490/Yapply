"""Transactional packets, approval, budgets and conservative submission receipts."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import math
from pathlib import Path
import sqlite3
import time
import uuid


from .common import ExecutionError, canonical, digest, file_hash, atomic_json


class ClosingConnection(sqlite3.Connection):
    def __exit__(self, *args):
        try:
            return super().__exit__(*args)
        finally:
            self.close()


class State:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = self.root / "state.sqlite3"
        with self.connect() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS applications (
                    id TEXT PRIMARY KEY, packet TEXT NOT NULL, hash TEXT NOT NULL,
                    state TEXT NOT NULL, approval TEXT, generation TEXT,
                    operations INTEGER NOT NULL DEFAULT 0, seconds REAL NOT NULL DEFAULT 0,
                    max_operations INTEGER NOT NULL, max_seconds REAL NOT NULL,
                    paused INTEGER NOT NULL DEFAULT 0, run_started REAL,
                    verification TEXT);
                CREATE TABLE IF NOT EXISTS attempts (
                    application TEXT PRIMARY KEY, id TEXT UNIQUE NOT NULL,
                    packet_hash TEXT NOT NULL, generation TEXT NOT NULL,
                    state TEXT NOT NULL, evidence TEXT, created REAL NOT NULL,
                    reconciliations INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY, application TEXT NOT NULL, kind TEXT NOT NULL,
                    detail TEXT NOT NULL, at REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS outbox (
                    application TEXT PRIMARY KEY, receipt TEXT NOT NULL, done INTEGER NOT NULL DEFAULT 0);
            """)
        self.path.chmod(0o600)

    def connect(self):
        db = sqlite3.connect(self.path, timeout=10, factory=ClosingConnection)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA synchronous=FULL")
        return db

    @contextmanager
    def transaction(self):
        db = self.connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def event(self, db, app, kind, detail=None):
        db.execute("INSERT INTO events(application,kind,detail,at) VALUES (?,?,?,?)",
                   (app, kind, canonical(detail or {}), time.time()))

    def row(self, db, app):
        row = db.execute("SELECT * FROM applications WHERE id=?", (app,)).fetchone()
        if row is None:
            raise ExecutionError("unknown_application")
        return row

    def packet(self, app):
        with self.connect() as db:
            return json.loads(self.row(db, app)["packet"])

    def validate_packet(self, packet):
        if packet.get('environment') == 'live':
            from .adapters.greenhouse_packet import validate
            return validate(packet, self.root)
        if packet.get("schema_version") != 1 or packet.get("environment") != "synthetic":
            raise ExecutionError("v2_requires_synthetic_packet")
        if packet.get("identity") != {"employer": "Example Robotics", "requisition": "SYN-001"}:
            raise ExecutionError("unsupported_application_identity")
        if set(packet.get("answers", {})) != {"name", "email", "relocate"}:
            raise ExecutionError("incomplete_packet")
        for answer in packet["answers"].values():
            if not isinstance(answer, dict) or not answer.get("source", "").startswith("synthetic:"):
                raise ExecutionError("missing_synthetic_provenance")
        values = {k: a.get("value") for k, a in packet["answers"].items()}
        if (not isinstance(values["name"], str) or not values["name"].strip()
                or not isinstance(values["email"], str) or not values["email"].endswith("@example.test")
                or values["relocate"] not in ("Yes", "No")):
            raise ExecutionError("invalid_synthetic_answers")
        if packet.get("declaration") != "I confirm these fictional test answers are accurate.":
            raise ExecutionError("unknown_declaration")
        doc = packet.get("document", {})
        path = Path(doc.get("path", "")).resolve()
        if self.root not in path.parents or not path.is_file() or file_hash(path) != doc.get("sha256"):
            raise ExecutionError("document_changed_or_outside_workspace")

    def put(self, app, packet, max_operations=300, max_seconds=1200):
        self.validate_packet(packet)
        if (type(max_operations) is not int or max_operations < 1
                or not isinstance(max_seconds, (int, float)) or not math.isfinite(max_seconds) or max_seconds <= 0):
            raise ExecutionError("invalid_limits")
        fingerprint = digest(packet)
        with self.transaction() as db:
            old = db.execute("SELECT * FROM applications WHERE id=?", (app,)).fetchone()
            if old:
                if old["hash"] == fingerprint:
                    return fingerprint
                if db.execute("SELECT 1 FROM attempts WHERE application=?", (app,)).fetchone():
                    raise ExecutionError("attempt_requires_reconciliation")
                if old["generation"]:
                    raise ExecutionError("stop_worker_before_packet_change")
                db.execute("UPDATE applications SET packet=?,hash=?,state='packet_ready',approval=NULL,verification=NULL WHERE id=?",
                           (canonical(packet), fingerprint, app))
            else:
                db.execute("INSERT INTO applications(id,packet,hash,state,max_operations,max_seconds) VALUES (?,?,?,'packet_ready',?,?)",
                           (app, canonical(packet), fingerprint, max_operations, max_seconds))
            self.event(db, app, "packet_saved", {"hash": fingerprint})
        return fingerprint

    def approve(self, app, fingerprint, actor, ttl=86400):
        if actor not in ("local-user", "synthetic-test-user") or not 0 < ttl <= 86400:
            raise ExecutionError("invalid_approval")
        with self.transaction() as db:
            row = self.row(db, app)
            self.validate_packet(json.loads(row["packet"]))
            packet = json.loads(row['packet'])
            if packet.get('environment') == 'live':
                if actor != 'local-user':
                    raise ExecutionError('live_approval_requires_local_user')
                if not row['verification'] or row['paused']:
                    raise ExecutionError('prepare_and_verify_live_packet_first')
                if any(a['required'] and a.get('value') in (None, '', []) for a in packet['answers'].values()):
                    raise ExecutionError('required_answer_missing')
            if fingerprint != row["hash"]:
                raise ExecutionError("stale_packet_approval")
            if db.execute("SELECT 1 FROM attempts WHERE application=?", (app,)).fetchone():
                raise ExecutionError("attempt_already_recorded")
            approval = {"id": str(uuid.uuid4()), "packet_hash": fingerprint, "actor": actor,
                        "issued_at": time.time(), "expires_at": time.time() + ttl}
            db.execute("UPDATE applications SET approval=? WHERE id=?", (canonical(approval), app))
            self.event(db, app, "approved", approval)
        return approval

    def capture_demographics(self, app, generation, demographics):
        """Only observed demographic fields may change during a retained live run."""
        with self.transaction() as db:
            row = self.row(db, app)
            if row['generation'] != generation or db.execute('SELECT 1 FROM attempts WHERE application=?',(app,)).fetchone():
                raise ExecutionError('cannot_update_packet_after_attempt_or_ownership_loss')
            packet = json.loads(row['packet'])
            if packet.get('environment') != 'live':raise ExecutionError('live_packet_required')
            for key, answer in demographics.items():
                if (not answer.get('demographic') or answer.get('source',{}).get('type')!='simplify-autofill'
                        or (key in packet['answers'] and not packet['answers'][key].get('demographic'))):
                    raise ExecutionError('only_demographics_may_be_captured')
                packet['answers'][key] = answer
            self.validate_packet(packet)
            fingerprint = digest(packet)
            if fingerprint != row['hash']:
                db.execute('UPDATE applications SET packet=?,hash=?,approval=NULL,verification=NULL WHERE id=?',
                           (canonical(packet),fingerprint,app))
                self.event(db,app,'demographics_captured',{'packet_hash':fingerprint})
            return packet

    def revoke(self, app):
        with self.transaction() as db:
            self.row(db, app)
            db.execute("UPDATE applications SET approval=NULL WHERE id=?", (app,))
            self.event(db, app, "approval_revoked")

    def start(self, app):
        with self.transaction() as db:
            row = self.row(db, app)
            if row["generation"]:
                raise ExecutionError("worker_already_owned")
            if db.execute("SELECT 1 FROM applications WHERE generation IS NOT NULL").fetchone():
                raise ExecutionError("workspace_busy")
            if row["paused"]:
                raise ExecutionError("paused")
            if db.execute("SELECT 1 FROM attempts WHERE application=?", (app,)).fetchone():
                raise ExecutionError("attempt_requires_reconciliation")
            self.validate_packet(json.loads(row["packet"]))
            if row["seconds"] >= row["max_seconds"] or row["operations"] >= row["max_operations"]:
                raise ExecutionError("budget_exhausted")
            generation = str(uuid.uuid4())
            db.execute("UPDATE applications SET generation=?,run_started=?,state='executing',verification=NULL WHERE id=?",
                       (generation, time.time(), app))
            self.event(db, app, "started", {"generation": generation})
        return generation

    def reserve(self, app, generation, elapsed, operation):
        """Reserve before dispatch. One owner supplies monotonic elapsed time."""
        with self.transaction() as db:
            row = self.row(db, app)
            if generation != row["generation"]:
                raise ExecutionError("ownership_lost")
            if row["paused"]:
                raise ExecutionError("paused")
            if db.execute("SELECT 1 FROM attempts WHERE application=?", (app,)).fetchone():
                raise ExecutionError("observe_only_after_attempt")
            remaining = row["max_seconds"] - row["seconds"] - elapsed
            if row["operations"] >= row["max_operations"] or remaining <= 0:
                raise ExecutionError("budget_exhausted")
            self.validate_packet(json.loads(row["packet"]))
            db.execute("UPDATE applications SET operations=operations+1 WHERE id=?", (app,))
            self.event(db, app, "operation_reserved", {"operation": operation})
            return remaining

    def pause(self, app, paused=True):
        with self.transaction() as db:
            self.row(db, app)
            db.execute("UPDATE applications SET paused=?,verification=NULL WHERE id=?", (int(paused), app))
            self.event(db, app, "paused" if paused else "resumed")

    def verified(self, app, generation, observation):
        with self.transaction() as db:
            row = self.row(db, app)
            if row["generation"] != generation or row["paused"]:
                raise ExecutionError("ownership_lost_or_paused")
            verification = {"packet_hash": row["hash"], "generation": generation,
                            "at": time.time(), "observation": observation}
            db.execute("UPDATE applications SET verification=?,state='verifying' WHERE id=?", (canonical(verification), app))
            self.event(db, app, "verified", {"hash": digest(observation)})

    def intent(self, app, generation, elapsed):
        with self.transaction() as db:
            row = self.row(db, app)
            if db.execute("SELECT 1 FROM attempts WHERE application=?", (app,)).fetchone():
                raise ExecutionError("attempt_already_recorded_never_reclick")
            if row["generation"] != generation or row["paused"]:
                raise ExecutionError("ownership_lost_or_paused")
            self.validate_packet(json.loads(row["packet"]))
            approval = json.loads(row["approval"] or "null")
            verification = json.loads(row["verification"] or "null")
            if not approval or approval["packet_hash"] != row["hash"] or approval["expires_at"] <= time.time():
                raise ExecutionError("approval_required")
            if (not verification or verification["packet_hash"] != row["hash"]
                    or verification["generation"] != generation or time.time() - verification["at"] > 15):
                raise ExecutionError("fresh_verification_required")
            if row["operations"] >= row["max_operations"] or row["seconds"] + elapsed >= row["max_seconds"]:
                raise ExecutionError("budget_exhausted")
            attempt = str(uuid.uuid4())
            db.execute("INSERT INTO attempts(application,id,packet_hash,generation,state,evidence,created) VALUES (?,?,?,?,'outcome_uncertain',NULL,?)",
                       (app, attempt, row["hash"], generation, time.time()))
            db.execute("UPDATE applications SET state='outcome_uncertain',operations=operations+1 WHERE id=?", (app,))
            self.event(db, app, "submission_intent", {"attempt_id": attempt, "approval_id": approval["id"]})
        return attempt

    def reserve_reconciliation(self, app):
        with self.transaction() as db:
            attempt = db.execute("SELECT * FROM attempts WHERE application=?", (app,)).fetchone()
            if not attempt or attempt["reconciliations"] >= 3:
                raise ExecutionError("reconciliation_budget_exhausted")
            db.execute("UPDATE attempts SET reconciliations=reconciliations+1 WHERE application=?", (app,))
            self.event(db, app, "reconciliation_reserved")

    def dispatch_allowed(self, app, generation, elapsed):
        with self.connect() as db:
            row = self.row(db, app)
            approval = json.loads(row["approval"] or "null")
            attempt = db.execute("SELECT * FROM attempts WHERE application=?", (app,)).fetchone()
            if (row["paused"] or row["generation"] != generation or not approval
                    or approval["expires_at"] <= time.time() or approval["packet_hash"] != row["hash"]
                    or row["seconds"] + elapsed >= row["max_seconds"] or not attempt
                    or attempt["generation"] != generation):
                raise ExecutionError("dispatch_cancelled_reconcile_intent")

    def confirm(self, app, receipt):
        evidence_path = self.root / ("confirmation-" + digest(receipt) + ".json")
        atomic_json(evidence_path, receipt)
        with self.transaction() as db:
            row = self.row(db, app)
            packet = json.loads(row["packet"])
            attempt = db.execute("SELECT * FROM attempts WHERE application=?", (app,)).fetchone()
            if (not attempt or receipt.get("application") != app or receipt.get("packet_hash") != row["hash"]
                    or receipt.get("identity") != packet["identity"] or not receipt.get("confirmation_id")):
                raise ExecutionError("confirmation_does_not_match")
            if packet.get('environment') == 'live':
                from .adapters.greenhouse_packet import validate_receipt
                validate_receipt(packet, receipt, self.root)
            if attempt["state"] == "confirmed":
                evidence = json.loads(attempt["evidence"])
                if file_hash(evidence["path"]) != evidence["sha256"]:
                    raise ExecutionError("confirmation_evidence_changed")
                if json.loads(Path(evidence["path"]).read_text()) != receipt:
                    raise ExecutionError("conflicting_confirmation")
                return
            db.execute("UPDATE attempts SET state='confirmed',evidence=? WHERE application=?",
                       (canonical({"path": str(evidence_path), "sha256": file_hash(evidence_path)}), app))
            db.execute("UPDATE applications SET state='submitted' WHERE id=?", (app,))
            db.execute("INSERT INTO outbox VALUES (?,?,0) ON CONFLICT(application) DO NOTHING", (app, canonical(receipt)))
            self.event(db, app, "submission_confirmed", {"confirmation_id": receipt["confirmation_id"]})

    def project(self):
        with self.transaction() as db:
            # Full projection means a retry repairs a partial or missing file.
            rows = db.execute("SELECT * FROM outbox").fetchall()
            for row in rows:
                attempt = db.execute("SELECT evidence FROM attempts WHERE application=?", (row["application"],)).fetchone()
                evidence = json.loads(attempt["evidence"])
                if file_hash(evidence["path"]) != evidence["sha256"]:
                    raise ExecutionError("confirmation_evidence_changed")
            if rows and any(json.loads(self.row(db,r['application'])['packet']).get('environment')=='live' for r in rows):
                from .live import project_live
                for row in rows:
                    packet=json.loads(self.row(db,row['application'])['packet'])
                    if packet['environment']!='live':raise ExecutionError('mixed_environment_projection')
                    attempt=db.execute('SELECT * FROM attempts WHERE application=?',(row['application'],)).fetchone()
                    project_live(packet,json.loads(row['receipt']),dict(attempt))
                db.execute('UPDATE outbox SET done=1')
                return {'environment':'live','applications':len(rows)}
            tracker = {"environment": "synthetic", "applications": {
                row["application"]: {"status": "applied", "confirmation": json.loads(row["receipt"])} for row in rows}}
            atomic_json(self.root / "tracker.json", tracker)
            db.execute("UPDATE outbox SET done=1")
        return tracker

    def stop(self, app, generation, elapsed):
        with self.transaction() as db:
            row = self.row(db, app)
            if row["generation"] != generation:
                return
            db.execute("UPDATE applications SET generation=NULL,run_started=NULL,seconds=seconds+?,verification=NULL,state=CASE WHEN state IN ('submitted','outcome_uncertain') THEN state ELSE 'stopped' END WHERE id=?",
                       (max(0, elapsed), app))
            self.event(db, app, "stopped")

    def recover(self):
        """Caller MUST hold the exclusive service lock and have reaped its old worker."""
        with self.transaction() as db:
            for row in db.execute("SELECT * FROM applications WHERE generation IS NOT NULL").fetchall():
                elapsed = time.time() - (row["run_started"] or time.time())
                if elapsed < 0:
                    elapsed = row["max_seconds"]  # A clock rollback cannot renew allowance.
                db.execute("UPDATE applications SET generation=NULL,verification=NULL,run_started=NULL,seconds=seconds+?,state=CASE WHEN state IN ('submitted','outcome_uncertain') THEN state ELSE 'reconciliation_required' END WHERE id=?",
                           (elapsed, row["id"]))
                self.event(db, row["id"], "owner_recovered")

    def status(self, app):
        with self.connect() as db:
            row = dict(self.row(db, app))
            for key in ("packet", "approval", "verification"):
                row[key] = json.loads(row[key]) if row[key] else None
            attempt = db.execute("SELECT * FROM attempts WHERE application=?", (app,)).fetchone()
            row["attempt"] = dict(attempt) if attempt else None
            outbox = db.execute("SELECT done FROM outbox WHERE application=?", (app,)).fetchone()
            row["tracker_synchronized"] = bool(outbox and outbox["done"])
            return row
