#!/usr/bin/env python3
"""
Sync ROAI daily logs → Chronicle Supabase database.

Usage:
  python sync-daily.py              # sync today's log
  python sync-daily.py 2026-12-22   # sync specific date
  python sync-daily.py --all        # sync all log files
  python sync-daily.py --dry-run    # preview without writing

Tasks are upserted by source_id — safe to run multiple times.
"""

import sys, re, json, hashlib, urllib.request, urllib.error
from pathlib import Path
from datetime import datetime, date

# Fix Windows console encoding
if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')

# ── CONFIG ────────────────────────────────────────────────────────────
SUPABASE_URL = 'https://wahjqwjclmrdqvnsxaof.supabase.co'
SUPABASE_KEY = ('eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9'
                '.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6IndhaGpxd2pjbG1yZHF2bnN4YW9mIiwi'
                'cm9sZSI6ImFub24iLCJpYXQiOjE3ODQzMzgzOTcsImV4cCI6MjA5OTkxNDM5N30'
                '.ceqAZXuq9lOVixo_aVzw85fFL-E8P1PfE1G5POdI_JM')
DAILY_LOG_DIR = Path(r'D:\Claude Cowork\ROAI\data\daily-log')
# ──────────────────────────────────────────────────────────────────────


def api(method, path, body=None):
    url = f'{SUPABASE_URL}/rest/v1/{path}'
    data = json.dumps(body).encode('utf-8') if body else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header('apikey', SUPABASE_KEY)
    req.add_header('Authorization', f'Bearer {SUPABASE_KEY}')
    req.add_header('Content-Type', 'application/json')
    req.add_header('Prefer', 'resolution=merge-duplicates,return=minimal')
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, b''
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def source_id(date_str, title):
    h = hashlib.md5(title.lower().strip().encode()).hexdigest()[:8]
    return f'roai-{date_str}-{h}'


THAI_RE = re.compile(r'[\u0E00-\u0E7F]')

def is_thai(text):
    return bool(THAI_RE.search(text))

def clean_title(raw):
    """Strip markdown markers from task title."""
    s = raw.strip().lstrip('-').strip()
    # Remove status emoji
    s = re.sub(r'^[✅⏳🔴🟡🟠📅]\s*', '', s)
    # Remove checkbox
    s = re.sub(r'^\[\s*[x ]\]\s*', '', s)
    # Extract bold text
    bold = re.match(r'\*\*(.+?)\*\*', s)
    if bold:
        rest = s[bold.end():].strip().lstrip('—').lstrip('-').strip()
        return bold.group(1).strip(), rest
    # Split on em-dash (U+2014 or U+2013)
    parts = re.split(r'\s*[\u2014\u2013]\s*', s, maxsplit=1)
    return parts[0].strip(), (parts[1].strip() if len(parts) > 1 else '')


