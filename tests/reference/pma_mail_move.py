"""Code of PMA's scripts/mail_move.py, with its comments and docstrings left out (see SOURCE_COMMIT)."""
from __future__ import annotations
import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))
from config import settings
from utils.dates import utcnow
SCHEMA = 'pma-mail-move/v1'
_MESSAGE_ID = re.compile('^<[^\\s<>]+@[^\\s<>]+>$')

def _rclone(*args: str, timeout: int=180) -> subprocess.CompletedProcess:
    return subprocess.run(['rclone', *args], capture_output=True, text=True, timeout=timeout)

def check_message_id(message_id: str) -> str:
    if not _MESSAGE_ID.match(message_id or ''):
        raise ValueError(f'not a Message-ID (expected <local@domain>): {message_id!r}')
    return message_id

def op_name(message_id: str, stamp: str) -> str:
    digest = hashlib.sha1(check_message_id(message_id).encode('utf-8')).hexdigest()[:16]
    return f'move_{digest}_{stamp}.json'

def op_body(message_id: str, queued_at: str) -> str:
    return json.dumps({'schema': SCHEMA, 'message_id': check_message_id(message_id), 'queued_at': queued_at}, indent=1) + '\n'

def _ledger_file() -> Path:
    return Path(settings.MAIL_MOVE_LOCAL_ROOT) / 'ledger.json'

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

def push(message_ids: list[str], *, limit: int | None=None, dry_run: bool=False, force: bool=False) -> dict:
    limit = settings.MAIL_MOVE_PUSH_LIMIT if limit is None else limit
    remote = settings.MAIL_MOVE_REMOTE_ROOT
    ids = list(dict.fromkeys((check_message_id(m) for m in message_ids)))
    ledger = _load_ledger()
    staging = Path(settings.MAIL_MOVE_LOCAL_ROOT) / 'staging'
    stats = {'pushed': [], 'skipped': [], 'remaining': 0, 'failed': None}
    for message_id in ids:
        if message_id in ledger and (not force):
            stats['skipped'].append(message_id)
            continue
        if len(stats['pushed']) >= limit or stats['failed']:
            stats['remaining'] += 1
            continue
        if dry_run:
            stats['pushed'].append(message_id)
            continue
        now = utcnow()
        name = op_name(message_id, now.strftime('%Y%m%dT%H%M%S%f'))
        staging.mkdir(parents=True, exist_ok=True)
        local = staging / name
        local.write_text(op_body(message_id, now.strftime('%Y-%m-%dT%H:%M:%SZ')), encoding='utf-8')
        done = _rclone('copyto', str(local), f'{remote}/outbox/{name}')
        if done.returncode != 0:
            stats['failed'] = {'message_id': message_id, 'error': (done.stderr or '').strip()[-300:]}
            stats['remaining'] += 1
            local.unlink(missing_ok=True)
            continue
        local.unlink(missing_ok=True)
        ledger[message_id] = {'pushed_at': now.strftime('%Y-%m-%d %H:%M:%S'), 'op': name}
        _save_ledger(ledger)
        stats['pushed'].append(message_id)
    return stats

def status(*, clear: bool=False) -> dict:
    remote = settings.MAIL_MOVE_REMOTE_ROOT
    waiting = _lsf(f'{remote}/outbox')
    results = []
    for name in _lsf(f'{remote}/inbox'):
        got = _rclone('cat', f'{remote}/inbox/{name}')
        try:
            body = json.loads(got.stdout) if got.returncode == 0 else {}
        except ValueError:
            body = {}
        outcome = body.get('outcome') or ('flow_error' if 'error' in body else 'unreadable')
        results.append({'file': name, 'outcome': outcome, 'message_id': body.get('message_id'), 'hits': body.get('hits')})
        if clear and got.returncode == 0:
            _rclone('deletefile', f'{remote}/inbox/{name}')
    return {'waiting': waiting, 'results': results}

def _lsf(remote_dir: str) -> list[str]:
    done = _rclone('lsf', remote_dir)
    return [line for line in done.stdout.splitlines() if line] if done.returncode == 0 else []

def main(argv: list[str] | None=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest='verb', required=True)
    pu = sub.add_parser('push', help='drop op files for the flow to act on')
    pu.add_argument('--message-id', action='append', default=[], dest='message_ids')
    pu.add_argument('--ids-file', default=None, help='one Message-ID per line')
    pu.add_argument('--limit', type=int, default=None)
    pu.add_argument('--dry-run', action='store_true')
    pu.add_argument('--force', action='store_true', help='drop messages already in the ledger again')
    st = sub.add_parser('status', help='what is waiting and what the flow reported')
    st.add_argument('--clear', action='store_true', help='delete the result files printed')
    args = parser.parse_args(argv)
    if args.verb == 'push':
        ids = list(args.message_ids)
        if args.ids_file:
            ids += [ln.strip() for ln in Path(args.ids_file).read_text(encoding='utf-8').splitlines() if ln.strip()]
        if not ids:
            parser.error('give at least one --message-id or an --ids-file')
        stats = push(ids, limit=args.limit, dry_run=args.dry_run, force=args.force)
        verb = 'would drop' if args.dry_run else 'dropped'
        print(f"{verb} {len(stats['pushed'])}, already dropped {len(stats['skipped'])}, left for the next call {stats['remaining']}")
        for message_id in stats['pushed']:
            print(f'  {message_id}')
        if stats['failed']:
            print(f"STOPPED at {stats['failed']['message_id']}: {stats['failed']['error']}")
            return 1
        return 0
    report = status(clear=args.clear)
    print(f"waiting in the outbox: {len(report['waiting'])}")
    for name in report['waiting']:
        print(f'  {name}')
    print(f"results: {len(report['results'])}")
    for r in report['results']:
        seen = '' if r['hits'] is None else f"  (the Inbox lookup found {r['hits']})"
        print(f"  {r['outcome']:<14} {r['message_id']}{seen}")
    return 0
if __name__ == '__main__':
    sys.exit(main())
