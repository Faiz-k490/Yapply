"""V2 authority, budget, recovery and real synthetic browser acceptance tests."""
import copy
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from execution_service import initialize, run_demo
from yapply_execution.fixture import APP, IDENTITY, Portal
from yapply_execution.review import review_server
from yapply_execution.service import Service
from yapply_execution.state import ExecutionError, State, digest


class StateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "fixture"
        self.packet = initialize(self.root)
        self.state = State(self.root)

    def tearDown(self):
        self.temp.cleanup()

    def approved_run(self):
        self.state.approve(APP, digest(self.packet), "synthetic-test-user")
        generation = self.state.start(APP)
        self.state.verified(APP, generation, {"fixture": True})
        return generation

    def receipt(self):
        return {"application": APP, "identity": IDENTITY, "packet_hash": digest(self.packet), "confirmation_id": "SYN-test"}

    def test_packet_approval_is_exact_and_has_a_source(self):
        with self.assertRaisesRegex(ExecutionError, "stale_packet"):
            self.state.approve(APP, "different", "local-user")
        with self.assertRaisesRegex(ExecutionError, "invalid_approval"):
            self.state.approve(APP, digest(self.packet), "remote-model")
        gen = self.state.start(APP)
        self.state.verified(APP, gen, {})
        with self.assertRaisesRegex(ExecutionError, "approval_required"):
            self.state.intent(APP, gen, 0)

    def test_changed_packet_invalidates_approval_and_preserves_budget(self):
        gen = self.approved_run()
        self.state.reserve(APP, gen, 0, "open")
        self.state.stop(APP, gen, 2)
        changed = copy.deepcopy(self.packet)
        changed["answers"]["name"]["value"] = "Fictional Updated Name"
        self.state.put(APP, changed)
        status = self.state.status(APP)
        self.assertIsNone(status["approval"])
        self.assertEqual(status["operations"], 1)
        self.assertEqual(status["seconds"], 2)

    def test_document_change_blocks_fill_and_submission(self):
        gen = self.approved_run()
        Path(self.packet["document"]["path"]).write_bytes(b"changed")
        with self.assertRaisesRegex(ExecutionError, "document_changed"):
            self.state.reserve(APP, gen, 0, "set")
        with self.assertRaisesRegex(ExecutionError, "document_changed"):
            self.state.intent(APP, gen, 0)

    def test_revoked_expired_and_stale_review_do_not_submit(self):
        gen = self.approved_run()
        self.state.revoke(APP)
        with self.assertRaisesRegex(ExecutionError, "approval_required"):
            self.state.intent(APP, gen, 0)
        self.state.approve(APP, digest(self.packet), "local-user", ttl=1)
        with patch("yapply_execution.state.time.time", return_value=time.time() + 2):
            with self.assertRaisesRegex(ExecutionError, "approval_required"):
                self.state.intent(APP, gen, 0)
        self.state.approve(APP, digest(self.packet), "local-user")
        with patch("yapply_execution.state.time.time", return_value=time.time() + 20):
            with self.assertRaisesRegex(ExecutionError, "fresh_verification"):
                self.state.intent(APP, gen, 0)

    def test_one_intent_and_no_mutations_after_possible_dispatch(self):
        gen = self.approved_run()
        attempt = self.state.intent(APP, gen, 0)
        self.assertTrue(attempt)
        with self.assertRaisesRegex(ExecutionError, "never_reclick"):
            self.state.intent(APP, gen, 0)
        with self.assertRaisesRegex(ExecutionError, "observe_only"):
            self.state.reserve(APP, gen, 0, "fill")
        self.state.stop(APP, gen, 2)
        with self.assertRaisesRegex(ExecutionError, "reconciliation"):
            State(self.root).start(APP)

    def test_pause_and_revocation_after_intent_prevent_dispatch(self):
        gen = self.approved_run()
        self.state.intent(APP, gen, 0)
        self.state.revoke(APP)
        with self.assertRaisesRegex(ExecutionError, "dispatch_cancelled"):
            self.state.dispatch_allowed(APP, gen, 0)
        self.assertEqual(self.state.status(APP)["state"], "outcome_uncertain")

    def test_budget_is_durable_and_new_command_cannot_reset_it(self):
        with self.state.transaction() as db:
            db.execute("UPDATE applications SET max_operations=1 WHERE id=?", (APP,))
        gen = self.state.start(APP)
        self.state.reserve(APP, gen, 0, "open")
        with self.assertRaisesRegex(ExecutionError, "budget_exhausted"):
            self.state.reserve(APP, gen, 0, "set")
        self.state.stop(APP, gen, 0)
        self.state.put(APP, self.packet, max_operations=1000)
        with self.assertRaisesRegex(ExecutionError, "budget_exhausted"):
            State(self.root).start(APP)

    def test_elapsed_time_and_ownership_are_checked(self):
        gen = self.state.start(APP)
        with self.assertRaisesRegex(ExecutionError, "ownership_lost"):
            self.state.reserve(APP, "different", 0, "open")
        with self.assertRaisesRegex(ExecutionError, "budget_exhausted"):
            self.state.reserve(APP, gen, 1201, "open")
        with self.assertRaisesRegex(ExecutionError, "worker_already_owned"):
            self.state.start(APP)

    def test_restart_preserves_uncertainty_and_charges_elapsed_time(self):
        gen = self.approved_run()
        self.state.intent(APP, gen, 0)
        with self.state.transaction() as db:
            db.execute("UPDATE applications SET run_started=?", (time.time() - 30,))
        self.state.recover()
        status = self.state.status(APP)
        self.assertEqual(status["state"], "outcome_uncertain")
        self.assertGreaterEqual(status["seconds"], 30)
        self.assertIsNone(status["generation"])

    def test_confirmation_identity_and_tracker_projection_are_independent(self):
        gen = self.approved_run()
        self.state.intent(APP, gen, 0)
        wrong = dict(self.receipt(), identity={"employer": "Different", "requisition": "1"})
        with self.assertRaisesRegex(ExecutionError, "does_not_match"):
            self.state.confirm(APP, wrong)
        self.state.confirm(APP, self.receipt())
        with patch("yapply_execution.state.atomic_json", side_effect=OSError("fixture disk failure")):
            with self.assertRaises(OSError):
                self.state.project()
        status = self.state.status(APP)
        self.assertEqual(status["state"], "submitted")
        self.assertFalse(status["tracker_synchronized"])
        self.state.project()
        self.state.project()
        self.assertTrue(self.state.status(APP)["tracker_synchronized"])
        self.assertEqual(len(json.loads((self.root / "tracker.json").read_text())["applications"]), 1)

    def test_confirmation_evidence_tampering_blocks_projection(self):
        gen = self.approved_run()
        self.state.intent(APP, gen, 0)
        self.state.confirm(APP, self.receipt())
        evidence = json.loads(self.state.status(APP)["attempt"]["evidence"])
        Path(evidence["path"]).write_text("changed")
        with self.assertRaisesRegex(ExecutionError, "evidence_changed"):
            self.state.project()

    def test_confirmed_receipt_cannot_be_replaced(self):
        gen = self.approved_run()
        self.state.intent(APP, gen, 0)
        self.state.confirm(APP, self.receipt())
        self.state.confirm(APP, self.receipt())
        with self.assertRaisesRegex(ExecutionError, "conflicting_confirmation"):
            self.state.confirm(APP, dict(self.receipt(), confirmation_id="different-receipt"))

    def test_reconciliation_has_its_own_durable_limit(self):
        gen = self.approved_run()
        self.state.intent(APP, gen, 0)
        for _ in range(3):
            self.state.reserve_reconciliation(APP)
        with self.assertRaisesRegex(ExecutionError, "reconciliation_budget"):
            State(self.root).reserve_reconciliation(APP)

    def test_real_data_and_reinitialization_are_not_supported(self):
        with self.assertRaisesRegex(ExecutionError, "new_synthetic"):
            initialize(self.root)
        bad = copy.deepcopy(self.packet)
        bad["environment"] = "production"
        with self.assertRaisesRegex(ExecutionError, "synthetic_packet"):
            self.state.put("real", bad)
        bad = copy.deepcopy(self.packet)
        bad["answers"]["name"]["source"] = "model guess"
        with self.assertRaisesRegex(ExecutionError, "provenance"):
            self.state.put(APP, bad)


