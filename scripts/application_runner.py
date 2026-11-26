#!/usr/bin/env python3
"""Yapply's local runner experiment. Only fictional capability tests are enabled."""
import argparse
import json
from pathlib import Path

from yapply_execution.harness_driver import local_endpoint
from yapply_execution.runner_probe import doctor, probe


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('doctor', 'probe'))
    parser.add_argument('--cdp-url', help='Optional existing local Chrome CDP endpoint; otherwise use supported local discovery.')
    parser.add_argument('--report', type=Path, help='Write a new capability JSON report (never overwrite).')
    args = parser.parse_args()
    if args.report and args.report.exists():
        parser.error('report already exists; choose a new path')
    endpoint = local_endpoint(args.cdp_url)
    result = doctor() if args.command == 'doctor' else probe(endpoint)
    rendered = json.dumps(result, indent=2) + '\n'
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        with args.report.open('x') as stream:
            stream.write(rendered)
    print(rendered, end='')
    return 0 if result.get('status') == 'ready_for_probe' or result.get('acceptance') == 'passed' else 2


if __name__ == '__main__':
    raise SystemExit(main())
