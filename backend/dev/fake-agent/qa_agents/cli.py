"""
A stand-in for the agents' `qa` command line (agents/qa_agents/cli.py), for developing and testing ntests without a
browser or a model. It takes the arguments the backend passes, prints a recorded real run line by line with pauses like
the real thing, and leaves the knowledge package the real agents export, in QA_WORKSPACE/<project>/website_knowledge/.

    Settings > Agents folder: backend/dev/fake-agent
    NTESTS_FAKE_DELAY=0.05      faster
    NTESTS_FAKE_FAIL=1          stops the way a missing model does
    NTESTS_FAKE_BREAK=Register  flows whose goal contains this fail from the second visit on: a regression
    NTESTS_FAKE_JSON=1          the learner also prints two findings as JSON lines, as in docs/AGENT_PROTOCOL.md
    NTESTS_FAKE_ASK=60          the learner asks once to send a form and waits up to this many seconds for the answer,
                                the way `--ask-before-risky` does (agents/qa_agents/learning_agent/approvals.py)

Like the real learner it also answers a person's `hint` on stdin with "Noted: ...", says when it read the client's notes
from the run's inbox (NTESTS_INBOX/notes.md), and saves a small picture of each visit as an `artifact` event.
"""

import argparse
import hashlib
import json
import os
import re
import struct
import sys
import threading
import time
import zlib
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

DELAY = float(os.environ.get('NTESTS_FAKE_DELAY', '0.4'))
BREAKING = os.environ.get('NTESTS_FAKE_BREAK', '').lower()
ASK_SECONDS = float(os.environ.get('NTESTS_FAKE_ASK') or 0)
RECORDED = Path(__file__).resolve().parent.parent / 'recorded_run.txt'
STOPPED = threading.Event()  # the orchestrator's cancel (docs/AGENT_PROTOCOL_V2.md), which a real agent obeys too


def listen():
    """Prints as version 1 still, but takes a version 2 cancel on stdin, as an agent part way through moving would."""
    for line in sys.stdin:
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if not isinstance(message, dict) or message.get('v') != 2:
            continue
        if message.get('type') == 'cancel':
            STOPPED.set()
        elif message.get('type') == 'hint' and isinstance((message.get('data') or {}).get('text'), str):
            emit('note', f"Noted: {message['data']['text'].strip()[:2000]}")


def picture(path: Path, shade: int) -> None:
    """A small plain PNG standing in for the learner's screenshot of a page."""
    width, height = 64, 40
    rows = b''.join(b'\x00' + bytes((shade, 120, 200 - shade)) * width for _ in range(height))
    chunk = lambda kind, data: struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
                     + chunk(b'IDAT', zlib.compress(rows)) + chunk(b'IEND', b''))


def emit(kind, text, **fields):
    print(json.dumps({'type': kind, 'text': text, **fields}), flush=True)


def ask(folder: Path, what: str, why: str) -> bool:
    """Asks for a person's OK as the real agents do: a question file, then its answer file, and no answer in time is a no."""
    ask_id = hashlib.sha1(f'{what}|{why}|{time.time()}'.encode()).hexdigest()[:12]
    approvals = folder / 'approvals'
    approvals.mkdir(parents=True, exist_ok=True)
    request, answer = approvals / f'{ask_id}.json', approvals / f'{ask_id}.answer'
    request.write_text(json.dumps({'id': ask_id, 'what': what, 'why': why, 'asked_at': time.time(), 'wait_seconds': ASK_SECONDS}), encoding='utf-8')
    emit('approval_needed', f'May the agent {what}? ({why})', id=ask_id, what=what, why=why, wait_seconds=ASK_SECONDS)
    yes, deadline = False, time.monotonic() + ASK_SECONDS
    try:
        while time.monotonic() < deadline and not STOPPED.is_set():
            if answer.is_file():
                yes = answer.read_text(encoding='utf-8').strip().lower() in {'yes', 'y', 'approve', 'approved', 'ok'}
                break
            time.sleep(0.25)
        emit('approval_answered', f'{"Allowed" if yes else "Not allowed"}: {what}', id=ask_id, allowed=yes)
        return yes
    finally:
        request.unlink(missing_ok=True)
        answer.unlink(missing_ok=True)


