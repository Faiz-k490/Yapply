#!/usr/bin/env python3
"""Resumable, model-free form filling. Experimental; never clicks submit."""
from __future__ import annotations

import argparse
import asyncio
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import time
from urllib.parse import urlparse, unquote

import yapply

# Keep one exception identity when this CLI imports the shared control module.
if __name__ == '__main__':
    sys.modules.setdefault('application_worker', sys.modules[__name__])


class WorkerError(ValueError):
    pass


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def check_url(url):
    parsed = urlparse(url)
    if parsed.username or parsed.password:
        raise WorkerError("URLs must not contain credentials")
    if parsed.scheme == "https" and parsed.hostname:
        return
    if parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1", "::1"):
        return
    if parsed.scheme == "file" and parsed.netloc in ("", "localhost"):
        if Path(unquote(parsed.path)).is_file():
            return
    raise WorkerError("Use HTTPS, loopback HTTP, or an existing local test file")


def destination(url):
    """Pin the form destination, including requisition path and query."""
    p = urlparse(url)
    return p._replace(fragment="").geturl()


def validate_plan(plan, base):
    if not isinstance(plan, dict) or plan.get("schema_version") != 1:
        raise WorkerError("Plan requires schema_version: 1")
    if not isinstance(plan.get("slug"), str) or not yapply.SLUG_PATTERN.fullmatch(plan["slug"]):
        raise WorkerError("Invalid application slug")
    if not isinstance(plan.get("url"), str):
        raise WorkerError("Plan requires a URL")
    check_url(plan["url"])
    if not isinstance(plan.get("fields"), list) or not 1 <= len(plan["fields"]) <= 100:
        raise WorkerError("Plan requires 1 to 100 explicit field mappings")
    fields, labels = [], set()
    for raw in plan["fields"]:
        if not isinstance(raw, dict):
            raise WorkerError("Each field must be an object")
        f = dict(raw)
        label, kind = f.get("label"), f.get("kind")
        if not isinstance(label, str) or not label.strip() or label in labels:
            raise WorkerError("Field labels must be nonempty and unique")
        labels.add(label)
        if kind not in ("text", "select", "checkbox", "file"):
            raise WorkerError("Supported kinds: text, select, checkbox, file")
        if not isinstance(f.get("source"), str) or not f["source"].strip():
            raise WorkerError("Every field requires a verified source reference")
        if kind == "checkbox":
            if not isinstance(f.get("value"), bool):
                raise WorkerError("Checkbox value must be a boolean")
        elif kind == "file":
            if not isinstance(f.get("path"), str):
                raise WorkerError("File field requires path")
            path = (base / f["path"]).resolve()
            if not path.is_file():
                raise WorkerError("Attachment does not exist")
            f["path"] = str(path)
            actual = hashlib.sha256(path.read_bytes()).hexdigest()
            if f.get("sha256") and f["sha256"] != actual:
                raise WorkerError("Attachment changed since the plan was saved")
            f["sha256"] = actual
        elif not isinstance(f.get("value"), str) or not f["value"].strip():
            raise WorkerError("Text and select values must be nonempty strings")
        fields.append(f)
    return {"schema_version": 1, "slug": plan["slug"], "url": plan["url"], "fields": fields}


