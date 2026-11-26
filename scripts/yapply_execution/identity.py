"""Conservative application identities shared by manifests and the run ledger."""
import json
from pathlib import Path
import re
import sqlite3
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode


def canonical_url(url):
    u = urlsplit(url or '')
    if u.scheme not in ('https', 'http') or not u.hostname:
        return ''
    query = [(k, v) for k, v in parse_qsl(u.query) if not k.lower().startswith('utm_')
             and k.lower() not in ('source', 'src', 'ref', 'referral', 'lever-source', 'gh_src')]
    path = re.sub(r'/(apply|application)/?$', '', u.path.rstrip('/'))
    return urlunsplit((u.scheme.lower(), u.netloc.lower(), path, urlencode(sorted(query)), ''))


def ats_family(url):
    host = (urlsplit(url).hostname or '').lower()
    for family, domain in [('greenhouse', 'greenhouse.io'), ('ashby', 'ashbyhq.com'),
                           ('lever', 'lever.co'), ('workday', 'myworkdayjobs.com')]:
        if host == domain or host.endswith('.' + domain):
            return family
    return 'other'


def requisition(url):
    u = urlsplit(url or '')
    query = dict(parse_qsl(u.query))
    for key in ('gh_jid', 'jobId', 'jobid', 'pid', 'requisitionId'):
        if query.get(key):
            return query[key]
    path = re.sub(r'/(apply|application)/?$', '', u.path.rstrip('/'))
    family = ats_family(url)
    if family in ('greenhouse', 'ashby', 'lever'):
        last = path.rsplit('/', 1)[-1]
        if re.fullmatch(r'\d+|[a-fA-F0-9-]{20,}', last):
            return last
    if family == 'workday':
        match = re.search(r'_(R(?:eq|EQ)?[-_]?\d[\w-]*?|JR[-_]?\d[\w-]*?|\d{5,})(?:-\d+)?$', path)
        return match[1] if match else ''
    return ''


def identities(item):
    keys = set()
    if item.get('slug'):
        keys.add('slug:' + item['slug'])
    url = canonical_url(item.get('url', ''))
    if url:
        keys.add('url:' + url)
    company = ' '.join(re.findall(r'[a-z0-9]+', item.get('company', '').lower()))
    req = item.get('requisition') or requisition(item.get('url', ''))
    if company and req:
        keys.add('req:' + company + ':' + str(req).casefold())
    return keys


def tracker_rows(root):
    root = Path(root)
    for rel in ('.yapply/tracker.json', 'applications/tracker.json'):
        path = root / rel
        if not path.exists():
            continue
        raw = json.loads(path.read_text()).get('applications', [])
        rows = [dict(v, slug=k) for k, v in raw.items()] if isinstance(raw, dict) else raw
        for original in rows:
            row = dict(original)
            job = root / '.yapply/applications' / row['slug'] / 'job.json'
            if job.is_file():
                for key, value in json.loads(job.read_text()).items():
                    row.setdefault(key, value)
            if not row.get('url'):
                jobs = list(root.glob('applications/*/' + row['slug'] + '/job.md'))
                if len(jobs) == 1:
                    match = re.search(r'\*\*Apply:\*\*\s+(\S+)', jobs[0].read_text())
                    if match:
                        row['url'] = match[1]
            yield row, path


def prior_queue_rows(root):
    """Preserve attempts made before the single ledger existed, including uncertainty."""
    for path in sorted((Path(root) / '.yapply/execution/batches').glob('*/queue.json')):
        data = json.loads(path.read_text())
        for item in data.get('items', []):
            if item.get('status') not in ('submission_confirmed', 'submission_attempted', 'submission_outcome_uncertain'):
                continue
            row = dict(item, slug=item.get('slug') or item.get('application_slug', ''))
            yield row, path
            for key in ('employer_url', 'application_url', 'apply_url', 'ats_url'):
                if item.get(key):
                    yield dict(row, url=item[key]), path


def protected_identities(root):
    protected = set()
    for row, _ in tracker_rows(root):
        if row.get('status') in ('applied', 'interviewing', 'interview', 'offer', 'rejected', 'withdrawn'):
            protected |= identities(row)
    for row, _ in prior_queue_rows(root):
        protected |= identities(row)
    dbpath = Path(root) / '.yapply/execution/runs.sqlite3'
    if dbpath.is_file():
        db = sqlite3.connect('file:' + str(dbpath) + '?mode=ro', uri=True)
        try:
            protected.update(x[0] for x in db.execute('SELECT identity FROM attempts'))
        finally:
            db.close()
    return protected
