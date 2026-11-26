"""Private browser process. Trusted adapters own portal-specific operations."""
from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import select
import signal
import sys
import threading
import time
from .state import ExecutionError, canonical, atomic_json
from .adapters import select_adapter


def main():
    from playwright.sync_api import sync_playwright
    options=json.loads(sys.stdin.readline())
    fcntl.flock(options['lock_fd'],fcntl.LOCK_EX|fcntl.LOCK_NB)
    parent_pid=os.getppid()
    def reap_orphan():
        while True:
            time.sleep(.25)
            if os.getppid()!=parent_pid:os.killpg(os.getpgrp(),signal.SIGKILL)
    threading.Thread(target=reap_orphan,daemon=True).start()
    live=(options.get('packet') or {}).get('environment')=='live'
    with sync_playwright() as p:
        launch=dict(channel='chrome',headless=options['headless'],service_workers='allow' if live else 'block')
        if live:launch['ignore_default_args']=['--disable-extensions']
        context=p.chromium.launch_persistent_context(options['profile'],**launch)
        context.set_default_timeout(4000)
        page=context.pages[0] if context.pages else context.new_page()
        adapter=select_adapter(page,options)
        context.route('**/*',adapter.route_request)
        adapter.startup()
        print(canonical({'ready':True}),flush=True)
        while True:
            if not select.select([sys.stdin],[],[],0)[0]:
                try:page.wait_for_timeout(50)
                except Exception:break
                continue
            line=sys.stdin.readline()
            if not line:break
            try:
                req=json.loads(line);op=req['operation']
                if op=='snapshot':
                    path=Path(req['path']).resolve()
                    if Path(options['root']) not in path.parents:raise ExecutionError('evidence_outside_workspace')
                    page.screenshot(path=str(path),full_page=True);path.chmod(0o600);result={'saved':True}
                elif op=='hang' and not live:time.sleep(3600)
                elif op=='close':
                    print(canonical({'ok':True}),flush=True);break
                else:result=adapter.execute(req)
                print(canonical({'ok':True,'result':result}),flush=True)
            except Exception as exc:
                if live:
                    diagnostic={'operation':req.get('operation'),'key':req.get('key'),'error':type(exc).__name__,'summary':str(exc).split('Call log:')[0]}
                    diagnostic['visible_options']=page.get_by_role('option').all_text_contents()
                    if req.get('key')=='country':
                        diagnostic['page_controls']=page.locator('body').aria_snapshot()
                        diagnostic['country_html']=page.locator('input[id="country"]').evaluate('e=>e.parentElement.parentElement.parentElement.outerHTML')
                    atomic_json(Path(options['root'])/'last-browser-error.json',diagnostic)
                print(canonical({'ok':False,'error':str(exc) if isinstance(exc,ExecutionError) else type(exc).__name__}),flush=True)
        context.close()


if __name__=='__main__':main()
