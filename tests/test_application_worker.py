"""Execution invariants without employer traffic; opt-in real-browser smoke test."""
import asyncio
import copy
import importlib.util
import json
import os
import subprocess
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import application_worker as w


class FakeBrowser:
    def __init__(self, fields, values=None):
        self.fields = copy.deepcopy(fields)
        self.values = values or {}
        self.applied = []
        self.opened = False
        self.fail = False

    async def open(self, url):
        self.opened = True

    async def inspect(self):
        return self.fields

    async def verify(self, field):
        return self.values.get(field["label"]) == field.get("value", field.get("path"))

    async def apply(self, field):
        if self.fail:
            raise RuntimeError("private answer and secret browser URL")
        self.applied.append(field["label"])
        self.values[field["label"]] = field.get("value", field.get("path"))


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        w.yapply.initialize(self.root)
        self.store = w.Store(self.root)
        self.plan = {"schema_version": 1, "slug": "test-job", "url": "https://example.test/jobs/1",
                     "fields": [{"label": "Name", "kind": "text", "value": "Test Person", "source": "identity.name"}]}
        self.form = [{"label": "Name", "kind": "text", "required": True}]

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def enqueue(self):
        self.plan = w.validate_plan(self.plan, self.root)
        return self.store.enqueue(self.plan)

    def run_job(self, browser):
        return asyncio.run(w.fill(self.store, "test-job", browser))

    def test_idempotent_import_requires_explicit_plan_replacement(self):
        self.enqueue()
        self.enqueue()
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM events").fetchone()[0], 1)
        self.plan["fields"][0]["value"] = "Updated Person"
        with self.assertRaises(w.WorkerError):
            self.enqueue()
        self.store.enqueue(self.plan, replace=True)
        self.assertEqual(self.store.plan("test-job")["fields"][0]["value"], "Updated Person")

    def test_resume_rechecks_actual_browser_values(self):
        self.enqueue()
        browser = FakeBrowser(self.form)
        self.assertEqual(self.run_job(browser)["state"], "ready_for_review")
        self.assertEqual(self.run_job(browser)["actions"], 0)
        # A restarted browser/form can lose its inputs; checkpoints must not skip them.
        fresh = FakeBrowser(self.form)
        result = self.run_job(fresh)
        self.assertEqual(result["actions"], 1)
        self.assertEqual(result["model_calls"], 0)
        self.assertEqual(fresh.applied, ["Name"])

    def test_missing_answer_returns_only_unresolved_question(self):
        self.enqueue()
        browser = FakeBrowser(self.form + [{"label": "Future sponsorship?", "kind": "select", "required": True}])
        result = self.run_job(browser)
        self.assertEqual(result["state"], "needs_input")
        self.assertEqual(result["verified"], 1)
        self.assertEqual(result["unresolved"][0]["label"], "Future sponsorship?")
        self.assertNotIn("Test Person", json.dumps(result))

    def test_unknown_optional_field_does_not_claim_full_application_completion(self):
        self.enqueue()
        browser = FakeBrowser(self.form + [{"label": "Optional link", "kind": "text", "required": False}])
        self.assertEqual(self.run_job(browser)["state"], "ready_for_review")
        self.assertEqual(w.yapply.read_json(self.root / '.yapply/tracker.json')["applications"], [])

    def test_ambiguous_and_changed_fields_are_never_filled(self):
        self.enqueue()
        for form in (self.form * 2, [{"label": "Name", "kind": "password", "required": True}], []):
            browser = FakeBrowser(form)
            self.assertEqual(self.run_job(browser)["state"], "needs_input")
            self.assertEqual(browser.applied, [])

    def test_select_requires_exact_available_option(self):
        self.plan["fields"][0].update(kind="select", value="Remote")
        self.enqueue()
        browser = FakeBrowser([{"label": "Name", "kind": "select", "options": ["Onsite"], "required": True}])
        self.assertEqual(self.run_job(browser)["state"], "needs_input")
        self.assertFalse(browser.applied)

    def test_dynamic_reset_is_caught_by_final_verification(self):
        self.plan["fields"].append({"label": "Email", "kind": "text", "value": "a@example.test", "source": "identity.email"})
        self.enqueue()
        class ResetBrowser(FakeBrowser):
            async def apply(self, field):
                await super().apply(field)
                if field["label"] == "Email":
                    self.values.pop("Name", None)
        browser = ResetBrowser(self.form + [{"label": "Email", "kind": "text", "required": True}])
        result = self.run_job(browser)
        self.assertEqual(result["state"], "needs_input")
        self.assertEqual(result["verified"], 1)
        self.assertEqual(result["unresolved"][0]["reason"], "changed_after_fill")

    def test_browser_validation_failure_cannot_be_ready(self):
        self.enqueue()
        form = copy.deepcopy(self.form)
        form[0]['valid'] = False
        result = self.run_job(FakeBrowser(form))
        self.assertEqual(result['state'], 'needs_input')
        self.assertEqual(result['verified'], 0)
        self.assertEqual(result['unresolved'][0]['reason'], 'browser_validation_failed')

    def test_attachment_hash_change_blocks_before_browser_opens(self):
        path = self.root / "resume.pdf"
        path.write_bytes(b"fixture")
        self.plan["fields"] = [{"label": "Resume", "kind": "file", "path": str(path), "source": "synthetic"}]
        self.enqueue()
        path.write_bytes(b"changed")
        browser = FakeBrowser([])
        result = self.run_job(browser)
        self.assertEqual(result['state'], 'blocked')
        self.assertIn('Attachment changed', result['error'])
        self.assertEqual(self.store.status('test-job')['state'], 'blocked')
        self.assertFalse(browser.opened)

    def test_failure_is_durable_and_does_not_log_private_values(self):
        self.enqueue()
        browser = FakeBrowser(self.form)
        browser.fail = True
        result = self.run_job(browser)
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["error"], "RuntimeError")
        self.assertEqual(self.store.status("test-job"), result)
        events = str(self.store.db.execute("SELECT details FROM events").fetchall())
        self.assertNotIn("Test Person", events)
        self.assertNotIn("private answer", events)
        browser.fail = False
        self.assertEqual(self.run_job(browser)["state"], "ready_for_review")

    def test_interruption_saves_checkpoint_for_resume(self):
        self.enqueue()
        class Interrupted(FakeBrowser):
            async def apply(self, field):
                raise asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            self.run_job(Interrupted(self.form))
        self.assertEqual(self.store.status("test-job")["state"], "interrupted")
        self.assertEqual(self.run_job(FakeBrowser(self.form))["state"], "ready_for_review")

    def test_only_one_active_writer(self):
        with self.store.lock():
            with self.assertRaisesRegex(w.WorkerError, "Another worker"):
                with self.store.lock():
                    pass
        with self.store.lock():
            pass

    def test_refuses_missing_sources_password_actions_and_bad_urls(self):
        for changes in ({"source": ""}, {"kind": "password"}, {"value": None}):
            bad = copy.deepcopy(self.plan)
            bad["fields"][0].update(changes)
            with self.assertRaises(w.WorkerError):
                w.validate_plan(bad, self.root)
        for url in ("http://example.test", "https://user:password@example.test", "javascript:alert(1)"):
            with self.assertRaises(w.WorkerError):
                w.check_url(url)

    def test_redirect_guard_prevents_cross_job_or_origin_fill(self):
        driver = w.PlaywrightDriver(self.store.base)
        driver.expected_url = "https://example.test/jobs/1"
        class Page:
            url = "https://different.test/login"
        driver.page = Page()
        with self.assertRaisesRegex(w.WorkerError, "Destination changed"):
            driver.check_destination()

    @unittest.skipUnless(importlib.util.find_spec('reportlab'), 'ReportLab is not installed')
    def test_demo_cli_builds_consistent_fixture_and_refuses_overwrite(self):
        demo_root = self.root / "demo"
        command = [sys.executable, str(ROOT / 'scripts/application_worker.py'), '--root', str(demo_root), 'demo']
        first = subprocess.run(command, capture_output=True, text=True)
        self.assertEqual(first.returncode, 0, first.stderr)
        data = json.loads(first.stdout)
        plan = json.loads(Path(data['plan']).read_text())
        profile = json.loads((demo_root / '.yapply/profile.json').read_text())
        self.assertEqual(plan['fields'][0]['value'], profile['identity']['name'])
        self.assertTrue(Path(plan['fields'][-1]['path']).is_file())
        second = subprocess.run(command, capture_output=True, text=True)
        self.assertNotEqual(second.returncode, 0)
        self.assertEqual(Path(data['plan']).read_text(), json.dumps(plan, indent=2, ensure_ascii=False) + '\n')

    @unittest.skipUnless(os.environ.get("YAPPLY_BROWSER_TESTS") == "1", "opt-in real Chrome smoke test")
    def test_real_chrome_fill_upload_and_resume_without_submission(self):
        demo_root = self.root / 'browser-demo'
        pdf = w.yapply.create_demo(demo_root)
        self.store.close()
        self.store = w.Store(demo_root)
        w.demo(demo_root, self.store, pdf)
        async def smoke():
            driver = w.PlaywrightDriver(self.store.base)
            try:
                first = await w.fill(self.store, "worker-demo", driver)
                self.assertEqual(first["verified"], 6)
                self.assertEqual(first["state"], "needs_input")
                self.assertEqual(await driver.page.locator('#result').inner_text(), 'Not submitted')
            finally:
                await driver.close()
            plan = self.store.plan("worker-demo")
            plan["fields"].append({"label": "Available from", "kind": "text", "value": "2027-06-01", "source": "synthetic answer"})
            self.store.enqueue(w.validate_plan(plan, self.root), replace=True)
            driver = w.PlaywrightDriver(self.store.base)
            try:
                second = await w.fill(self.store, "worker-demo", driver)
                self.assertEqual(second["verified"], 7)
                self.assertEqual(second["state"], "ready_for_review")
                self.assertEqual(await driver.page.locator('#result').inner_text(), 'Not submitted')
            finally:
                await driver.close()
        asyncio.run(smoke())


if __name__ == '__main__':
    unittest.main()