class Memory:
    """What the fake learned, kept between runs in one JSON file, and exported in the package's shape."""

    def __init__(self, folder: Path, url: str):
        self.folder, self.url = folder, url
        self.file = folder / 'fake_memory.json'
        self.data = json.loads(self.file.read_text(encoding='utf-8')) if self.file.exists() else {
            'visits': [], 'pages': {}, 'flows': {}, 'observations': [], 'overview': ''}

    def flow(self, visit, flow):
        flow_id = hashlib.sha256(flow['goal'].encode()).hexdigest()[:16]
        intent = 'negative' if re.search(r'invalid|empty|wrong|without|error', flow['goal'], re.I) else 'normal'
        known = self.data['flows'].setdefault(flow_id, {'id': flow_id, 'page': flow['page'], 'goal': flow['goal'], 'intent': intent, 'source': 'llm',
                                                        'importance': flow['importance'], 'status': 'done', 'times_done': 0, 'requires': [], 'produces': [], 'steps': []})
        known.update(verdict=flow.get('verdict', ''), last_result=flow.get('result', ''), last_visit=visit, times_done=known['times_done'] + 1)
        self.data['observations'].append({'id': len(self.data['observations']) + 1, 'run': visit, 'flow': flow_id, 'goal': flow['goal'], 'intent': intent,
                                          'page': flow['page'], 'went_to': flow['page'], 'reply': [], 'tone': '', 'calls': [], 'verdict': flow.get('verdict', ''),
                                          'explanation': flow.get('understood', ''), 'typed': {}})

    def save(self):
        """The memory, then the package: written after every visit, as the real agents do."""
        self.folder.mkdir(parents=True, exist_ok=True)
        self.file.write_text(json.dumps(self.data), encoding='utf-8')
        files = {
            'website_profile.json': {'website': urlsplit(self.url).hostname, 'purpose': self.data['overview'], 'journeys': [], 'questions': []},
            'structure/pages.json': [{'route': page, 'purpose': purpose, 'confidence': 0.8} for page, purpose in self.data['pages'].items()],
            'behaviour/flows.json': list(self.data['flows'].values()),
            'behaviour/workflows.json': [],
            'evidence/observations.json': self.data['observations'],
            'history/visits.json': self.data['visits'],
        }
        out = self.folder / 'website_knowledge'
        for name, data in files.items():
            (out / name).parent.mkdir(parents=True, exist_ok=True)
            (out / name).write_text(json.dumps(data), encoding='utf-8')
        (out / 'manifest.json').write_text(json.dumps({'schema_version': 1, 'files': sorted(files)}), encoding='utf-8')
        (self.folder / 'site_knowledge.md').write_text(f"# {urlsplit(self.url).hostname}\n\n{self.data['overview']}\n", encoding='utf-8')


def learn(args, memory: Memory) -> int:
    if os.environ.get('NTESTS_FAKE_FAIL'):
        print(f'\nStopped before opening the browser: The local model at {os.environ.get("LOCAL_LLM_BASE_URL")} does not answer.', flush=True)
        return 2
    inbox = Path(os.environ['NTESTS_INBOX']) / 'notes.md' if os.environ.get('NTESTS_INBOX') else None
    if inbox is not None and inbox.is_file():
        emit('note', 'I read the notes your team left for me.')
    first = len(memory.data['visits']) + 1
    visit, done, page, flow, asked = first - 1, 0, '/', None, not ASK_SECONDS
    for line in RECORDED.read_text(encoding='utf-8').splitlines():
        text = line.strip()
        if text.startswith('=== Run '):
            if flow:
                memory.flow(visit, flow)
                flow = None
            if done:
                memory.data['visits'][-1]['ended'] = datetime.now().isoformat()
                memory.save()  # so ntests can read each visit while the next runs
            done += 1
            if done > args.visits:
                break
            visit += 1
            memory.data['visits'].append({'run': visit, 'started': datetime.now().isoformat(), 'ended': '', 'actions': args.actions, 'llm_calls': 0, 'llm_seconds': 0})
            line = f'=== Run {visit}: {args.url} (up to {args.actions} actions) ==='
            print(line, flush=True)
            shot = memory.folder / 'screens' / f'fake-{visit:03d}.png'
            picture(shot, (visit * 60) % 200)
            emit('artifact', '/', path=str(shot), artifact='screenshot')
            continue
        elif m := re.match(r'LLM on (\S+?): (.*)', text):
            page = m.group(1)
            memory.data['pages'][page] = m.group(2)
            memory.data['visits'][-1]['llm_calls'] += 1
            memory.data['visits'][-1]['llm_seconds'] += 20.0
        elif m := re.match(r'(Trying|Checking) \[(\d+)\] (.+)', text):
            if flow:
                memory.flow(visit, flow)
            flow = {'goal': m.group(3), 'importance': int(m.group(2)), 'page': page}
        elif flow and text.startswith('Understood: '):
            flow['understood'] = text.removeprefix('Understood: ').partition(' | rule: ')[0]
        elif flow and (m := re.match(r'(.*?)\s*\[(worked|did_not_work|unclear)\]$', text)) and line.startswith('    '):
            flow['result'], flow['verdict'] = m.group(1), m.group(2)
            if BREAKING and BREAKING in flow['goal'].lower() and visit > first:
                flow['result'], flow['verdict'] = 'nothing visible: the button did nothing', 'did_not_work'
                line = '    nothing visible: the button did nothing [did_not_work]'
        elif text.startswith('Site overview: '):
            memory.data['overview'] = text.removeprefix('Site overview: ')
        print(line, flush=True)
        if not asked and text.startswith('LLM on'):
            asked = True
            ask(memory.folder, 'send the contact form with test data', 'sending a form can reach real people')
        if STOPPED.wait(DELAY * (3 if text.startswith(('LLM on', 'Understood')) else 1)):
            break
    if flow:
        memory.flow(visit, flow)
    if memory.data['visits'] and not memory.data['visits'][-1]['ended']:
        memory.data['visits'][-1]['ended'] = datetime.now().isoformat()
    memory.save()
    if os.environ.get('NTESTS_FAKE_JSON'):
        emit('note', 'Checking images and labels on every page read')
        emit('finding', 'Images without alt text', severity='low', page='/', number=visit,
             evidence='3 of 12 product images have no alt text', nextStep='Open the page with a screen reader and listen to the product list.')
        emit('finding', 'Checkout button has no accessible name', severity='high', page='/checkout', number=visit,
             evidence='<button class="btn-primary"><svg/></button>', nextStep='Tab to the button with a screen reader on.')
    emit('done', f'Learned over {args.visits} visits; the knowledge is in {memory.folder / "website_knowledge"}')
    return 0


