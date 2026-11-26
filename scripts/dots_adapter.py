#!/usr/bin/env python3
"""Local skills adapter for Dots: launch a bounded worker and inspect its receipt.

This is a local command interface, not a Dots API client. It must run on the
computer connected to the user's dot, under that host's existing permissions.
"""
from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

import application_worker as worker


def alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


class DotsAdapter:
    def __init__(self, root):
        self.root = root.resolve()
        self.store = worker.Store(self.root)
        self.base = self.store.base / "dots"
        self.base.mkdir(mode=0o700, exist_ok=True)

    def close(self):
        self.store.close()

    def run_dir(self, run_id):
        try:
            if str(uuid.UUID(run_id)) != run_id:
                raise ValueError()
        except (ValueError, TypeError, AttributeError) as exc:
            raise worker.WorkerError("Invalid run ID") from exc
        return self.base / run_id

    def status(self, run_id=None):
        if run_id is None:
            active = self.base / "active.json"
            if not active.exists():
                return {"state": "idle", "dots_connection": "not_verified"}
            run_id = worker.yapply.read_json(active)["run_id"]
        directory = self.run_dir(run_id)
        request = worker.yapply.read_json(directory / "request.json")
        result = directory / "result.json"
        if result.exists():
            return worker.yapply.read_json(result)
        launch = directory / "launch.json"
        launch_data = worker.yapply.read_json(launch) if launch.exists() else {}
        heartbeat = directory / "heartbeat.json"
        beat = worker.yapply.read_json(heartbeat) if heartbeat.exists() else launch_data
        live = alive(launch_data.get("pid"))
        recent = time.time() - beat.get("at", request["created_at"]) < 15
        state = "running" if live and recent else "unknown" if live else "interrupted"
        return {"run_id": run_id, "slug": request["slug"], "state": state,
                "process_alive": live, "heartbeat_recent": recent,
                "next_action": "read_status_later" if state == "running" else "inspect_before_retry"}

    def start(self, slug, headed=False, review_seconds=0, command_id=None, worker_thread=None):
        self.store.command_id, self.store.worker_thread = command_id, worker_thread
        self.store.gate(slug)
        if not 0 <= review_seconds <= 300:
            raise worker.WorkerError("Review window must be between 0 and 300 seconds")
        current = self.status()
        if current.get("state") in ("running", "unknown"):
            if current.get("slug") != slug:
                raise worker.WorkerError("Another application is active in this workspace")
            return current
        # Serialize launches across hosts and prevent launch while a foreground worker runs.
        with self.store.lock():
            current = self.status()
            if current.get("state") in ("running", "unknown"):
                if current.get("slug") != slug:
                    raise worker.WorkerError("Another application is active in this workspace")
                return current
            worker.validate_plan(self.store.plan(slug), self.store.base)
            run_id = str(uuid.uuid4())
            directory = self.run_dir(run_id)
            directory.mkdir(mode=0o700)
            worker.yapply.write_json(directory / "request.json", {
                "run_id": run_id, "slug": slug, "created_at": time.time(),
                "headed": headed, "review_seconds": review_seconds,
                "command_id": command_id, "worker_thread": worker_thread,
            })
            # Fixed executable and argument array. No shell, model process, or permission overrides.
            command = [sys.executable, str(Path(__file__).resolve()), "--root", str(self.root), "_run", run_id]
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, start_new_session=True)
            worker.yapply.write_json(directory / "launch.json", {"pid": process.pid, "at": time.time()})
            worker.yapply.write_json(self.base / "active.json", {"run_id": run_id})
        return {"run_id": run_id, "slug": slug, "state": "launched", "pid": process.pid,
                "next_action": "read_status", "dots_connection": "not_verified"}

    def wait(self, run_id, seconds=15):
        """Brief local polling avoids an extra model/tool turn for short jobs."""
        if not 0 <= seconds <= 30:
            raise worker.WorkerError("Result wait must be between 0 and 30 seconds")
        deadline = time.monotonic() + seconds
        while True:
            result = self.status(run_id)
            if result["state"] != "running" or time.monotonic() >= deadline:
                return result
            time.sleep(min(0.2, max(0, deadline - time.monotonic())))

    async def run_child(self, run_id):
        directory = self.run_dir(run_id)
        request = worker.yapply.read_json(directory / "request.json")
        self.store.command_id = request.get('command_id')
        self.store.worker_thread = request.get('worker_thread')
        async def heartbeat():
            while True:
                worker.yapply.write_json(directory / "heartbeat.json", {"pid": os.getpid(), "at": time.time()})
                await asyncio.sleep(2)
        pulse = asyncio.create_task(heartbeat())
        try:
            # Parent holds the worker lock only while recording launch. Retry that brief race.
            deadline = time.monotonic() + 5
            while True:
                try:
                    with self.store.lock():
                        result = await worker.execute(self.store, request["slug"],
                                                      request["headed"], review_seconds=request["review_seconds"])
                    break
                except worker.WorkerError as exc:
                    if "Another worker" not in str(exc) or time.monotonic() >= deadline:
                        raise
                    await asyncio.sleep(0.05)
        except asyncio.CancelledError:
            result = {"slug": request["slug"], "state": "interrupted"}
            raise
        except Exception as exc:
            result = {"slug": request["slug"], "state": "blocked",
                      "error": str(exc) if isinstance(exc, worker.WorkerError) else type(exc).__name__}
        finally:
            pulse.cancel()
            await asyncio.gather(pulse, return_exceptions=True)
            if 'result' in locals():
                result.update(run_id=run_id, finished_at=worker.yapply.utc_now())
                worker.yapply.write_json(directory / "result.json", result)

    def handoff(self, slug):
        self.store.plan(slug)
        script = str(Path(__file__).resolve())
        return {
            "host": "dots", "transport": "connected_computer_local_skill",
            "connection_verified": False, "workspace": str(self.root), "slug": slug,
            "start_argv": [sys.executable, script, "--root", str(self.root), "start", slug],
            "status_argv": [sys.executable, script, "--root", str(self.root), "status"],
            "skill": str(Path(__file__).resolve().parents[1] / "skills/fill-application/SKILL.md"),
            "stops_at": "ready_for_review", "submits": False,
        }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument('--command-id')
    parser.add_argument('--worker-thread')
    sub = parser.add_subparsers(dest="command", required=True)
    start = sub.add_parser("start")
    start.add_argument("slug")
    start.add_argument("--headed", action="store_true")
    start.add_argument("--review-seconds", type=int, default=0)
    start.add_argument("--wait-seconds", type=int, choices=range(0, 31), default=15, metavar="0..30",
                       help="Wait locally for a quick result (default 15); 0 returns a launch receipt")
    status = sub.add_parser("status")
    status.add_argument("run_id", nargs="?")
    handoff = sub.add_parser("handoff")
    handoff.add_argument("slug")
    child = sub.add_parser("_run", help=argparse.SUPPRESS)
    child.add_argument("run_id")
    sub.add_parser("doctor")
    args = parser.parse_args(argv)
    adapter = None
    try:
        adapter = DotsAdapter(args.root)
        if args.command == "start":
            result = adapter.start(args.slug, args.headed, args.review_seconds, args.command_id, args.worker_thread)
            if args.wait_seconds and result.get("state") in ("launched", "running"):
                result = adapter.wait(result["run_id"], args.wait_seconds)
        elif args.command == "status":
            result = adapter.status(args.run_id)
        elif args.command == "handoff":
            result = adapter.handoff(args.slug)
        elif args.command == "doctor":
            result = {"adapter": "dots-local-skill", "dots_connection": "not_verified",
                      "playwright_installed": bool(importlib.util.find_spec("playwright")),
                      "browser_launch_verified": False, "workspace_exists": True}
        else:
            asyncio.run(adapter.run_child(args.run_id))
            return 0
        print(json.dumps(result))
        return 2 if result.get("state") in ("blocked", "interrupted", "unknown") else 0
    except (worker.WorkerError, worker.yapply.YapplyError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2
    except Exception as exc:
        print(json.dumps({"error": type(exc).__name__}), file=sys.stderr)
        return 2
    finally:
        if adapter:
            adapter.close()


if __name__ == '__main__':
    sys.exit(main())
