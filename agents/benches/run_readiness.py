"""
Is this release ready to leave beta? Every criterion of docs/RELEASE-CRITERIA.md measured, as a pass/fail table with the
evidence behind each line. Bench rounds are read from this repository's workspace/, so only rounds run on its own code count.

    python benches/run_readiness.py                    # measure; runs lint, type check and the fast tests
    python benches/run_readiness.py --no-tests         # leave the tests out (minutes faster)
    python benches/run_readiness.py --fresh-setup      # first set up a fresh clone online with setup.ps1, and record it

Exit 0 when every line passes, 1 otherwise. The table is also written to workspace/readiness.md.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

AGENTS = Path(__file__).resolve().parents[1]
REPO = AGENTS.parent
WORKSPACE = Path(os.environ.get('QA_HOME') or REPO / 'workspace')
ROUNDS = 3  # the latest rounds of each bench that must all be at the bar
MOST_FALSE = 0.02  # false alarms on the practice sites, of confirmed findings
VERDICTS = ('real', 'demo quirk', 'false alarm')

Line = tuple[str, bool, str]  # what, passed, evidence


def history(name: str) -> list[dict]:
    path = WORKSPACE / name
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line.strip()]


def rounds(what: str, records: list[dict], score: Callable[[dict], tuple[int, int, int] | None], bar: int, where: str) -> Line:
    """The latest ROUNDS records that score this kind: each found >= bar with 0 false alarms."""
    # A label run twice is one round, held to its worse run
    by_label: dict[str, tuple[int, int, int]] = {}
    for i, r in enumerate(records):
        if (s := score(r)) is not None:
            label = r.get('label') or r.get('at') or f'#{i + 1}'
            old = by_label.pop(label, s)
            by_label[label] = (min(old[0], s[0]), s[1], max(old[2], s[2]))
    scored = list(by_label.items())[-ROUNDS:]
    shown = '; '.join(f'{label}: {found}/{planted}, {false} false' for label, (found, planted, false) in scored)
    if len(scored) < ROUNDS:
        return what, False, f'{len(scored)} of {ROUNDS} rounds run ({shown or "none"}) in {where}'
    ok = all(found >= bar and false == 0 for found, _, false in (s for _, s in scored))
    return what, ok, f'bar {bar}, last {ROUNDS}: {shown} ({where})'


def functional(site: str, first_visit: bool) -> Callable[[dict], tuple[int, int, int] | None]:
    def score(r: dict) -> tuple[int, int, int] | None:
        if r.get('site') != site or bool(r.get('first_visit')) != first_visit or r.get('bugs') is None:
            return None
        return r.get('found', 0), len(r['bugs']), r.get('false_alarms', 0)
    return score


def api(site: str) -> Callable[[dict], tuple[int, int, int] | None]:
    return lambda r: (r.get('found', 0), len(r.get('bugs') or []), r.get('false_alarms', 0)) if r.get('site') == site else None


def widgets(r: dict) -> tuple[int, int, int] | None:
    rows = [w for w in r.get('rows') or [] if w.get('bug')]
    if r.get('keyboard_only') or not rows:
        return None
    return sum(1 for w in rows if w.get('found')), len(rows), r.get('false_alarms', 0)


def keyboard(r: dict) -> tuple[int, int, int] | None:
    s = r.get('keyboard_score') if r.get('keyboard_only') else None
    return (s['found'], s['planted'], s['false_alarms']) if s else None


def scored(kind: str) -> Callable[[dict], tuple[int, int, int] | None]:
    def score(r: dict) -> tuple[int, int, int] | None:
        s = (r.get('scores') or {}).get(kind)
        return (s['found'], s['planted'], s['false_alarms']) if s else None
    return score


def benches() -> list[Line]:
    f, a, w, s, r = (history(n) for n in ('functional_bench_results.jsonl', 'api_bench_results.jsonl', 'interaction_bench_results.jsonl',
                                         'specialist_bench_results.jsonl', 'reach_bench_results.jsonl'))
    where = 'workspace/'
    return [
        rounds('Functional: shop site, learned', f, functional('chain', False), 7, where + 'functional_bench_results.jsonl'),
        rounds('Functional: admin site, learned', f, functional('admin', False), 5, where + 'functional_bench_results.jsonl'),
        rounds('Functional: shop site, first visit', f, functional('chain', True), 6, where + 'functional_bench_results.jsonl'),
        rounds('Functional: admin site, first visit', f, functional('admin', True), 5, where + 'functional_bench_results.jsonl'),
        rounds('API: shop site', a, api('chain'), 4, where + 'api_bench_results.jsonl'),
        rounds('API: admin site', a, api('admin'), 4, where + 'api_bench_results.jsonl'),
        rounds('Interaction: widget site', w, widgets, 16, where + 'interaction_bench_results.jsonl'),
        rounds('Keyboard only: widget site', w, keyboard, keyboard_bar(w), where + 'interaction_bench_results.jsonl'),
        *(rounds(name, s, scored(kind), bar, where + 'specialist_bench_results.jsonl')
          for name, kind, bar in (('Accessibility', 'accessibility', 3), ('Performance', 'speed', 2), ('Visual regression', 'visual', 2),
                                  ('Security, passive', 'security', 6))),
        *(rounds(name, r, scored(kind), bar, where + 'reach_bench_results.jsonl')
          for name, kind, bar in (('Compatibility', 'compatibility', 1), ('Mobile web', 'mobile', 2), ('Localization', 'localization', 3))),
    ]


def keyboard_bar(records: list[dict]) -> int:
    """Every mouse-only widget: as many as the latest keyboard round planted."""
    latest = next((r['keyboard_score'] for r in reversed(records) if r.get('keyboard_only') and r.get('keyboard_score')), None)
    return latest['planted'] if latest else 1


def practice_sites() -> Line:
    what = 'Practice sites: false alarms under 2%'
    full = [r for r in history('real_sites_results.jsonl') if r.get('forms') and len(r.get('summary') or {}) >= 5
            and all(len(site.get('steps') or {}) >= 8 for site in r['summary'].values())]
    if not full:
        return what, False, 'no full run of the practice sites with forms on (benches/run_real_sites.py --forms)'
    run = full[-1]
    out = Path(run['out'])
    review_path = out / 'review.json'
    found = [(site, f['title']) for site, s in run['summary'].items() for f in s.get('confirmed') or []]
    if not review_path.exists():
        return what, False, f'{len(found)} findings in {out.name}, not reviewed yet: no {review_path}'
    review = json.loads(review_path.read_text(encoding='utf-8'))
    verdicts = [str((review.get(site) or {}).get(title, '')).lower() for site, title in found]
    unreviewed = sum(1 for v in verdicts if v not in VERDICTS)
    false = verdicts.count('false alarm')
    share = false / len(found) if found else 0
    ok = not unreviewed and share < MOST_FALSE
    return what, ok, (f'{false} false of {len(found)} ({share:.1%}); {verdicts.count("real")} real, {verdicts.count("demo quirk")} demo quirks'
                      + (f'; {unreviewed} without a verdict' if unreviewed else '') + f' ({review_path})')


def resume() -> Line:
    runs = history('resume_check_results.jsonl')
    if not runs:
        return 'Resume after a crash', False, 'never checked: benches/run_resume_check.py'
    r = runs[-1]
    return 'Resume after a crash', bool(r.get('passed')), (f"{r['saved_before_kill']} saved, killed, resumed: {r['results']} of {r['cases']} results; "
                                                          + ', '.join(k for k, v in r['checks'].items() if not v) if not r.get('passed') else
                                                          f"{r['saved_before_kill']} saved, killed, resumed: {r['results']} of {r['cases']} results, none run twice ({r['at'][:16]})")


def fresh_setup() -> dict:
    """setup.ps1 in a fresh clone of this checkout's branch, online. Recorded for the readiness line."""
    folder = Path(tempfile.mkdtemp(prefix='ntests_fresh_'))
    branch = subprocess.run(['git', 'rev-parse', '--abbrev-ref', 'HEAD'], cwd=REPO, capture_output=True, text=True).stdout.strip()
    subprocess.run(['git', 'clone', '-q', '--branch', branch, str(REPO), str(folder / 'ntests')], check=True)
    log = folder / 'setup.log'
    with log.open('w', encoding='utf-8') as out:
        code = subprocess.run(['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', 'setup.ps1', '-NoPrompt'], cwd=folder / 'ntests',
                              stdout=out, stderr=subprocess.STDOUT, timeout=3600).returncode
    text = log.read_text(encoding='utf-8', errors='replace')
    ready = {name: bool(re.search(rf'^ok\s+{name}\b', text, re.M)) for name in ('Agents', 'Python', 'Browser', 'Model')}
    built = (folder / 'ntests' / 'apps' / 'desktop' / 'dist' / 'index.html').exists()
    record = {'at': datetime.now(UTC).isoformat(), 'exit': code, 'ready': ready, 'screens_built': built, 'log': str(log),
              'passed': code == 0 and all(ready.values()) and built}
    with open(WORKSPACE / 'setup_check_results.jsonl', 'a', encoding='utf-8') as out:
        out.write(json.dumps(record) + '\n')
    return record