class ReviewSecurityTests(unittest.TestCase):
    def test_local_approval_requires_bearer_origin_and_current_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "fixture"
            packet = initialize(root)
            portal = Portal(root, packet)
            portal.start()
            service = Service(root, portal)
            server, url = review_server(service)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            origin, token = url.split("/?token=")
            try:
                with urlopen(url) as response:
                    self.assertIn(b"Synthetic local application", response.read())
                payload = json.dumps({"packet_hash": digest(packet)}).encode()
                for headers in ({}, {"Authorization": "Bearer " + token, "Origin": "https://evil.example"}):
                    with self.assertRaises(HTTPError) as err:
                        urlopen(Request(origin + "/api/approve", data=payload, headers=dict(headers, **{"Content-Type": "application/json"})))
                    self.assertEqual(err.exception.code, 403)
                self.assertIsNone(service.state.status(APP)["approval"])
                headers = {"Authorization": "Bearer " + token, "Origin": origin, "Content-Type": "application/json"}
                with urlopen(Request(origin + "/api/approve", data=payload, headers=headers)) as response:
                    self.assertEqual(response.status, 200)
                self.assertEqual(service.state.status(APP)["approval"]["actor"], "local-user")
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=3)
                service.close()
                portal.close()


@unittest.skipUnless(os.environ.get("YAPPLY_V2_BROWSER_TESTS") == "1", "opt-in local Chrome acceptance")
class BrowserAcceptanceTests(unittest.TestCase):
    def test_normal_lost_response_before_click_and_watchdog(self):
        with tempfile.TemporaryDirectory() as tmp:
            for scenario in ("normal", "lost-response", "before-click", "watchdog"):
                with self.subTest(scenario=scenario):
                    summary = run_demo(Path(tmp) / scenario, scenario)
                    self.assertEqual(summary["model_calls"], 0)
                    if scenario in ("normal", "lost-response"):
                        self.assertEqual(summary["state"], "submitted")
                        self.assertEqual(summary["server_submission_count"], 1)
                        self.assertTrue(summary["tracker_synchronized"])
                    else:
                        self.assertEqual(summary["server_submission_count"], 0)
                        self.assertFalse(summary["tracker_synchronized"])

    def test_session_retention_takeover_reverification_and_duplicate_submit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "fixture"
            packet = initialize(root)
            portal = Portal(root, packet)
            portal.start()
            service = Service(root, portal)
            try:
                service.prepare()
                pid = service.browser.process.pid
                service.takeover()
                with self.assertRaisesRegex(ExecutionError, "paused"):
                    service.action("inspect_review")
                # Test harness simulates a human revisiting the form while automation is paused.
                for name in ("Unexpected Person", "Jordan Lee"):
                    service.browser.call("open")
                    for key, label in (("name", "Full name"), ("email", "Email"), ("relocate", "Willing to relocate")):
                        service.browser.call("set", label=label, kind="select" if key == "relocate" else "text",
                                             value=name if key == "name" else packet["answers"][key]["value"])
                    service.browser.call("set", label="Resume", kind="file", value=packet["document"]["path"])
                    service.browser.call("advance")
                    if name == "Unexpected Person":
                        with self.assertRaisesRegex(ExecutionError, "review_does_not_match"):
                            service.resume()
                        self.assertTrue(service.state.status(APP)["paused"])
                service.resume()
                self.assertEqual(service.browser.process.pid, pid)
                service.state.approve(APP, digest(packet), "synthetic-test-user")
                service.submit()
                with self.assertRaisesRegex(ExecutionError, "never_reclick"):
                    service.submit()
                service.reconcile()
                self.assertEqual(portal.count(), 1)
            finally:
                service.close()
                portal.close()

    def test_parent_death_releases_ownership_only_after_worker_is_reaped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "fixture"
            code = '''import sys,time,json
from pathlib import Path
from execution_service import initialize
from yapply_execution.fixture import Portal
from yapply_execution.service import Service
root=Path(sys.argv[1]); packet=initialize(root); portal=Portal(root,packet); portal.start()
service=Service(root,portal); service.prepare()
print(json.dumps({'worker_pid':service.browser.process.pid}),flush=True)
time.sleep(120)
'''
            env = dict(os.environ, PYTHONPATH=str(ROOT / "scripts"))
            process = subprocess.Popen([sys.executable, "-c", code, str(root)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
            try:
                self.assertTrue(select.select([process.stdout], [], [], 40)[0], "child did not prepare")
                message = process.stdout.readline()
                self.assertTrue(message, "child exited before preparing the fixture")
                self.assertIn("worker_pid", json.loads(message))
                process.kill()
                process.wait(timeout=5)
                state = State(root)
                portal = Portal(root, state.packet(APP))
                portal.start()
                replacement = None
                try:
                    deadline = time.monotonic() + 8
                    while time.monotonic() < deadline:
                        try:
                            replacement = Service(root, portal)
                            break
                        except ExecutionError:
                            time.sleep(0.1)
                    self.assertIsNotNone(replacement, "old worker retained ownership")
                    self.assertEqual(state.status(APP)["state"], "reconciliation_required")
                finally:
                    if replacement:
                        replacement.close()
                    portal.close()
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=5)
                process.stdout.close()
                process.stderr.close()


if __name__ == "__main__":
    unittest.main()