def parse_log(filepath):
    """Return list of task dicts from one daily log file."""
    date_str = Path(filepath).stem
    tasks = []

    try:
        text = Path(filepath).read_text(encoding='utf-8')
    except Exception as e:
        print(f'  ✗ Cannot read {filepath}: {e}')
        return []

    section = ''
    cur = None

    for raw_line in text.splitlines():
        line = raw_line.rstrip()

        # Section header
        if line.startswith('## ') or line.startswith('### '):
            if cur:
                tasks.append(cur)
                cur = None
            section = line.lstrip('#').strip().lower()
            continue

        stripped = line.strip()
        if not stripped:
            continue

        # Detect indented sub-bullet (4+ spaces or tab)
        indent = len(raw_line) - len(raw_line.lstrip())
        is_sub = indent >= 2

        # Top-level task line
        is_done  = stripped.startswith('- ✅') or (stripped.startswith('- **') and 'completed' in section)
        is_pend  = re.match(r'^- \[\s*[ x]\]', stripped) is not None
        is_prog  = stripped.startswith('- ⏳')

        if (is_done or is_pend or is_prog) and not is_sub:
            if cur:
                tasks.append(cur)
            title, hint = clean_title(stripped)
            if not title or len(title) < 3:
                cur = None
                continue
            if is_done or 'completed' in section:
                status = 'Done'
            elif is_prog:
                status = 'In Progress'
            else:
                status = 'Not Started'

            # Route title to correct language column; title_th is NOT NULL in DB
            if is_thai(title):
                t_th, t_en = title, ''
            else:
                t_en, t_th = title, ''

            cur = {
                'title_en': t_en,
                'title_th': t_th,
                'body_en': hint or None,
                'status': status,
                'task_date': date_str,
                'category': 'ROAI Work',
                'priority': 'medium',
                'source_id': source_id(date_str, title),
                'created_at': datetime.now().isoformat(),
                'updated_at': datetime.now().isoformat(),
            }

        # Sub-bullet: append to current task body
        elif is_sub and cur and stripped.startswith('- '):
            detail = stripped[2:].strip()
            if detail:
                prev = cur.get('body_en') or ''
                cur['body_en'] = (prev + '\n• ' + detail).lstrip('\n')

    if cur:
        tasks.append(cur)

    # Deduplicate by source_id within this file
    seen = set()
    unique = []
    for t in tasks:
        if t['source_id'] not in seen:
            seen.add(t['source_id'])
            unique.append(t)
    return unique


def sync_file(filepath, dry_run=False):
    date_str = Path(filepath).stem
    tasks = parse_log(filepath)
    if not tasks:
        print(f'  {date_str}: no tasks found')
        return 0, 0

    ok = err = 0
    for task in tasks:
        status_icon = {'Done': '[DONE]', 'In Progress': '[WIP] ', 'Not Started': '[TODO]'}.get(task['status'], '[?]  ')
        title_preview = (task['title_en'] or task['title_th'] or '')[:60]
        if dry_run:
            print(f'  {status_icon} [{task["status"]:12}] {title_preview}')
            ok += 1
        else:
            code, resp = api('POST', 'tasks', task)
            if code in (200, 201):
                ok += 1
                print(f'  {status_icon} {title_preview}')
            else:
                err += 1
                print(f'  ✗ {title_preview} → HTTP {code}: {resp[:80]}')
    return ok, err


def main():
    args = sys.argv[1:]
    dry_run = '--dry-run' in args
    sync_all = '--all' in args
    date_arg = next((a for a in args if re.fullmatch(r'\d{4}-\d{2}-\d{2}', a)), None)

    if dry_run:
        print('[DRY RUN — no changes]\n')

    total_ok = total_err = 0

    if date_arg:
        fp = DAILY_LOG_DIR / f'{date_arg}.md'
        if not fp.exists():
            print(f'File not found: {fp}')
            sys.exit(1)
        print(f'Syncing {date_arg}...')
        ok, err = sync_file(fp, dry_run)
        total_ok += ok; total_err += err

    elif sync_all:
        files = sorted(DAILY_LOG_DIR.glob('*.md'))
        print(f'Found {len(files)} files in {DAILY_LOG_DIR}\n')
        for fp in files:
            print(f'{fp.stem}:')
            ok, err = sync_file(fp, dry_run)
            total_ok += ok; total_err += err

    else:
        # Default: sync today
        today = date.today().isoformat()
        fp = DAILY_LOG_DIR / f'{today}.md'
        if fp.exists():
            print(f'Syncing {today}...')
            ok, err = sync_file(fp, dry_run)
            total_ok += ok; total_err += err
        else:
            print(f"No log found for today ({today}).")
            print(f"Use:  python sync-daily.py --all  to sync all logs")
            print(f"      python sync-daily.py 2026-12-22  for a specific date")

    if not dry_run and (total_ok or total_err):
        print(f'\n{total_ok} tasks synced', end='')
        if total_err:
            print(f', {total_err} errors', end='')
        print()


if __name__ == '__main__':
    main()
