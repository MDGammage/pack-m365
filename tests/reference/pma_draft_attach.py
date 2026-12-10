"""Code of PMA's scripts/draft_attach.py, with its comments and docstrings left out (see SOURCE_COMMIT)."""
from __future__ import annotations
import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))
from config import settings
from utils.dates import utcnow_iso
SEPARATOR = '~~'
_ADDRESS = re.compile('^[^\\s@~\\"]+@[^\\s@~\\"]+$')

def _rclone(*args: str, timeout: int=180) -> subprocess.CompletedProcess:
    return subprocess.run(['rclone', *args], capture_output=True, text=True, timeout=timeout)

def op_name(to: str, filename: str) -> str:
    if not _ADDRESS.match(to):
        raise ValueError(f'not a single plain address: {to!r}')
    base = os.path.basename(filename)
    if not base.lower().endswith('.pdf'):
        raise ValueError(f'only PDFs: {base!r}')
    if SEPARATOR in base or '"' in base:
        raise ValueError(f'a name with {SEPARATOR!r} or a quote cannot be an op name: {base!r}')
    return f'{to}{SEPARATOR}{base}'

def load_map(path: Path) -> dict[str, list[str]]:
    mapping = json.loads(Path(path).read_text(encoding='utf-8'))
    if not isinstance(mapping, dict):
        raise ValueError('the map must be an object of address -> list of files')
    for to, files in mapping.items():
        if not isinstance(files, list) or not all((isinstance(f, str) for f in files)):
            raise ValueError(f'{to}: the files must be a list of paths')
        for f in files:
            op_name(to, f)
    return mapping

def _ledger_file() -> Path:
    return Path(settings.DRAFT_ATTACH_LOCAL_ROOT) / 'ledger.json'

def _load_ledger() -> dict:
    try:
        return json.loads(_ledger_file().read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}

def _save_ledger(ledger: dict) -> None:
    target = _ledger_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix('.tmp')
    tmp.write_text(json.dumps(ledger, indent=1, sort_keys=True) + '\n', encoding='utf-8')
    tmp.replace(target)

def push(mapping: dict[str, list[str]], source: str, *, to: str | None=None, limit: int | None=None, dry_run: bool=False, force: bool=False) -> dict:
    limit = settings.DRAFT_ATTACH_PUSH_LIMIT if limit is None else limit
    remote = settings.DRAFT_ATTACH_REMOTE_ROOT
    ledger = _load_ledger()
    stats = {'pushed': [], 'skipped': [], 'remaining': 0, 'failed': None}
    for address, files in mapping.items():
        if to and address.lower() != to.lower():
            continue
        for rel in files:
            name = op_name(address, rel)
            if name in ledger and (not force):
                stats['skipped'].append(name)
                continue
            if len(stats['pushed']) >= limit or stats['failed']:
                stats['remaining'] += 1
                continue
            if dry_run:
                stats['pushed'].append(name)
                continue
            done = _rclone('copyto', f"{source.rstrip('/')}/{rel}", f'{remote}/outbox/{name}')
            if done.returncode != 0:
                stats['failed'] = {'name': name, 'error': (done.stderr or '').strip()[-300:]}
                stats['remaining'] += 1
                continue
            ledger[name] = {'pushed_at': utcnow_iso(), 'source': rel}
            _save_ledger(ledger)
            stats['pushed'].append(name)
    return stats

def status(*, clear: bool=False) -> dict:
    remote = settings.DRAFT_ATTACH_REMOTE_ROOT
    waiting = _lsf(f'{remote}/outbox')
    results = []
    for name in _lsf(f'{remote}/inbox'):
        got = _rclone('cat', f'{remote}/inbox/{name}')
        try:
            body = json.loads(got.stdout) if got.returncode == 0 else {}
        except ValueError:
            body = {}
        entry = body.get('error') or body
        results.append({'file': name, 'outcome': body.get('outcome') or ('flow_error' if 'error' in body else 'unreadable'), 'to': entry.get('to'), 'attachment': entry.get('attachment')})
        if clear and got.returncode == 0:
            _rclone('deletefile', f'{remote}/inbox/{name}')
    return {'waiting': waiting, 'results': results}

def _lsf(remote_dir: str) -> list[str]:
    done = _rclone('lsf', remote_dir)
    return [line for line in done.stdout.splitlines() if line] if done.returncode == 0 else []

def main(argv: list[str] | None=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest='verb', required=True)
    pu = sub.add_parser('push', help='drop PDFs for the flow to attach')
    pu.add_argument('map')
    pu.add_argument('--source', required=True, help="rclone path the map's files are under")
    pu.add_argument('--to', default=None, help='only this address')
    pu.add_argument('--limit', type=int, default=None)
    pu.add_argument('--dry-run', action='store_true')
    pu.add_argument('--force', action='store_true', help='drop files already in the ledger again')
    st = sub.add_parser('status', help='what is waiting and what the flow reported')
    st.add_argument('--clear', action='store_true', help='delete the result files printed')
    args = parser.parse_args(argv)
    if args.verb == 'push':
        stats = push(load_map(Path(args.map)), args.source, to=args.to, limit=args.limit, dry_run=args.dry_run, force=args.force)
        verb = 'would drop' if args.dry_run else 'dropped'
        print(f"{verb} {len(stats['pushed'])}, already dropped {len(stats['skipped'])}, left for the next call {stats['remaining']}")
        for name in stats['pushed']:
            print(f'  {name}')
        if stats['failed']:
            print(f"STOPPED at {stats['failed']['name']}: {stats['failed']['error']}")
            return 1
        return 0
    report = status(clear=args.clear)
    print(f"waiting in the outbox: {len(report['waiting'])}")
    for name in report['waiting']:
        print(f'  {name}')
    print(f"results: {len(report['results'])}")
    for r in report['results']:
        print(f"  {r['outcome']:<18} {r['to']}  {r['attachment']}")
    return 0
if __name__ == '__main__':
    sys.exit(main())
