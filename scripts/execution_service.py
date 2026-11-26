#!/usr/bin/env python3
"""Run synthetic demos or one locally reviewed live Greenhouse application."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from yapply_execution.fixture import APP, Portal, make_packet
from yapply_execution.review import review_server
from yapply_execution.service import Service
from yapply_execution.state import ExecutionError, State, canonical


def initialize(root):
    root = root.resolve()
    # Never initialize inside the real career workspace or overwrite an existing directory.
    if root.exists():
        raise ExecutionError("choose_a_new_synthetic_directory")
    root.mkdir(parents=True, mode=0o700)
    (root / ".synthetic-yapply-v2").write_text("Synthetic local fixture only\n")
    packet = make_packet(root)
    State(root).put(APP, packet)
    return packet


def run_demo(root, scenario, headless=True):
    packet = initialize(root)
    portal = Portal(root, packet, mode="drop_response" if scenario == "lost-response" else "normal")
    portal.start()
    service = None
    try:
        service = Service(root, portal, headless=headless)
        service.prepare()
        # This simulated approval is possible only in a fresh fictional environment.
        fingerprint = service.state.status(APP)["hash"]
        service.state.approve(APP, fingerprint, "synthetic-test-user")
        if scenario == "watchdog":
            try:
                service.action("hang", timeout=0.5)
            except ExecutionError:
                pass
            if service.browser.process.poll() is None:
                raise ExecutionError("watchdog_did_not_stop_worker")
            service.stop()
        else:
            service.submit(fault="before_click" if scenario == "before-click" else None)
            if scenario == "lost-response":
                # Recreate service/browser to prove durable reconciliation, not just in-memory recovery.
                service.close()
                service = Service(root, portal, headless=headless)
                service.reconcile()
            if scenario == "before-click":
                service.reconcile()
            summary = service.receipt_summary()
            expected = 0 if scenario == "before-click" else 1
            if summary["server_submission_count"] != expected:
                raise ExecutionError("unexpected_submission_count")
            if expected and (summary["state"] != "submitted" or not summary["tracker_synchronized"]):
                raise ExecutionError("submission_not_verified")
            if not expected and summary["state"] != "outcome_uncertain":
                raise ExecutionError("intent_lost")
        service.stop()
        return service.receipt_summary()
    finally:
        if service:
            service.close()
        portal.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True, help="Synthetic output directory, or career workspace for live commands")
    sub = parser.add_subparsers(dest="command", required=True)
    demo = sub.add_parser("demo")
    demo.add_argument("--scenario", choices=("normal", "lost-response", "before-click", "watchdog"), default="normal")
    demo.add_argument("--headed", action="store_true")
    sub.add_parser("init")
    serve = sub.add_parser("serve")
    serve.add_argument("--headless", action="store_true")
    sub.add_parser("status")
    live = sub.add_parser('live')
    live.add_argument('action',choices=('inspect','serve'))
    live.add_argument('slug')
    args = parser.parse_args(argv)
    try:
        if args.command == 'live':
            from yapply_execution.live import initialize_live, LivePortal
            root, packet = initialize_live(args.root,args.slug)
            if packet['missing']:
                print(canonical({'state':'needs_input','missing':packet['missing'],'intake':str(root/(args.slug+'-intake.json'))}))
                return 2
            service = Service(root,LivePortal(packet),headless=False,app=args.slug)
            server = None
            try:
                if args.action == 'inspect':
                    service.prepare()
                    print(canonical({'state':'ready_for_review','snapshot':str(root/'review.png'),'submitted':False}))
                else:
                    server,url=review_server(service)
                    print(canonical({'review_url':url,'environment':'live','application':args.slug}),flush=True)
                    server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                if server:server.server_close()
                service.stop()
                service.receipt_summary()
                service.close()
            return 0
        elif args.command == "init":
            initialize(args.root)
            result = {"state": "initialized", "root": str(args.root.resolve())}
        elif args.command == "demo":
            result = run_demo(args.root.resolve(), args.scenario, headless=not args.headed)
        else:
            if not (args.root / ".synthetic-yapply-v2").is_file():
                raise ExecutionError("synthetic_environment_required")
            state = State(args.root)
            if args.command == "status":
                result = state.status(APP)
            else:
                portal = Portal(args.root, state.packet(APP))
                portal.start()
                service = None
                server = None
                try:
                    service = Service(args.root, portal, headless=args.headless)
                    server, url = review_server(service)
                    print(canonical({"review_url": url, "environment": "synthetic"}), flush=True)
                    server.serve_forever()
                except KeyboardInterrupt:
                    pass
                finally:
                    if server:
                        server.server_close()
                    if service:
                        service.close()
                    portal.close()
                return 0
        print(json.dumps(result, indent=2))
        return 0
    except (ExecutionError, OSError) as exc:
        print(canonical({"error": str(exc) if isinstance(exc, ExecutionError) else type(exc).__name__}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