def assigned() -> tuple[set, bool]:
    """The Focus: line of the run's inbox assignment.md, as words, and whether only those cases are wanted (a re-test)."""
    path = Path(os.environ.get('NTESTS_INBOX', '')) / 'assignment.md'
    text = path.read_text(encoding='utf-8') if os.environ.get('NTESTS_INBOX') and path.exists() else ''
    line = next((t for t in text.splitlines() if t.startswith('Focus:')), '')
    words = {w for w in re.findall(r'[a-z0-9]+', line.lower()) if len(w) > 3} - {'focus', 'with', 'that', 'from', 'they', 'their'}
    return words, 'Only the focus: yes' in text


def test(args, memory: Memory) -> int:
    """One case per flow that worked: it fails when NTESTS_FAKE_BREAK names it, and each failure is a confirmed bug."""
    flows = [f for f in memory.data['flows'].values() if f.get('verdict') == 'worked' and f['intent'] == 'normal']
    if not flows:
        emit('fatal', 'No test cases: nothing known can be tested yet')
        return 2
    focus, only = assigned()
    if focus:
        emit('note', f"My assignment from the Project manager: {'only ' if only else ''}the cases about {', '.join(sorted(focus))} first")
        about = lambda f: len(focus & set(re.findall(r'[a-z0-9]+', f['goal'].lower())))
        flows = sorted(flows, key=about, reverse=True)  # what the focus names first, as the real tester does
        flows = [f for f in flows if about(f)] if only else flows
    failed = 0
    for flow in flows:
        emit('flow_started', f"workflow: {flow['goal']}")
        if STOPPED.wait(DELAY):
            break
        broken = bool(BREAKING) and BREAKING in flow['goal'].lower()
        failed += broken
        emit('flow_result', 'the button did nothing' if broken else 'worked as learned', verdict='did_not_work' if broken else 'worked')
        if broken:
            emit('finding', f"{flow['goal']} no longer works", severity='high', page=flow['page'], evidence='the button did nothing',
                 nextStep='confirmed. Steps: open the page > fill the form > send it')
    emit('done', f'{len(flows)} test cases: {len(flows) - failed} passed, {failed} failed')
    return 0  # the findings say what failed; the exit code only says the work was done


def main() -> int:
    parser = argparse.ArgumentParser(prog='qa')
    parser.add_argument('command', choices=['learn', 'test'])
    parser.add_argument('name')
    parser.add_argument('--url', required=True)
    parser.add_argument('--visits', type=int, default=2)
    parser.add_argument('--actions', type=int, default=40)
    parser.add_argument('--field', action='append', default=[])
    parser.add_argument('--feature', default='')
    for flag in ('--json', '--watch', '--allow-forms', '--learn-first', '--no-confirm'):
        parser.add_argument(flag, action='store_true')
    args = parser.parse_args()
    if sys.stdin is not None and not sys.stdin.isatty():
        threading.Thread(target=listen, daemon=True).start()
    memory = Memory(Path(os.environ.get('QA_WORKSPACE', '.')) / args.name, args.url)
    return learn(args, memory) if args.command == 'learn' else test(args, memory)


if __name__ == '__main__':
    sys.exit(main())
