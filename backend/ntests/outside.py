"""What a person decides about the team's work and sends on: changed screenshots approved as the new baseline, a bug sent to
the client's GitHub or Jira, and a test login for each role the site has, so each role is tested signed in as itself.

Each of these is a person's own act in the app: nothing here runs on its own, and a bug leaves this computer only when a
person presses Send on it."""

from __future__ import annotations

import base64
import json
import re
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ntests import Error, paths, secrets
from ntests.events import events_of
from ntests.models import Project, Run

# ---------------------------------------------------------------------------------------------------------------- baselines
# The visual reviewer keeps them (agents/qa_agents/specialists/visual.py, class Baselines): `<viewport>/<page>.approved.png`,
# `.candidate.png` beside it, and index.json. A decision here is the same as `qa baselines <project> --approve KEY`.
APPROVED, CANDIDATE = 'approved', 'candidate'
KEY = re.compile(r'^[\w.-]+/[\w.-]+$')
PICTURE_MAX_BYTES = 8 * 1024 * 1024


def _baselines(project_id: str) -> Path:
    return paths.project_dir(project_id) / 'baselines'


def _index(folder: Path) -> dict[str, Any]:
    try:
        return json.loads((folder / 'index.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def _picture(file: Path) -> str | None:
    if not file.is_file() or file.stat().st_size > PICTURE_MAX_BYTES:
        return None
    return 'data:image/png;base64,' + base64.b64encode(file.read_bytes()).decode('ascii')


def baselines(project_id: str) -> list[dict[str, Any]]:
    """The changed screenshots waiting for a person's call, each with the approved picture and the new one."""
    folder = _baselines(project_id)
    waiting = []
    for key, entry in sorted(_index(folder).items()):
        if CANDIDATE not in entry or not KEY.match(key):
            continue
        viewport, page = key.split('/', 1)
        c = entry[CANDIDATE]
        waiting.append({'key': key, 'viewport': viewport, 'page': page, 'change': c.get('change', 0), 'build': c.get('build', ''),
                        'at': c.get('at', ''), 'approved': _picture(folder / f'{key}.{APPROVED}.png'),
                        'candidate': _picture(folder / f'{key}.{CANDIDATE}.png')})
    return waiting


def decide_baseline(project_id: str, key: str, approve: bool, by: str = '') -> None:
    """Approved, the new screenshot becomes the baseline; rejected, it is dropped and the change stays a bug."""
    folder = _baselines(project_id)
    index = _index(folder)
    candidate = folder / f'{key}.{CANDIDATE}.png'
    if not KEY.match(key) or CANDIDATE not in index.get(key, {}) or not candidate.is_file():
        raise Error('not_found', 'That changed screenshot is no longer waiting for a decision.')
    entry = index[key]
    if approve:
        candidate.replace(folder / f'{key}.{APPROVED}.png')
        entry[APPROVED] = {**entry.pop(CANDIDATE), 'approved_by': by}
    else:
        candidate.unlink()
        entry['rejected'] = {**entry.pop(CANDIDATE), 'rejected_by': by}
    (folder / 'index.json').write_text(json.dumps(index, indent=1), encoding='utf-8')


# ---------------------------------------------------------------------------------------------------------- issue trackers
TOKEN = '~issue tracker token'  # kept like a login, under a keyword no field has (secrets.IMAP_PASSWORD)
REPO = re.compile(r'^[\w.-]+/[\w.-]+$')
JIRA_KEY = re.compile(r'^[A-Z][A-Z0-9_]{0,19}$')
TIMEOUT = 20


def _tracker_file(project_id: str) -> Path:
    return paths.project_dir(project_id) / 'issue_tracker.json'


def _sent_file(project_id: str) -> Path:
    return paths.project_dir(project_id) / 'issues_sent.json'


def _load(file: Path) -> dict[str, Any]:
    try:
        return json.loads(file.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def tracker(project_id: str) -> dict[str, Any]:
    """Where this project's bugs go, never the token itself, and the bugs already sent."""
    t = _load(_tracker_file(project_id))
    return {'kind': t.get('kind', ''), 'repo': t.get('repo', ''), 'site': t.get('site', ''), 'projectKey': t.get('project_key', ''),
            'email': t.get('email', ''), 'hasToken': secrets.read(project_id, TOKEN) is not None, 'sent': _load(_sent_file(project_id))}


def save_tracker(project_id: str, kind: str, repo: str = '', site: str = '', project_key: str = '', email: str = '',
                 token: str | None = None) -> dict[str, Any]:
    if kind == 'github':
        if not REPO.match(repo.strip()):
            raise Error('invalid', 'Give the GitHub repository as owner/name, like acme/shop.')
        saved = {'kind': kind, 'repo': repo.strip()}
    elif kind == 'jira':
        site = site.strip().rstrip('/')
        if not re.match(r'^https://[\w.-]+(:\d+)?$', site):
            raise Error('invalid', 'Give the Jira site as its https address, like https://acme.atlassian.net.')
        if not JIRA_KEY.match(project_key.strip()):
            raise Error('invalid', 'Give the Jira project key in capitals, like SHOP.')
        if '@' not in email:
            raise Error('invalid', 'Give the email of the Jira account the token belongs to.')
        saved = {'kind': kind, 'site': site, 'project_key': project_key.strip(), 'email': email.strip()}
    elif kind == '':
        _tracker_file(project_id).unlink(missing_ok=True)
        secrets.delete(project_id, TOKEN)
        return tracker(project_id)
    else:
        raise Error('invalid', 'The issue tracker is github or jira.')
    paths.project_dir(project_id).mkdir(parents=True, exist_ok=True)
    _tracker_file(project_id).write_text(json.dumps(saved, indent=1), encoding='utf-8')
    if token:
        secrets.save(project_id, TOKEN, token.strip())
    return tracker(project_id)


def _post(url: str, body: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
    request = urllib.request.Request(url, json.dumps(body).encode(), {'Content-Type': 'application/json', 'User-Agent': 'ntests', **headers})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:  # noqa: S310 (https only: checked when saved)
            return json.loads(response.read() or b'{}')
    except urllib.error.HTTPError as e:
        said = e.read(400).decode('utf-8', errors='replace')
        hint = {401: 'the token was refused', 403: 'the token may not create issues there', 404: 'no such repository or project, or the token cannot see it'}.get(e.code, '')
        raise Error('not_ready', f'The tracker said {e.code}{": " + hint if hint else ""}. {said}'.strip()) from None
    except (urllib.error.URLError, TimeoutError) as e:
        raise Error('not_ready', f'Could not reach the tracker: {getattr(e, "reason", e)}') from None


def send_issue(project_id: str, finding_id: str, title: str, body: str, severity: str = '') -> dict[str, Any]:
    """Files the bug in the project's tracker, once: a bug already sent gives its issue back."""
    sent = _load(_sent_file(project_id))
    if finding_id in sent:
        return sent[finding_id]
    t = _load(_tracker_file(project_id))
    token = secrets.read(project_id, TOKEN)
    if not t.get('kind') or not token:
        raise Error('invalid', "Set this project's issue tracker first, in Logins and data.")
    title, body = title.strip()[:250] or 'Bug found by ntests', body[:60000]
    if t['kind'] == 'github':
        made = _post(f"https://api.github.com/repos/{t['repo']}/issues", {'title': title, 'body': body},
                     {'Authorization': f'Bearer {token}', 'Accept': 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28'})
        issue = {'url': str(made.get('html_url', '')), 'key': f"#{made.get('number', '')}"}
    else:
        auth = base64.b64encode(f"{t['email']}:{token}".encode()).decode('ascii')
        fields = {'project': {'key': t['project_key']}, 'summary': title, 'description': body, 'issuetype': {'name': 'Bug'}}
        if severity in ('high', 'medium', 'low'):
            fields['labels'] = [f'severity-{severity}']
        made = _post(f"{t['site']}/rest/api/2/issue", {'fields': fields}, {'Authorization': f'Basic {auth}', 'Accept': 'application/json'})
        issue = {'url': f"{t['site']}/browse/{made.get('key', '')}", 'key': str(made.get('key', ''))}
    issue['at'] = datetime.now(UTC).isoformat(timespec='seconds')
    sent[finding_id] = issue
    _sent_file(project_id).write_text(json.dumps(sent, indent=1), encoding='utf-8')
    return issue


# ------------------------------------------------------------------------------------------------------------------ roles
ROLE = re.compile(r'^[\w][\w .-]{0,39}$')


def _roles_file(project_id: str) -> Path:
    return paths.project_dir(project_id) / 'roles.json'


def _role_keyword(role: str, keyword: str) -> str:
    return f'~role {role.lower()}: {keyword.lower()}'  # under a keyword no field has, so it never fills a form on its own


def roles(project_id: str) -> dict[str, list[str]]:
    """Each role's login fields, like {'admin': ['email', 'password']}: the values stay in the keychain."""
    return {str(k): [str(x) for x in v] for k, v in _load(_roles_file(project_id)).items() if isinstance(v, list)}


def save_role_login(project_id: str, role: str, keyword: str, value: str) -> dict[str, list[str]]:
    role, keyword = role.strip().lower(), keyword.strip().lower()
    if not ROLE.match(role):
        raise Error('invalid', 'Name the role in a word or two, like admin or viewer.')
    secrets.save(project_id, _role_keyword(role, keyword), value)
    all_roles = roles(project_id)
    all_roles[role] = sorted({*all_roles.get(role, []), keyword})
    paths.project_dir(project_id).mkdir(parents=True, exist_ok=True)
    _roles_file(project_id).write_text(json.dumps(all_roles, indent=1), encoding='utf-8')
    return all_roles


def remove_role(project_id: str, role: str) -> dict[str, list[str]]:
    all_roles = roles(project_id)
    for keyword in all_roles.pop(role, []):
        secrets.delete(project_id, _role_keyword(role, keyword))
    _roles_file(project_id).write_text(json.dumps(all_roles, indent=1), encoding='utf-8')
    return all_roles


def role_logins(project: Project, role: str) -> dict[str, str]:
    """A role's login by field keyword, as a run signed in as that role takes it in place of the project's own login."""
    fields = roles(project.id).get(role)
    if fields is None:
        raise Error('invalid', f'No login is saved for the role {role}.')
    return {k: v for k in fields if (v := secrets.read(project.id, _role_keyword(role, k))) is not None}


def role_of(run: Run) -> str:
    values = run.options.get('values') if isinstance(run.options, dict) else None
    return str(values.get('role') or '') if isinstance(values, dict) else ''


def role_results(project_id: str, runs: list[Run]) -> list[dict[str, Any]]:
    """For each role, its latest finished run signed in as it: the pages it reached, its flows and its bugs. A page one role
    reached and another did not is where to look for a role seeing what it shouldn't, or missing what it should."""
    latest: dict[str, Run] = {}
    for run in runs:  # newest first
        role = role_of(run)
        if role and run.status != 'running':
            latest.setdefault(role, run)
    results = []
    for role in roles(project_id):
        run = latest.get(role)
        if run is None:
            results.append({'role': role, 'runId': '', 'pages': [], 'worked': 0, 'broke': 0, 'bugs': 0})
            continue
        seen = events_of(run)
        pages = sorted({_path(e.text.split(': ', 1)[0] if e.kind == 'page_understood' else e.text)
                        for e in seen if e.kind in ('page_opened', 'page_understood') and e.text} - {''})
        results.append({'role': role, 'runId': run.id, 'status': run.status, 'at': run.ended_at or run.started_at, 'pages': pages,
                        'worked': sum(e.kind == 'flow_result' and e.verdict == 'worked' for e in seen),
                        'broke': sum(e.kind == 'flow_result' and e.verdict == 'did_not_work' for e in seen),
                        'bugs': sum(e.kind == 'finding' for e in seen)})
    return results


def _path(text: str) -> str:
    text = text.strip()
    m = re.match(r'^https?://[^/]+(/[^\s?#]*)?', text)
    return (m[1] or '/') if m else text if text.startswith('/') else ''