class Store:
    def __init__(self, root):
        self.root = root.resolve()
        self.command_id = self.worker_thread = None
        self.base = yapply.require_workspace(root) / "execution"
        self.base.mkdir(mode=0o700, exist_ok=True)
        self.db = sqlite3.connect(self.base / "worker.sqlite3")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS jobs (
                slug TEXT PRIMARY KEY, plan TEXT NOT NULL, fingerprint TEXT NOT NULL,
                state TEXT NOT NULL, report TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY, slug TEXT NOT NULL, at TEXT NOT NULL,
                state TEXT NOT NULL, details TEXT NOT NULL);
        """)

    def close(self):
        self.db.close()

    def gate(self, slug=None, record_only=False):
        import execution_control
        return execution_control.enforce(self.root, self.command_id, self.worker_thread, slug, record_only=record_only)

    @contextmanager
    def lock(self):
        # One browser profile and writer per workspace. Kernel releases on crash.
        try:
            import fcntl
        except ImportError as exc:
            raise WorkerError("Experimental worker currently supports macOS/Linux") from exc
        with (self.base / "worker.lock").open("a") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise WorkerError("Another worker is using this workspace") from exc
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    def enqueue(self, plan, replace=False):
        fingerprint = digest(plan)
        row = self.db.execute("SELECT fingerprint FROM jobs WHERE slug=?", (plan["slug"],)).fetchone()
        if row and row[0] == fingerprint:
            return self.status(plan["slug"])
        if row and not replace:
            raise WorkerError("Plan changed; inspect it and use enqueue --replace to revise")
        report = {"slug": plan["slug"], "state": "queued", "verified": 0, "unresolved": []}
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO jobs VALUES (?,?,?,?,?)",
                            (plan["slug"], json.dumps(plan), fingerprint, "queued", json.dumps(report)))
            self.db.execute("INSERT INTO events(slug,at,state,details) VALUES (?,?,?,?)",
                            (plan["slug"], yapply.utc_now(), "queued", json.dumps({"plan_hash": fingerprint})))
        return report

    def plan(self, slug):
        row = self.db.execute("SELECT plan FROM jobs WHERE slug=?", (slug,)).fetchone()
        if not row:
            raise WorkerError("Unknown queued application")
        return json.loads(row[0])

    def save(self, slug, report):
        # Snapshot and history commit together; never write field values to events.
        with self.db:
            self.db.execute("UPDATE jobs SET state=?, report=? WHERE slug=?",
                            (report["state"], json.dumps(report), slug))
            self.db.execute("INSERT INTO events(slug,at,state,details) VALUES (?,?,?,?)",
                            (slug, yapply.utc_now(), report["state"], json.dumps(report)))

    def status(self, slug=None):
        if slug:
            row = self.db.execute("SELECT report FROM jobs WHERE slug=?", (slug,)).fetchone()
            if not row:
                raise WorkerError("Unknown queued application")
            return json.loads(row[0])
        return [json.loads(row[0]) for row in self.db.execute("SELECT report FROM jobs ORDER BY slug")]


SCAN = """els => els.filter(e => !e.disabled && e.type !== 'hidden' &&
  (e.type === 'file' || e.getClientRects().length)).map(e => ({
    label: ((e.labels && [...e.labels].map(l => l.textContent).join(' ')) ||
      e.getAttribute('aria-label') || (e.getAttribute('aria-labelledby') || '').split(/\\s+/)
      .map(id => document.getElementById(id)?.textContent || '').join(' ')).replace(/\\s+/g,' ').trim(),
    kind: e.tagName === 'SELECT' ? 'select' : e.type === 'file' ? 'file' :
      e.type === 'checkbox' ? 'checkbox' : ['password','radio','submit','button','reset'].includes(e.type) ? e.type :
      e.getAttribute('role') || 'text',
    required: e.required || e.getAttribute('aria-required') === 'true',
    valid: !e.validity || e.validity.valid,
    options: e.tagName === 'SELECT' ? [...e.options].filter(o => !o.disabled).map(o => o.label) : [],
    multiple: !!e.multiple
  })).filter(e => !['submit','button','reset'].includes(e.kind))"""


class PlaywrightDriver:
    """Optional browser backend. No hosted-agent API or in-chat tools assumed."""
    def __init__(self, base, headed=False, channel="chrome"):
        self.base, self.headed, self.channel = base, headed, channel
        self.manager = self.context = self.page = None

    async def open(self, url):
        self.expected_url = destination(url)
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise WorkerError("Optional worker needs Playwright; see docs/automation-worker.md") from exc
        self.manager = await async_playwright().start()
        self.context = await self.manager.chromium.launch_persistent_context(
            str(self.base / "browser-profile"), channel=self.channel, headless=not self.headed,
            accept_downloads=False)
        self.context.set_default_timeout(5000)
        self.page = self.context.pages[0] if self.context.pages else await self.context.new_page()
        await self.page.goto(url, wait_until="domcontentloaded", timeout=30000)
        if destination(self.page.url) != destination(url):
            raise WorkerError("Destination changed; inspect the final URL before filling")

    async def inspect(self):
        self.check_destination()
        fields = await self.page.locator("input,select,textarea,[role=combobox],[role=checkbox],[role=radio]").evaluate_all(SCAN)
        if len(self.page.frames) > 1:
            fields.append({"label": "Embedded frame", "kind": "unsupported", "required": True})
        return fields

    def check_destination(self):
        if destination(self.page.url) != self.expected_url:
            raise WorkerError("Destination changed; inspect the final URL before filling")

    def locator(self, field):
        return self.page.get_by_label(field["label"], exact=True)

    async def apply(self, field):
        self.check_destination()
        locator = self.locator(field)
        if await locator.count() != 1:
            raise WorkerError("Field is missing or ambiguous")
        kind = field["kind"]
        if kind == "text":
            await locator.fill(field["value"])
        elif kind == "select":
            await locator.select_option(label=field["value"])
        elif kind == "checkbox":
            await locator.set_checked(field["value"])
        else:
            if hashlib.sha256(Path(field["path"]).read_bytes()).hexdigest() != field["sha256"]:
                raise WorkerError("Attachment changed since the plan was saved")
            await locator.set_input_files(field["path"])

    async def verify(self, field):
        self.check_destination()
        locator = self.locator(field)
        if await locator.count() != 1:
            return False
        if field["kind"] == "checkbox":
            return await locator.is_checked() == field["value"]
        if field["kind"] == "file":
            actual = await locator.evaluate("e => [...e.files].map(f => ({name:f.name,size:f.size}))")
            p = Path(field["path"])
            return actual == [{"name": p.name, "size": p.stat().st_size}]
        if field["kind"] == "select":
            return await locator.evaluate("e => [...e.selectedOptions].map(o => o.label)") == [field["value"]]
        return await locator.input_value() == field["value"]

    async def snapshot(self, path):
        await self.page.screenshot(path=str(path), full_page=True, timeout=10000)

    async def close(self):
        try:
            if self.context:
                await self.context.close()
        finally:
            if self.manager:
                await self.manager.stop()


async def fill(store, slug, driver):
    start = time.monotonic()
    report = {"slug": slug, "state": "filling", "verified": 0, "actions": 0,
              "model_calls": 0, "unresolved": []}
    store.save(slug, report)
    try:
        scope = store.gate(slug)
        plan = validate_plan(store.plan(slug), store.base)
        if scope:
            # Bound jobs must pass through the batch's pinned document/answer checks.
            row = store.db.execute('SELECT plan_hash,state FROM batch_items WHERE slug=? AND batch=(SELECT batch FROM workflow_focus WHERE singleton=1)', (slug,)).fetchone()
            if not row or row[0] != digest(plan) or row[1] != 'running':
                raise WorkerError('Run bound page plans through the selected batch; direct enqueue/run is unavailable')
        await driver.open(plan["url"])
        for field in plan["fields"]:
            store.gate(slug)
            # Reinspect between actions: dynamic form changes invalidate old assumptions.
            form = await driver.inspect()
            matches = [f for f in form if f["label"] == field["label"]]
            problem = None
            if len(matches) != 1:
                problem = "missing_or_ambiguous"
            elif matches[0]["kind"] != field["kind"] or matches[0].get("multiple"):
                problem = "unsupported_or_changed_control"
            elif field["kind"] == "select" and field["value"] not in matches[0]["options"]:
                problem = "option_not_available"
            if problem:
                report["unresolved"].append({"label": field["label"], "reason": problem})
                continue
            if not await driver.verify(field):
                store.gate(slug)
                await driver.apply(field)
                report["actions"] += 1
            if not await driver.verify(field):
                report["unresolved"].append({"label": field["label"], "reason": "verification_failed"})
            else:
                report["verified"] += 1
            store.save(slug, report)
        # Reverify the whole form: later controls may reset earlier fields.
        for field in plan["fields"]:
            if not any(x["label"] == field["label"] for x in report["unresolved"]):
                if not await driver.verify(field):
                    report["verified"] -= 1
                    report["unresolved"].append({"label": field["label"], "reason": "changed_after_fill"})
        labels = {f["label"] for f in plan["fields"]}
        for f in await driver.inspect():
            if f["label"] in labels and f.get("valid") is False:
                if not any(x["label"] == f["label"] for x in report["unresolved"]):
                    report["verified"] -= 1
                    report["unresolved"].append({"label": f["label"], "reason": "browser_validation_failed"})
            if f["label"] not in labels and (f.get("required") or f["kind"] in ("password", "unsupported")):
                report["unresolved"].append({"label": f["label"] or "Unlabelled control", "reason": "needs_verified_answer_or_adapter"})
        report["state"] = "needs_input" if report["unresolved"] else "ready_for_review"
    except asyncio.CancelledError:
        report["state"] = "interrupted"
        raise
    except Exception as exc:
        report["state"] = "blocked"
        # Browser exceptions may contain field values, credentials, and full URLs.
        report["error"] = str(exc) if isinstance(exc, WorkerError) else type(exc).__name__
    finally:
        report["elapsed_seconds"] = round(time.monotonic() - start, 3)
        store.save(slug, report)
    return report


async def execute(store, slug, headed=False, channel="chrome", review_seconds=0):
    driver = PlaywrightDriver(store.base, headed, channel)
    try:
        report = await asyncio.wait_for(fill(store, slug, driver), timeout=180)
        if report["state"] in ("ready_for_review", "needs_input"):
            screenshot = store.base / (slug + "-review.png")
            try:
                await driver.snapshot(screenshot)
                report["review_image"] = str(screenshot)
                store.save(slug, report)
            except Exception:
                report["review_image_error"] = "screenshot_unavailable"
            if headed and review_seconds:
                await asyncio.sleep(review_seconds)
        return report
    except asyncio.TimeoutError:
        report = store.status(slug)
        report.update(state="blocked", error="worker_timeout")
        store.save(slug, report)
        return report
    finally:
        await driver.close()


def demo(root, store, pdf):
    fixture = store.base / "synthetic-form.html"
    fixture.write_text('''<!doctype html><meta charset="utf-8"><title>Yapply worker test</title>
<style>body{font:18px system-ui;max-width:620px;margin:50px auto}label{display:block;margin:18px 0}input,select{display:block;padding:8px;width:90%}</style>
<h1>Fictional application</h1><p>Local test only. No data leaves this page.</p>
<form onsubmit="event.preventDefault();document.querySelector('#result').textContent='Submitted locally';">
<label>Full name<input required></label><label>Email<input type="email" required></label>
<label>Phone<input type="tel" required></label><label>Location<input required></label>
<label for="work">Work preference</label><select id="work" required><option value="">Choose</option><option>Remote</option><option>Onsite</option></select>
<label>Resume<input type="file" required accept=".pdf"></label>
<label>Available from<input type="date" required></label>
<button type="submit">Submit test application</button></form><p id="result">Not submitted</p>''', encoding="utf-8")
    identity = yapply.read_json(yapply.workspace(root) / "profile.json")["identity"]
    fields = [{"label": label, "kind": "text", "value": identity[key], "source": "profile.identity." + key}
              for label, key in (("Full name", "name"), ("Email", "email"),
                                ("Phone", "phone"), ("Location", "location"))]
    fields += [{"label": "Work preference", "kind": "select", "value": "Remote", "source": "synthetic fixture"},
               {"label": "Resume", "kind": "file", "path": str(pdf), "source": "validated synthetic demo"}]
    plan = validate_plan({"schema_version": 1, "slug": "worker-demo", "url": fixture.as_uri(), "fields": fields}, root)
    path = store.base / "demo-plan.json"
    yapply.write_json(path, plan)
    store.enqueue(plan)
    return {"plan": str(path), "url": fixture.as_uri(), "expected": "6 verified fields; Available from needs input; no submission"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument('--command-id')
    parser.add_argument('--worker-thread')
    sub = parser.add_subparsers(dest="command", required=True)
    enqueue = sub.add_parser("enqueue")
    enqueue.add_argument("plan", type=Path)
    enqueue.add_argument("--replace", action="store_true")
    run = sub.add_parser("run")
    run.add_argument("slug")
    run.add_argument("--headed", action="store_true")
    run.add_argument("--channel", choices=("chrome", "chromium"), default="chrome")
    run.add_argument("--review-seconds", type=int, choices=range(0, 301), default=0, metavar="0..300")
    status = sub.add_parser("status")
    status.add_argument("slug", nargs="?")
    inspect = sub.add_parser("inspect")
    inspect.add_argument("url")
    inspect.add_argument("--headed", action="store_true")
    sub.add_parser("demo")
    args = parser.parse_args(argv)
    store = None
    try:
        if args.command == "demo":
            # Reject existing workspaces before creating anything.
            pdf = yapply.create_demo(args.root)
        store = Store(args.root)
        store.command_id, store.worker_thread = args.command_id, args.worker_thread
        if args.command == "status":
            result = store.status(args.slug)
        else:
            store.gate(getattr(args, 'slug', None))
            with store.lock():
                if args.command == "enqueue":
                    plan = validate_plan(yapply.read_json(args.plan), args.plan.resolve().parent)
                    store.gate(plan['slug'])
                    result = store.enqueue(plan, args.replace)
                elif args.command == "demo":
                    result = demo(args.root, store, pdf)
                elif args.command == "inspect":
                    check_url(args.url)
                    async def inspect_form():
                        driver = PlaywrightDriver(store.base, args.headed)
                        try:
                            await driver.open(args.url)
                            return {"url": args.url, "fields": await driver.inspect()}
                        finally:
                            await driver.close()
                    result = asyncio.run(asyncio.wait_for(inspect_form(), 60))
                else:
                    result = asyncio.run(execute(store, args.slug, args.headed, args.channel, args.review_seconds))
        print(json.dumps(result, ensure_ascii=False))
        return 2 if isinstance(result, dict) and result.get("state") in ("blocked", "interrupted") else 0
    except (WorkerError, yapply.YapplyError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print('{"error":"interrupted; rerun the same job to recheck and resume"}', file=sys.stderr)
        return 130
    except Exception as exc:
        print(json.dumps({"error": type(exc).__name__, "hint": "Check browser availability; run from a terminal that can launch Chrome"}), file=sys.stderr)
        return 2
    finally:
        if store:
            store.close()


if __name__ == "__main__":
    sys.exit(main())
