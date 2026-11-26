"""Single-owner service and watchdog for reviewed synthetic and live runs."""
from __future__ import annotations

from contextlib import ExitStack
import fcntl
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import threading
import time

from .fixture import APP
from .state import ExecutionError, State, atomic_json, canonical, digest


class BrowserProcess:
    def __init__(self, root, portal, lock_fd, headless=True):
        env = dict(os.environ)
        scripts = str(Path(__file__).resolve().parents[1])
        env["PYTHONPATH"] = scripts + os.pathsep + env.get("PYTHONPATH", "")
        self.stderr = (Path(root) / "browser-errors.log").open("a")
        (Path(root) / "browser-errors.log").chmod(0o600)
        self.process = subprocess.Popen(
            [sys.executable, "-m", "yapply_execution.browser_worker"], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=self.stderr, text=True, bufsize=1,
            pass_fds=(lock_fd,), start_new_session=True, env=env)
        self.closed = False
        self.kill_lock = threading.Lock()
        self.buffer = b""
        try:
            self.process.stdin.write(canonical({"origin": portal.origin, "nonce": portal.nonce,
                                               "profile": str(Path(root) / "browser-profile"),
                                               "root": str(Path(root).resolve()), "headless": headless,
                                               "lock_fd": lock_fd, "packet": getattr(portal, "packet", None)}) + "\n")
            self.process.stdin.flush()
            response = self.receive(30)
            if not response.get("ready"):
                raise ExecutionError("browser_startup_failed")
        except BaseException:
            self.kill()
            raise

    def receive(self, timeout):
        deadline = time.monotonic() + timeout
        while b"\n" not in self.buffer:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([self.process.stdout], [], [], remaining)[0]:
                self.kill()
                raise ExecutionError("browser_timeout_worker_stopped")
            chunk = os.read(self.process.stdout.fileno(), 65536)
            if not chunk:
                raise ExecutionError("browser_disconnected")
            self.buffer += chunk
            if len(self.buffer) > 1_000_000:
                self.kill()
                raise ExecutionError("worker_response_too_large")
        line, self.buffer = self.buffer.split(b"\n", 1)
        try:
            return json.loads(line)
        except ValueError as exc:
            raise ExecutionError("invalid_worker_response") from exc

    def call(self, operation, timeout=10, **args):
        if self.closed or self.process.poll() is not None:
            raise ExecutionError("browser_not_running")
        # Watchdog lives outside the browser process and does not depend on its RPC loop.
        watchdog = threading.Timer(timeout, self.kill)
        watchdog.daemon = True
        watchdog.start()
        try:
            self.process.stdin.write(canonical(dict(operation=operation, **args)) + "\n")
            self.process.stdin.flush()
            reply = self.receive(timeout + 0.5)
            if not reply.get("ok"):
                raise ExecutionError(reply.get("error", "browser_operation_failed"))
            return reply.get("result", {})
        except (BrokenPipeError, OSError, ValueError) as exc:
            if isinstance(exc, ExecutionError):
                raise
            raise ExecutionError("browser_disconnected") from exc
        finally:
            watchdog.cancel()

    def kill(self):
        with self.kill_lock:
            self.closed = True
            if self.process.poll() is None:
                try:
                    os.killpg(self.process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                self.process.wait(timeout=3)

    def close(self):
        if not self.closed and self.process.poll() is None:
            try:
                self.call("close", timeout=3)
                self.process.wait(timeout=3)
            except (ExecutionError, subprocess.TimeoutExpired):
                self.kill()
        self.kill()
        for stream in (self.process.stdin, self.process.stdout, self.stderr):
            stream.close()


class Service:
    def __init__(self, root, portal, headless=True, app=APP):
        self.app = app
        self.live = getattr(portal, "environment", "synthetic") == "live"
        self.blocked = None
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.lock = (self.root / "service.lock").open("a")
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            self.lock.close()
            raise ExecutionError("service_already_owned") from exc
        self.legacy_locks = ExitStack()
        if self.live:
            try:
                from .live import preflight
                workspace = Path(portal.packet['workspace'])
                for name in ('batch.lock','worker.lock'):
                    handle = self.legacy_locks.enter_context((workspace/'.yapply/execution'/name).open('a'))
                    fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
                preflight(workspace,self.app)
            except BaseException:
                self.legacy_locks.close()
                self.lock.close()
                raise
        self.state = State(self.root)
        self.state.recover()
        self.portal, self.headless = portal, headless
        self.browser = None
        self.generation = None
        self.started = None
        self.mutex = threading.RLock()
        self.hold_timer = None

    def elapsed(self):
        return max(0, time.monotonic() - self.started) if self.started else 0

    def spawn(self):
        self.browser = BrowserProcess(self.root, self.portal, self.lock.fileno(), self.headless)

    def action(self, operation, timeout=10, **args):
        remaining = self.state.reserve(self.app, self.generation, self.elapsed(), operation)
        return self.browser.call(operation, timeout=min(timeout, remaining), **args)

    def prepare(self):
        with self.mutex:
            if self.browser:
                raise ExecutionError("session_already_open")
            self.generation = self.state.start(self.app)
            self.started = time.monotonic()
            try:
                self.spawn()
                self.action("open", timeout=25 if self.live else 10)
                packet = self.state.packet(self.app)
                if self.live:
                    self.fill_live()
                    self.capture_demographics()
                else:
                    for key, label in (("name", "Full name"), ("email", "Email"), ("relocate", "Willing to relocate")):
                        self.action("set", label=label, kind="select" if key == "relocate" else "text", value=packet["answers"][key]["value"])
                    self.action("set", label="Resume", kind="file", value=packet["document"]["path"])
                    self.action("advance", timeout=45)
                observation = self.verify(require_checked=False)
                self.action("snapshot", path=str(self.root / "review.png"))
                self.hold_timer = threading.Timer(600, self.stop)
                self.hold_timer.daemon = True
                self.hold_timer.start()
                return observation
            except ExecutionError as exc:
                if self.live and self.browser and not self.browser.closed:
                    self.blocked = str(exc)
                    self.state.pause(self.app, True)
                    self.hold_timer = threading.Timer(600, self.stop)
                    self.hold_timer.daemon = True
                    self.hold_timer.start()
                else:
                    self.stop()
                raise
            except BaseException:
                self.stop()
                raise

    def fill_live(self):
        """Reapply the pinned packet after autofill or a pre-submit handoff."""
        packet = self.state.packet(self.app)
        for key, answer in packet['answers'].items():
            if not answer.get('demographic'):
                self.action('set', key=key, answer=answer)
        for key, document in packet['documents'].items():
            self.action('upload', key=key, document=document, timeout=20)

    def capture_demographics(self):
        observation = self.action('inspect_review')
        if observation['unknown_controls']:
            raise ExecutionError('unmapped_controls_see_review_observation')
        if observation['missing_demographics']:
            raise ExecutionError('demographic_user_takeover_required')
        if observation.get('invalid_controls'):
            raise ExecutionError('form_validation_errors_see_review_observation')
        packet = self.state.capture_demographics(self.app,self.generation,observation['demographics'])
        self.portal.packet = packet
        self.action('update_packet',packet=packet)
        return packet

    def verify(self, require_checked=True):
        packet = self.state.packet(self.app)
        observation = self.action("inspect_review")
        if self.live:
            expected = {k: (v['value'] if v['value'] is not None else ([] if v['kind']=='multiselect' else '')) for k,v in packet['answers'].items()}
            if (observation['unknown_controls'] or observation['missing_demographics'] or observation.get('invalid_controls')
                    or observation['answers'] != expected
                    or any(observation['documents'].get(k,{}).get('sha256')!=v['sha256'] for k,v in packet['documents'].items())):
                raise ExecutionError('review_does_not_match_packet')
            self.state.verified(self.app,self.generation,observation)
            return observation
        if (observation["answers"] != {k: v["value"] for k, v in packet["answers"].items()}
                or observation["document_sha256"] != packet["document"]["sha256"]
                or observation["filename"] != "Uploaded: " + Path(packet["document"]["path"]).name
                or observation["declaration"] != packet["declaration"]
                or (require_checked and not observation["checked"])):
            raise ExecutionError("review_does_not_match_packet")
        self.state.verified(self.app, self.generation, observation)
        return observation

    def submit(self, fault=None):
        with self.mutex:
            if not self.browser or not self.generation:
                raise ExecutionError("prepare_application_first")
            if self.state.status(self.app)["attempt"]:
                raise ExecutionError("attempt_already_recorded_never_reclick")
            approval = self.state.status(self.app)["approval"]
            if not approval or approval["expires_at"] <= time.time():
                raise ExecutionError("approval_required")
            packet = self.state.packet(self.app)
            if not self.live:
                self.action("set", label=packet["declaration"], kind="checkbox", value=True)
            self.verify()
            attempt = self.state.intent(self.app, self.generation, self.elapsed())
            if fault == "before_click":
                self.browser.kill()
                self.stop()
                return {"state": "outcome_uncertain", "attempt_id": attempt}
            self.state.dispatch_allowed(self.app, self.generation, self.elapsed())
            try:
                result = self.browser.call("submit", attempt_id=attempt, timeout=10)
                if result.get("receipt"):
                    self.record_confirmation(result["receipt"])
                return self.state.status(self.app)
            except ExecutionError:
                return self.state.status(self.app)  # Intent already durable: no repeat click.

    def record_confirmation(self, receipt):
        packet = self.state.packet(self.app)
        if self.live:
            from .adapters.greenhouse_packet import validate_receipt
            validate_receipt(packet,receipt,self.root)
        elif (receipt.get("answers") != {k: v["value"] for k, v in packet["answers"].items()}
                or receipt.get("document_sha256") != packet["document"]["sha256"]):
            raise ExecutionError("receipt_payload_mismatch")
        self.state.confirm(self.app, receipt)
        try:
            self.state.project()
        except (OSError, ExecutionError):
            with self.state.transaction() as db:
                self.state.event(db, self.app, "tracker_projection_pending")
        if self.browser and not self.browser.closed:
            try:
                self.browser.call("snapshot", path=str(self.root / "confirmation.png"), timeout=10)
            except ExecutionError:
                pass  # The durable receipt remains authoritative without a screenshot.

    def reconcile(self):
        with self.mutex:
            status = self.state.status(self.app)
            if not status["attempt"]:
                raise ExecutionError("no_submission_attempt")
            if status["state"] == "submitted":
                self.state.project()
                return self.state.status(self.app)
            self.state.reserve_reconciliation(self.app)
            if not self.browser or self.browser.closed or self.browser.process.poll() is not None:
                if self.browser:
                    self.browser.close()
                self.spawn()
            # An independent short observation reserve; no fill/submit operation is allowed here.
            result = self.browser.call("reconcile", timeout=10)
            if result.get("receipt"):
                self.record_confirmation(result["receipt"])
            return self.state.status(self.app)

    def takeover(self):
        self.state.pause(self.app, True)
        # Any action already dispatched can finish; caller gets a suspended session afterward.
        with self.mutex:
            return {"state": "user_control", "headless": self.headless}

    def resume(self):
        with self.mutex:
            if not self.browser:
                raise ExecutionError("session_expired_prepare_again")
            if self.state.status(self.app)["attempt"]:
                raise ExecutionError("reconcile_before_resume")
            self.state.pause(self.app, False)
            try:
                if self.live:
                    self.fill_live()
                    self.capture_demographics()
                    self.blocked = None
                observation = self.verify(require_checked=False)
                if self.live:
                    self.action('snapshot', path=str(self.root / 'review.png'))
                return observation
            except BaseException:
                self.state.pause(self.app, True)
                raise

    def stop(self):
        # Interrupt an in-flight RPC without waiting for the service's operation mutex.
        browser = self.browser
        if browser:
            browser.kill()
        with self.mutex:
            if self.hold_timer:
                self.hold_timer.cancel()
                self.hold_timer = None
            if self.browser:
                self.browser.close()
                self.browser = None
            if self.generation:
                self.state.stop(self.app, self.generation, self.elapsed())
                self.generation = None
                self.started = None

    def receipt_summary(self):
        status = self.state.status(self.app)
        summary = {"environment": "live" if self.live else "synthetic", "state": status["state"], "packet_hash": status["hash"],
                   "server_submission_count": None if self.live else self.portal.count(), "browser_operations": status["operations"],
                   "automated_seconds": round(status["seconds"] + self.elapsed(), 3), "model_calls": 0,
                   "tracker_synchronized": status["tracker_synchronized"],
                   "attempt": status["attempt"], "approval": status["approval"]}
        atomic_json(self.root / "run-receipt.json", summary)
        return summary

    def close(self):
        self.stop()
        self.legacy_locks.close()
        self.lock.close()