def setup() -> Line:
    runs = history('setup_check_results.jsonl')
    if not runs:
        return 'Setup from a fresh clone, online', False, 'never checked: run_readiness.py --fresh-setup'
    r = runs[-1]
    shown = ', '.join(f"{k} {'ok' if v else 'NOT ok'}" for k, v in r['ready'].items())
    return 'Setup from a fresh clone, online', bool(r['passed']), f"exit {r['exit']}; {shown}; screens {'built' if r['screens_built'] else 'NOT built'} ({r['log']})"


def command(what: str, args: list[str], cwd: Path, env: dict | None = None, timeout: int = 2400) -> Line:
    try:
        done = subprocess.run(args, cwd=cwd, capture_output=True, text=True, encoding='utf-8', errors='replace', env=env, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return what, False, f'could not run: {e}'[:200]
    lines = [line for line in (done.stdout + done.stderr).strip().splitlines() if line.strip()]
    return what, done.returncode == 0, (lines[-1] if lines else f'exit {done.returncode}')[:200]


def code_checks(tests: bool) -> list[Line]:
    env = {**os.environ, 'PYRIGHT_PYTHON_IGNORE_WARNINGS': '1', 'PYTHONPATH': os.pathsep.join(['.', 'vendor', 'benches'])}
    lines = [command('Lint', [sys.executable, '-m', 'ruff', 'check', '.'], REPO),
             command('Type check', [sys.executable, '-m', 'pyright', '-p', 'pyrightconfig.json'], REPO, env)]
    if tests:
        lines += [command('Tests: agents', [sys.executable, '-m', 'pytest', '-q', '-m', 'not slow', '-p', 'no:cacheprovider'], AGENTS, env),
                  command('Tests: backend', [sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider'], REPO / 'backend', env)]
    return lines


def known_issues() -> Line:
    path = REPO / 'docs' / 'KNOWN-ISSUES.md'
    if not path.exists():
        return 'No open high or critical issue', False, 'no docs/KNOWN-ISSUES.md'
    rows = [line for line in path.read_text(encoding='utf-8').splitlines() if line.startswith('|') and not set(line) <= set('|-: ')]
    open_high = [r for r in rows[1:] if re.search(r'\|\s*(high|critical)\s*\|', r, re.I) and re.search(r'\|\s*open\s*\|', r, re.I)]
    return 'No open high or critical issue', not open_high, f'{len(rows) - 1} known, {len(open_high)} open high or critical (docs/KNOWN-ISSUES.md)'


def versions() -> Line:
    found = {}
    for name, path, pattern in (('agents', 'agents/pyproject.toml', r'^version = "([^"]+)"'), ('app', 'apps/desktop/package.json', r'"version": "([^"]+)"'),
                                ('backend', 'backend/ntests/__init__.py', r"__version__ = '([^']+)'")):
        match = re.search(pattern, (REPO / path).read_text(encoding='utf-8'), re.M)
        found[name] = match.group(1) if match else '?'
    one = len({re.sub(r'[-.]?rc\.?', 'rc', v) for v in found.values()}) == 1 and '?' not in found.values()  # 1.0.0rc1 (Python) is 1.0.0-rc.1 (npm)
    version = found['app']  # the tag carries the npm form, v1.0.0-rc.1
    tagged = subprocess.run(['git', 'tag', '--list', f'v{version}'], cwd=REPO, capture_output=True, text=True).stdout.strip()
    shown = ', '.join(f'{k} {v}' for k, v in found.items())
    return 'One version, tagged', one and bool(tagged), f"{shown}; tag v{version} {'exists' if tagged else 'missing'}"


def guide() -> Line:
    shell = (REPO / 'apps' / 'desktop' / 'src' / 'components' / 'Shell.tsx').read_text(encoding='utf-8')
    # Each NavLink to a fixed address is a screen; its words before any {expression}, tags taken out, are its name
    inner = re.findall(r'<NavLink[^>]*\bto="/[^"]*"[^>]*>(.*?)</NavLink>', shell, re.S)
    screens = [name for i in inner if (name := re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', i).split('{')[0]).strip())]
    text = (REPO / 'docs' / 'USER-GUIDE.md').read_text(encoding='utf-8').lower()
    missing = [s for s in screens if s.lower() not in text]
    limits = 'known limits' in text
    ok = bool(screens) and not missing and limits
    return 'User guide covers every screen and the limits', ok, (f"{len(screens)} screens ({', '.join(screens)})" + (f"; not in the guide: {', '.join(missing)}" if missing else '')
                                                               + ('' if limits else '; no "Known limits" section'))


def docs() -> Line:
    missing = [n for n in ('CHANGELOG.md', 'docs/RELEASE-NOTES.md') if not (REPO / n).exists()]
    return 'Changelog and release notes', not missing, f"missing: {', '.join(missing)}" if missing else 'CHANGELOG.md, docs/RELEASE-NOTES.md'


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0].strip(), formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--no-tests', action='store_true', help='Leave out the test suites')
    parser.add_argument('--fresh-setup', action='store_true', help='Set up a fresh clone online first, and record it')
    args = parser.parse_args()
    if args.fresh_setup:
        print('Setting up a fresh clone, online...', flush=True)
        print(json.dumps(fresh_setup()), flush=True)
    sections = [('1. Every kind of testing', benches()), ('2. Real sites', [practice_sites()]), ('3. When things go wrong', [resume(), setup()]),
                ('4. The code', [*code_checks(not args.no_tests), known_issues(), versions()]), ('5. For people', [guide(), docs()])]
    out = [f"# Readiness, {datetime.now().strftime('%Y-%m-%d %H:%M')}\n", '| | Criterion | Evidence |', '|---|---|---|']
    for title, lines in sections:
        out.append(f'| | **{title}** | |')
        out += [f"| {'PASS' if ok else 'FAIL'} | {what} | {evidence.replace('|', '/')} |" for what, ok, evidence in lines]
    passed = sum(1 for _, lines in sections for _, ok, _ in lines if ok)
    total = sum(len(lines) for _, lines in sections)
    out.append(f'\n{passed} of {total} criteria pass.')
    text = '\n'.join(out)
    print(text)
    (WORKSPACE / 'readiness.md').write_text(text + '\n', encoding='utf-8')
    return 0 if passed == total else 1


if __name__ == '__main__':
    sys.exit(main())
