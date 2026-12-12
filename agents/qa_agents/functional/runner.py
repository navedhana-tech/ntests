"""
Runs the functional tester's cases in a browser, through the learning agent's own runner: the same safety gate, the same
values (the test account and its password from the site's memory), the same way of finding controls and judging replies.
It runs on a copy of the site's memory, so testing never changes what the learning agent knows. Each case gets a browser of
its own, so one case's session can't make another pass. judge() then checks the case's oracle against what happened.
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
import secrets
import shutil
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

from pydantic import BaseModel, Field

from qa_agents.drivers.base import CONTROL_COVERED
from qa_agents.functional.bugs import _classify_browser_error
from qa_agents.functional.cases import ECHO_LENGTH, REVIEW, TYPED, TestCase, echoed, key_paths, missing_paths
from qa_agents.knowledge.memory_graph import component_id, page_type_of
from qa_agents.learning_agent.learning_memory import flow_id_of, sign_in_flow
from qa_agents.learning_agent.understanding.data_checks import in_order
from qa_agents.learning_agent.understanding.site_state import SIGNED_IN, facts_from_storage

# passed: the expected behaviour was seen. failed: what happened contradicts an expectation that can be relied on.
# blocked: setup, sign-in or the environment (a browser that won't start) failed, so the feature wasn't reached.
# not run: skipped, by a time limit or a flow that couldn't be run. inconclusive: not enough evidence either way: never a bug
PASSED, FAILED, BLOCKED, NOT_RUN, INCONCLUSIVE = 'passed', 'failed', 'blocked', 'not run', 'inconclusive'
MIN_SHOWN = 6  # shorter typed values turn up on pages by chance
MIN_LIST = 3  # fewer items than this is no list to judge
HIDDEN = '***'
BROWSER_START_SECONDS = 60
CASE_SECONDS = 300
LIST_WAIT_READS, LIST_WAIT_SECONDS = 8, 0.75  # how long a list may take to change after the click: 6 seconds


class CaseResult(BaseModel):
    case_id: str
    title: str
    kind: str
    weight: str
    status: str  # PASSED, FAILED, BLOCKED, NOT_RUN or INCONCLUSIVE
    expected: str
    expected_from: list[str] = Field(default_factory=list)  # the claims, flows or endpoints the expectation rests on
    actual: str
    steps: list[str] = Field(default_factory=list)  # what was done, in order, to reproduce it
    observations: list[int] = Field(default_factory=list)  # in the test run's memory
    network: list[str] = Field(default_factory=list)  # writes and their statuses
    console: list[str] = Field(default_factory=list)  # JavaScript errors and failed requests on the last page
    screenshot: str = ''  # of the last page, for any result but a pass
    seconds: float = 0
    session: int = 0  # which browser of the run
    attempt: int = 1  # 2 when run again to confirm
    check_status: str = ''  # what the case's own check gave, before the site's errors were counted: a case can show two bugs
    site_errors: list[str] = Field(default_factory=list)  # server or JavaScript errors on the site while it ran


def site_errors(pages: list[Any], site: str, everything: bool = False, page_url: str = '') -> list[str]:
    """What broke on the site itself while a case ran, from the pages' own error records: a server error (5xx), an uncaught
    JavaScript error or a crash, classified as the bug finder does. A failed load of another host's file, like an ad, is that
    host's, and 401 or 403 is an answer, not a fault. With everything, client errors (4xx) count too, as a page check needs."""
    found = []
    for page in pages:
        for error in getattr(page, 'errors', None) or []:
            kind = _classify_browser_error(error)
            if kind is None or (kind[1] != 'high' and not everything) or error.startswith('console.error'):
                continue
            # A page check fails on the page's own error status; another file the page asked for, like a missing site icon,
            # fails it only with a server error
            if everything and kind[1] != 'high' and error.startswith('HTTP ') and urlsplit(error.split(' ', 2)[-1]).path != urlsplit(page_url).path:
                continue
            host = urlsplit(error.split(' ', 2)[-1]).hostname if error.startswith('HTTP ') else site
            if host and (host == site or host.endswith('.' + site)) and error not in found:
                found.append(error)
    return found


def _took_write(observation: dict[str, Any]) -> bool:
    return any(call.rsplit(' ', 1)[-1].startswith('2') for call in observation['calls'])


REVIEW_NOTE = ' (expected only from what the LLM inferred or saw once: review, not a bug)'


def judge(case: TestCase, runs: list[dict[str, Any]], before: Any, after: Any, extra: dict[str, Any]) -> tuple[str, str]:
    """(status, what actually happened) for one case, from the observations its flows left, in order, the page just before and
    just after its last flow, and what the runner checked itself (endpoint answers, a reload)."""
    if len(runs) < len(case.flows):
        return NOT_RUN, f'{len(runs)} of {len(case.flows)} steps could be run'
    setup, last = runs[:-1], runs[-1]
    failed_setup = next((o for o in setup if o['verdict'] != 'worked'), None)
    if failed_setup is not None and 'repeat_answers' not in case.oracle:
        return BLOCKED, f"setup step did not work: {failed_setup['goal'][:80]} ({'; '.join(failed_setup['reply'][:1]) or failed_setup['verdict']})"
    status, actual = _against_oracle(case, runs, last, before, after, extra)
    if status == FAILED and case.weight == REVIEW:
        return INCONCLUSIVE, f'{actual}{REVIEW_NOTE}'
    return status, actual


def _unchanged(before: Any, after: Any) -> bool:
    return before is not None and after is not None and all(getattr(before, k) == getattr(after, k) for k in ('url', 'text', 'items'))


def _against_oracle(case: TestCase, runs: list[dict[str, Any]], last: dict[str, Any], before: Any, after: Any, extra: dict[str, Any]) -> tuple[str, str]:
    said = '; '.join(last['reply'][:2]) or 'nothing'
    oracle = case.oracle
    if 'resend_without' in oracle:
        if last['verdict'] != 'worked':
            return BLOCKED, f'the form itself did not work, so it sent no request to send again: {said}'
        resent = extra.get('resent') or {}
        status, request = resent.get('status'), oracle['resend_without']['request']
        if status is None:
            return INCONCLUSIVE, resent.get('why') or f'{request} was sent again but not answered'
        if status == 0:
            return INCONCLUSIVE, f'{request} answered with a redirect, which could be to a success page or to the form again'
        key = resent['key']
        if status == 409:
            # "Already taken" about the very field left empty: a record with it empty exists, so the server took one before.
            # About another field, it says nothing of this one
            if re.search(rf'\b{re.escape(key)}', resent.get('answer') or '', re.IGNORECASE):
                return FAILED, f"the server took {key} empty before: 409 to {request} with {key} empty says one exists ({(resent.get('answer') or '')[:80]})"
            return INCONCLUSIVE, f'409 to {request} with {key} empty: refused as a duplicate of something else, not for the empty field'
        if 400 <= status < 500:
            return PASSED, f"refused: {status} to {request} with {key} empty"
        return FAILED, f"the server {'broke' if status >= 500 else 'accepted it'}: {status} to {request} with {key} empty"
    if 'resend_signed_out' in oracle:
        if last['verdict'] != 'worked':
            return BLOCKED, f'the form itself did not work, so it sent no request to send again: {said}'
        resent = extra.get('resent') or {}
        status, request = resent.get('status'), oracle['resend_signed_out']['request']
        if status is None:
            return INCONCLUSIVE, resent.get('why') or f'{request} was sent again but not answered'
        if status == 0:
            return PASSED, f'refused: {request} with no session answered with a redirect, as to sign in'
        if 400 <= status < 500:
            return PASSED, f'refused: {status} to {request} with no session'
        return FAILED, f"the server {'broke' if status >= 500 else 'accepted it'}: {status} to {request} with no session, as from a visitor who never signed in"
    if 'counts' in oracle:
        if last['verdict'] != 'worked':
            return BLOCKED, f'the form did not add a record, so there is nothing to count: {said}'
        before, after = extra.get('count_before'), extra.get('count_after')
        what = f"the {oracle['counts']['total']} at {oracle['counts']['endpoint']}" if oracle['counts']['total'] else f"the records at {oracle['counts']['endpoint']}"
        if before is None or after is None:
            return INCONCLUSIVE, f'{what} could not be read before and after'
        if after == before + 1:
            return PASSED, f'{what} went from {before} to {after}'
        return FAILED, f'it said it added one ({said}), but {what} went from {before} to {after}'
    if oracle.get('answers'):
        answered = [c.rsplit(' ', 1) for c in last['calls']]
        broke = [f'{call} {status}' for call, status in answered if status.startswith('5')]
        if broke:
            return FAILED, f"a server error: {'; '.join(broke[:2])} ({said})"
        return (PASSED, f"answered {', '.join(s for _, s in answered)}: {said}") if answered else (INCONCLUSIVE, f'nothing was sent: {said}')
    if oracle.get('reads_back'):
        if last['verdict'] != 'worked':
            return FAILED, f"{last['verdict'].replace('_', ' ')}: {said}"
        values = [str(v) for v in last['typed'].values() if len(str(v)) >= MIN_SHOWN and v != HIDDEN]
        # A value typed before, like a name planned the same each time, may show for a record made then: only a new one proves this
        values = [v for v in values if v not in extra.get('typed_before', set())] or values
        if not values:
            return INCONCLUSIVE, 'it worked, but nothing distinctive was typed to look for'
        for url, text in (extra.get('read_back') or {}).items():
            shown = [v for v in values if v.lower() in text.lower()]
            if shown:
                return PASSED, f'it worked, and {shown[0][:40]} shows on {page_type_of(url)}'
        return FAILED, f"it said it worked ({said}), but none of {', '.join(v[:30] for v in values)} shows on {', '.join(page_type_of(u) for u in oracle['reads_back'])}"
    if oracle.get('last_worked'):
        if last['verdict'] != 'worked':
            return FAILED, f"{last['verdict'].replace('_', ' ')}: {said}"
        if oracle.get('echoes'):
            # Its answer repeated what was entered before; an answer that leaves it out now dropped it, like "Booked for " with no day
            values = [str(v) for v in last['typed'].values() if len(str(v)) >= ECHO_LENGTH and v != HIDDEN]
            if values and not echoed(last):
                answer = '; '.join(r for r in last['reply'] if not r.startswith('The server answered'))[:120] or 'nothing'
                return FAILED, f"it said it worked, but its answer ({answer}) leaves out what was entered: {', '.join(v[:30] for v in values)}"
        reloaded = extra.get('reloaded_items')
        if oracle.get('order_kept') and reloaded is not None and reloaded != after.items:
            return FAILED, f"it said it worked ({said}), but after a reload the list is back in another order: {' | '.join(reloaded[:3])}"[:300]
        if said == 'nothing' and not last['calls'] and _unchanged(before, after) and not (extra.get('already_shown') or extra.get('switched_off')):
            # Called working while learning, but now no answer, no request and the page the same: nothing shows it did anything
            return INCONCLUSIVE, 'nothing shows it did anything: no answer, no request, and the page did not change'
        return PASSED, f'it worked: {said}'
    if oracle.get('refused'):
        accepted = last['tone'] == 'success' or (last['tone'] != 'error' and (_took_write(last) or (last['went_to'] and last['went_to'] != last['page'])))
        # The site refused this before and takes it now: a regression, whatever the runner made of the reply. Without that
        # history, a check the runner couldn't judge, like a wrong password where accounts are made, is no evidence
        # The server taking it now (2xx, nothing refused) outranks how its page reads: "Uploaded not-allowed.exe" read as an
        # error because the upload was meant to be refused is still the server taking it
        took = _took_write(last) and not any(call.rsplit(' ', 1)[-1][:1] in '45' for call in last['calls'])
        if oracle.get('refused_before') and (accepted or took):
            return FAILED, f'the site accepted what it refused before: {said}'
        if last['verdict'] == 'unclear':
            return INCONCLUSIVE, f'the check could not be judged: {said}'
        if accepted:
            return FAILED, f'the site accepted it: {said}'
        # Nothing said, nothing sent, nowhere gone: the site may refuse silently or the click did nothing, which is no evidence
        return (PASSED, f'refused: {said}') if last['tone'] == 'error' or last['reply'] else (INCONCLUSIVE, 'the site showed nothing either way')
    if 'shows_values_of' in oracle:
        maker = next((o for o in runs if o['flow'] == oracle['shows_values_of']), None)
        values = [str(v) for v in (maker or {}).get('typed', {}).values() if len(str(v)) >= MIN_SHOWN and v != HIDDEN]
        if not values:
            return INCONCLUSIVE, 'nothing distinctive was typed to look for'
        shown = [v for v in values if v.lower() in after.text.lower()]
        return (PASSED, f'it shows {shown[0][:40]}') if shown else (FAILED, f"none of {', '.join(v[:30] for v in values) or 'its values'} is shown")
    if 'endpoint' in oracle:
        answers = extra.get('endpoint_calls') or []
        if not answers:
            return FAILED, f"{oracle['endpoint']} was not called"
        status, keys = answers[-1]
        if status is None:
            return INCONCLUSIVE, f"{oracle['endpoint']} was called but its answer never arrived"
        # Fields are compared only on a success: an error's answer is about the error, as when the shape was learned
        missing = missing_paths(oracle['keys'], keys) if keys is not None and str(status).startswith('2') else []
        if str(status) not in oracle['statuses']:
            return FAILED, f'answered {status}, where it answered {", ".join(oracle["statuses"])} before'
        return (FAILED, f"answered {status} without {', '.join(missing)}") if missing else (PASSED, f'answered {status} with the same fields')
    if extra.get('already_shown') and (oracle.get('list_changes') or oracle.get('content_changes')):
        return INCONCLUSIVE, f"{extra['already_shown']} was already shown, so nothing should change"
    if extra.get('switched_off') and (oracle.get('list_changes') or oracle.get('content_changes')):
        return INCONCLUSIVE, f"{extra['switched_off']} was switched off, so nothing should change"
    if any(oracle.get(k) for k in ('list_changes', 'list_ordered')) and max(len(before.items), len(after.items)) < MIN_LIST:
        return INCONCLUSIVE, 'no list on the page to judge'
    if oracle.get('list_changes'):
        if len(before.items) < MIN_LIST:  # an empty list that fills is the page loading, not the next page or a filter
            return INCONCLUSIVE, f'there was no list before the step ({len(before.items)} items), so no change to judge'
        return (PASSED, f'the list changed ({len(before.items)} -> {len(after.items)} items)') if before.items != after.items else (FAILED, 'the list did not change')
    if oracle.get('content_changes'):
        return (PASSED, 'what the page shows changed') if before.text != after.text else (FAILED, 'the page shows the same as before')
    if oracle.get('list_ordered'):
        if after.items == before.items:
            return INCONCLUSIVE, 'the list kept its order: it may already be sorted that way'
        column = _ordered_column(after.items)
        if sorted(after.items) != sorted(before.items):
            # A site that sorts on its server shows a new first page: the items differ, but they must still come in order
            if len(after.items) < MIN_LIST:
                return INCONCLUSIVE, 'too few items after sorting to judge their order'
            return (PASSED, f'a new set of items, in order by {column}') if column else (INCONCLUSIVE, 'a new set of items, in no order this agent can read')
        return (PASSED, f'reordered, in order by {column}') if column else (FAILED, 'reordered, but no field of the items is in order')
    if oracle.get('reload_keeps'):
        lost = extra.get('reload_lost')
        return (PASSED, 'it survives a reload') if not lost else (FAILED, f"a reload lost {', '.join(sorted(lost))}")
    if 'repeat_answers' in oracle:
        expected = str(oracle['repeat_answers']).lower()
        if not last['reply'] and expected in after.text.lower():
            # The first answer is still on screen and nothing new came: a second one, the same, can't be told apart from it
            return INCONCLUSIVE, f'the first answer was still shown, so the second could not be told apart: {oracle["repeat_answers"]}'
        return (PASSED, f'the second time: {said}') if expected in said.lower() else (FAILED, f'the second time: {said}')
    return NOT_RUN, f'no check for {oracle}'


def _ordered_column(items: list[str]) -> str:
    """Which field the items are in order by, if any: the n-th number in each, like seats left at the end of a row, or the
    text. A sort can order by any column, so the first number, often a date or a time, isn't enough to judge it."""
    numbers = [[float(n.replace(',', '.')) for n in re.findall(r'\d+(?:[.,]\d+)?', item)] for item in items]
    for position in range(min((len(n) for n in numbers), default=0)):
        column = [n[position] for n in numbers]
        if len(set(column)) > 1 and in_order(column):
            return f'number {position + 1} of each item'
    # Counted from the end too: a name with a number in it, like "Drill 20V", shifts the price along by one
    for position in range(1, min((len(n) for n in numbers), default=0) + 1):
        column = [n[-position] for n in numbers]
        if len(set(column)) > 1 and in_order(column):
            return 'the last number of each item' if position == 1 else f'number {position} from the end of each item'
    return 'their text' if in_order([item.lower() for item in items]) else ''


def emptied(body: str, sent_as: str, value: str, fresh: str) -> tuple[str, str] | None:
    """(the request body with the field that held value emptied, that field's name), or None when no field held it. Every
    other email is made new, user+fresh@host, so a site refusing it as already taken can't pass for one refusing the empty field.
    A JSON body or a form's, as the content type says."""
    # ponytail: other unique values (a username) still repeat, so such a site refuses as a duplicate and the case passes unearned
    renew = lambda v: re.sub(r'^([^@\s+]+)(\+[^@]*)?@', rf'\1+{fresh}@', v) if isinstance(v, str) and re.fullmatch(r'[^@\s]+@[^@\s]+', v) else v
    if 'json' in sent_as.lower():
        try:
            fields = json.loads(body)
        except ValueError:
            return None
        key = next((k for k, v in fields.items() if str(v) == value), None) if isinstance(fields, dict) else None
        return (json.dumps({k: '' if k == key else renew(v) for k, v in fields.items()}), key) if key is not None else None
    pairs = parse_qsl(body, keep_blank_values=True)
    key = next((k for k, v in pairs if v == value), None)
    return (urlencode([(k, '' if k == key else renew(v)) for k, v in pairs]), key) if key is not None else None


def _waits_for_typed(plan: dict[str, Any]) -> bool:
    return any(s.get('value') == TYPED for s in plan['steps'])


def _add_plan(memory: Any, plan: dict[str, Any], steps: list[dict[str, Any]]) -> str:
    """A designed flow, added to the test run's memory as any learned flow is. Gives its id."""
    memory.add_flow(plan['url'], plan['goal'], 3, steps, 'designed', plan['expect'], plan['intent'], plan['outcome'])
    return flow_id_of(plan['url'], steps)


def _steps(memory: Any, runs: list[dict[str, Any]]) -> list[str]:
    """What was done, for a person to repeat: each flow with the values typed, passwords hidden."""
    def shown(field: str, value: str) -> str:
        node = memory.node(field) or {}
        hidden = (node.get('props') or {}).get('type') == 'password'
        return f"{node.get('name') or field.split(':')[-1]} = {'(the test account password)' if hidden else value}"
    return [f"{o['goal']}" + (f" (typed {'; '.join(shown(f, v) for f, v in o['typed'].items())})" if o['typed'] else '') for o in runs]


async def run_case(case: TestCase, memory: Any, url: str, browser_factory: Any, out_dir: Path | None = None, session: int = 0,
                   attempt: int = 1, seconds: float = CASE_SECONDS) -> CaseResult:
    """A case whose expected result was seen only once, like a flow that worked once while learning, and that fails, runs again
    in a fresh browser: failing both times now, against once working, is a failure to report, no longer a guess to review."""
    done = await _run_case_once(case, memory, url, browser_factory, out_dir, session, attempt, seconds)
    # Only what was seen working: an expectation the LLM inferred, like a page needing sign-in, stays for review however often
    if done.status != INCONCLUSIVE or not done.actual.endswith(REVIEW_NOTE) or attempt != 1 or not case.oracle.get('last_worked') or case.oracle.get('never_worked'):
        return done
    again = await _run_case_once(case, memory, url, browser_factory, out_dir, session, attempt, seconds)
    if again.status == INCONCLUSIVE and again.actual.endswith(REVIEW_NOTE):
        again.status = FAILED
        again.actual = f"{again.actual.removesuffix(REVIEW_NOTE)} (twice now, where it worked once before)"
    return again


async def _run_case_once(case: TestCase, memory: Any, url: str, browser_factory: Any, out_dir: Path | None, session: int,
                         attempt: int, seconds: float) -> CaseResult:
    """One case in a browser of its own, within a time limit. browser_factory() gives (agent, browser, close) on the test run's
    memory. A browser that won't start is the environment, so the case is blocked; running out of time leaves it not run."""
    began = time.monotonic()
    result = lambda status, actual: CaseResult(case_id=case.id, title=case.title, kind=case.kind, weight=case.weight, status=status, expected=case.expected,
                                               expected_from=case.evidence, actual=actual, seconds=round(time.monotonic() - began, 1), session=session, attempt=attempt)
    for tries_left in (1, 0):  # a browser that fails to connect at start often starts on a second try
        try:
            agent, browser, close = await asyncio.wait_for(browser_factory(), timeout=BROWSER_START_SECONDS)
            break
        except Exception as e:  # the environment, not the site
            if not tries_left:
                return result(BLOCKED, f'the browser did not start, twice: {type(e).__name__}: {str(e)[:150]}')
    site = urlsplit(url).hostname or ''
    try:
        if not case.flows:
            return await asyncio.wait_for(_check_page(case, agent, browser, close, memory, site, out_dir, result), timeout=seconds)
        return await asyncio.wait_for(_run(case, memory, agent, browser, close, out_dir, result, site), timeout=seconds)
    except TimeoutError:  # the case's own finally has closed its browser
        return result(NOT_RUN, f'stopped after {int(seconds)} seconds')
    except Exception as e:  # the tool broke, not the site: this case is not run, and the others still are
        return result(NOT_RUN, f'the test tool failed: {type(e).__name__}: {str(e)[:150]}')


def _shown_for(memory: Any, url: str) -> set[str]:
    """The pages opening this address may show: its own, or the one the learning agent saw it lead to, like a module's address
    showing the module's first screen."""
    node = (memory.node(f'page:{page_type_of(url)}') if memory is not None else None) or {}
    return {page_type_of(url), *filter(None, [(node.get('props') or {}).get('redirects_to')])}


async def _signed_in_for(url: str, agent: Any, browser: Any, memory: Any) -> str:
    """A page behind a login sends a fresh browser to the sign-in page: there it signs in the way the learning agent did, and
    the page is opened again. Gives the page the browser is on in the end."""
    await browser.open_url(url)
    landed = page_type_of(await browser.current_url())
    if landed not in _shown_for(memory, url) and (flow := sign_in_flow(memory, landed)) is not None:
        await agent.run_flows([flow.id])
        await browser.open_url(url)
        landed = page_type_of(await browser.current_url())
    return landed


def count_of(answer: Any, wanted: dict[str, str]) -> int | None:
    """The count a GET answer states, or the records it lists: wanted holds the keys ('' for a bare list)."""
    if wanted['total']:
        value = answer.get(wanted['total']) if isinstance(answer, dict) else None
        return value if isinstance(value, int) and not isinstance(value, bool) else None
    items = answer.get(wanted['items']) if wanted['items'] and isinstance(answer, dict) else answer
    return len(items) if isinstance(items, list) else None


def _sign_in_first(case: TestCase, memory: Any) -> str:
    """The sign-in to run before a case one of whose flows the site refused for want of a session (401, 403), where the page
    itself never asks: an app that only answers its API to a signed-in user. Not for a case meant to start signed out, nor one
    that signs in itself. A form that makes accounts is never taken for signing in."""
    if case.fresh_session:
        return ''
    flows = memory.flows()
    ways = [f for page in dict.fromkeys(f.page for f in flows) if (f := sign_in_flow(memory, page)) is not None
            and not memory.test_data.creates_accounts(str(f.steps[-1].get('component') or ''))]
    page_of = {f.id: f.page for f in flows}
    if not ways or any(page_of.get(f) in {w.page for w in ways} for f in case.flows):
        return ''
    # The learned need, or the refusal itself: test runs revise what a flow needs, so a run that failed for another reason may
    # have dropped it, but a 401 seen stays seen
    # A designed check never ran while learning: the flows that use the same button speak for it
    button = {f.id: str(f.steps[-1].get('component') or '') for f in flows if f.steps}
    related = {f for f in button if button[f] and button[f] in {button.get(c) for c in case.flows}} | set(case.flows)
    runs = [o for f in related for o in memory.observations._rows('AND flow = ?', (f,))]
    refused = any(c.endswith((' 401', ' 403')) for o in runs for c in o['calls'])
    # Or it was only ever done signed in, as when the agent signed in before it first tried: run as it was seen to work
    worked = [o for o in runs if o['verdict'] == 'worked']
    only_signed_in = bool(worked) and all(SIGNED_IN in o['facts_before'] for o in worked)
    return ways[0].id if refused or only_signed_in or any(SIGNED_IN in memory.state.of(f).requires for f in related) else ''


def repeated_items(items: list[str]) -> list[str]:
    """Numbered rows of a list that appear twice, like "Post 7" after scrolling: a feed or a pager that loaded a page again.
    Only rows with a number count, as rows like "Reply" or a product sold in two sizes repeat by design."""
    if len(items) < MIN_LIST:
        return []
    seen, twice = set(), []
    for item in items:
        key = ' '.join(item.split()).lower()
        if len(key) >= 5 and re.search(r'\d', key) and key in seen and key not in twice:
            twice.append(key)
        seen.add(key)
    return twice


async def _check_page(case: TestCase, agent: Any, browser: Any, close: Any, memory: Any, site: str, out_dir: Path | None, result: Any) -> CaseResult:
    """A page case: open the page, signing in first if it needs it, and read what went wrong loading it."""
    shot = ''
    try:
        landed = await _signed_in_for(case.url, agent, browser, memory)
        await browser.settle()
        if hasattr(browser, 'load_whole_page'):
            await browser.load_whole_page()  # scrolled through, as a person looks at all of it: a feed loads its next pages
        page = await browser.read_page()
        broken = site_errors([page], site, everything=True, page_url=case.url)
        arrived = landed in _shown_for(memory, case.url)
        if (broken or not arrived) and out_dir is not None:
            shot = await _screenshot(browser, out_dir / 'screenshots' / f'{case.id}.png')
    finally:
        await close()
    if not arrived and not broken:  # sent elsewhere, as to a sign-in page: it was not seen, so not passed
        done = result(BLOCKED, f'it sent the browser to {landed} instead, even after signing in where a way to was known')
    elif any(e.startswith('HTTP 405 ') and page_type_of(urlsplit(e.split()[2]).path) == page_type_of(urlsplit(case.url).path) for e in broken):
        # 405 Method Not Allowed to opening the address itself: the server says it only takes a form's data, so it is no page
        done = result(INCONCLUSIVE, 'the address only takes what a form sends (405 to opening it), so it is no page to load on its own')
    elif repeated := repeated_items(page.items):
        done = result(FAILED, f"its list shows the same item more than once, as a feed that loads a page twice does: {'; '.join(repeated[:2])}")
    else:
        done = result(FAILED if broken else PASSED, f"it did not load cleanly: {'; '.join(broken[:3])}" if broken else 'it loads cleanly')
    done.steps, done.console, done.screenshot = [f'Open {case.url}'], page.errors[:10], shot
    done.check_status, done.site_errors = done.status, broken
    return done


async def _run(case: TestCase, memory: Any, agent: Any, browser: Any, close: Any, out_dir: Path | None, result: Any, site: str = '') -> CaseResult:
    start = memory.db.execute('SELECT COALESCE(MAX(id), 0) FROM observations WHERE website = ?', (memory.website,)).fetchone()[0]
    extra: dict[str, Any] = {}
    shot = ''
    flows = list(case.flows)
    for plan in case.plans:  # designed flows join the test run's memory, never the learning agent's
        if not _waits_for_typed(plan):
            _add_plan(memory, plan, plan['steps'])
    try:
        first = next((f for f in memory.flows() if f.id == flows[0]), None)
        if first is not None:
            await _signed_in_for(first.url, agent, browser, memory)  # a case behind a login starts signed in
        if way := _sign_in_first(case, memory):
            flows.insert(0, way)
        await agent.run_flows(flows[:-1])  # opens the start page, then runs what the case depends on
        pending = next((p for p in case.plans if p['id'] == flows[-1] and _waits_for_typed(p)), None)
        if pending is not None:
            # A value only known now, like the name the record before was made with: the longest typed is the most distinctive
            typed = [str(v) for o in memory.observations._rows('AND id > ?', (start,)) for v in o['typed'].values() if v != HIDDEN]
            value = max(typed, key=len, default='')
            steps = [{**s, 'value': value if s.get('value') == TYPED else s.get('value', '')} for s in pending['steps']]
            flows[-1] = _add_plan(memory, pending, steps)
        # "Before" is the page the last flow runs on, so a list is compared with itself and not with the start page
        last = next((f for f in memory.flows() if f.id == flows[-1]), None)
        if last is not None and page_type_of(await browser.current_url()) != last.page:
            await browser.open_url(last.url)
        await browser.settle()  # a page that fills its list after loading would otherwise be read empty
        before = await browser.read_page()
        # Clicking the tab already open or the page already shown rightly changes nothing: which one it is is seen now, not learned
        only = last.steps[0] if last is not None and len(last.steps) == 1 else {}
        clicked = str(only.get('name') or '').strip().lower()
        if clicked and any(str(w.get('current') or '').strip().lower() == clicked for w in before.widgets if w.get('kind') in ('tabs', 'pagination')):
            extra['already_shown'] = only.get('name')
        # A control switched off now, like "Previous" on the first page, rightly changes nothing
        target = next((c for c in before.controls if clicked and component_id(c) == only.get('component')), None)
        state = await browser.control_state(target) if target is not None else None
        if state and not state['enabled']:
            extra['switched_off'] = only.get('name')
        if 'counts' in case.oracle:
            extra['count_before'] = count_of(await browser.read_json(case.oracle['counts']['endpoint'].split(' ', 1)[1]), case.oracle['counts'])
        seen_calls = {c.get('id') for c in browser.signals()['network']}  # by id: the browser keeps only its last 100 calls, so positions shift
        await agent.run_flows(flows[-1:], open_start=False)
        after = await browser.read_page()
        if 'counts' in case.oracle:
            extra['count_after'] = count_of(await browser.read_json(case.oracle['counts']['endpoint'].split(' ', 1)[1]), case.oracle['counts'])
        if case.oracle.get('reads_back'):
            extra['typed_before'] = {str(v) for o in memory.observations._rows('AND id <= ?', (start,)) for v in o['typed'].values()}
            extra['read_back'] = {}
            for url in case.oracle['reads_back']:  # where the result should show, read in the same session
                await browser.open_url(url)
                await browser.settle()
                extra['read_back'][url] = (await browser.read_page()).text
        # A site that fetches the next page or a sorted list after the click shows it a moment later: a list unchanged at first
        # is read again for a few seconds before "it did not change" is believed
        if any(case.oracle.get(k) for k in ('list_changes', 'list_ordered')):
            for _ in range(LIST_WAIT_READS):
                if after.items != before.items:
                    break
                await asyncio.sleep(LIST_WAIT_SECONDS)
                after = await browser.read_page()
        if 'endpoint' in case.oracle:
            method, route = case.oracle['endpoint'].split(' ', 1)
            matching = [c for c in browser.signals()['network'] if c.get('id') not in seen_calls and c.get('method') == method
                        and page_type_of(urlsplit(str(c.get('url'))).path) == route]
            for _ in range(25):  # an answer may still be on its way: up to 5 seconds
                if all(c.get('status') is not None for c in matching):
                    break
                await asyncio.sleep(0.2)
            extra['endpoint_calls'] = []
            for call in matching:
                body = await browser.response_body(call)
                extra['endpoint_calls'].append((call.get('status'), key_paths(body) if isinstance(body, dict) else None))
        if 'resend_without' in case.oracle:
            extra['resent'] = await _resend_without(case.oracle['resend_without'], browser, seen_calls,
                                                    memory.observations._rows('AND id > ?', (start,)))
        if 'resend_signed_out' in case.oracle:
            request = case.oracle['resend_signed_out']['request']
            call = _sent(request, browser, seen_calls)
            if call is None:
                extra['resent'] = {'why': f'the form did not send {request} with a body'}
            else:
                status, answer = await browser.send_again(call, call['body'], signed_out=True)
                extra['resent'] = {'status': status, 'answer': answer}
        if case.oracle.get('order_kept') and len(after.items) >= MIN_LIST:
            await browser.open_url(after.url)
            await browser.settle()
            extra['reloaded_items'] = (await browser.read_page()).items
        if case.oracle.get('reload_keeps'):
            kept = {f for f in facts_from_storage(await browser.storage_state() or {}) if f.startswith(('cookie:', 'local:', 'session:'))}
            await browser.open_url(after.url)
            extra['reload_lost'] = kept - facts_from_storage(await browser.storage_state() or {})
        runs = memory.observations._rows('AND id > ?', (start,))
        status, actual = judge(case, runs, before, after, extra)
        # A control that worked before and now lies under something no way out closes, like a see-through layer, is one a person
        # can't press either: the site's fault, named by what covers it
        ran = next((f for f in memory.flows() if f.id == flows[-1]), None)
        if ran is not None and ran.last_run == memory.run and ran.last_result.startswith(f'not used: {CONTROL_COVERED}'):
            status, actual = FAILED, f"a person can't use it: {ran.last_result.removeprefix('not used: ')}"[:300]
        # Whatever the case expected, a server error or a JavaScript error on the site while it ran is a fault of the site
        check_status = status
        broken = site_errors([before, after], site) if status not in (BLOCKED, NOT_RUN) else []
        if broken:
            status, actual = FAILED, f"the site broke: {'; '.join(broken[:2])} | {actual}"
        if status != PASSED and out_dir is not None:
            shot = await _screenshot(browser, out_dir / 'screenshots' / f'{case.id}.png')
    finally:
        await close()
    done = result(status, actual)
    done.check_status, done.site_errors = check_status, broken
    done.steps, done.observations = _steps(memory, runs), [o['id'] for o in runs]
    done.network, done.console, done.screenshot = [c for o in runs for c in o['calls']][:10], after.errors[:10], shot
    return done


def _sent(request: str, browser: Any, seen_calls: set[Any]) -> dict[str, Any] | None:
    """The newest call with a body the last flow made to this request ("POST /api/x")."""
    method, route = request.split(' ', 1)
    return next((c for c in reversed(browser.signals()['network']) if c.get('id') not in seen_calls and c.get('method') == method and c.get('body')
                 and page_type_of(urlsplit(str(c.get('url'))).path) == route), None)


async def _resend_without(wanted: dict[str, str], browser: Any, seen_calls: set[Any], runs: list[dict[str, Any]]) -> dict[str, Any]:
    """The last flow's request, sent again with one field empty: {'status', 'key'} or {'why'} it could not be."""
    call = _sent(wanted['request'], browser, seen_calls)
    value = str((runs[-1]['typed'] if runs else {}).get(wanted['field'], ''))
    if call is None:
        return {'why': f"the form did not send {wanted['request']} with a body"}
    changed = emptied(call['body'], call.get('sent_as') or '', value, secrets.token_hex(4)) if value else None
    if changed is None:
        return {'why': 'the value typed in the field was not found in the request'}
    status, answer = await browser.send_again(call, changed[0])
    return {'status': status, 'key': changed[1], 'answer': answer}


async def _screenshot(browser: Any, path: Path) -> str:
    try:
        shot = await browser.screenshot()
        if shot:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(base64.b64decode(shot) if isinstance(shot, str) else shot)
            return str(path)
    except Exception:
        pass  # a missing picture never costs the result
    return ''


def copy_memory(site_dir: Path, run_dir: Path) -> Path:
    """The test run's own copy of what the learning agent knows: testing adds to it, never to the original."""
    target = run_dir / 'memory'
    target.mkdir(parents=True, exist_ok=True)
    for name in ('site_memory.db', 'made_up_password.txt'):
        if (site_dir / name).exists():
            shutil.copy2(site_dir / name, target / name)
    return target


def browser_factory(url: str, memory: Any, site_dir: Path, run_dir: Path, headless: bool = False, allow_forms: bool = True, profile: Any = None,
                    keep_session: bool = False, ask_before_risky: int = 0, keyboard_only: bool = False, passwords: bool = True) -> Any:
    """What run_case() calls for each case: a browser of its own, with the learning agent's safety gate and runner on the test
    run's memory. Forms only where the caller allows them, as for the learning agent; passwords (so accounts) only with passwords."""
    from qa_agents.drivers.web import start_web_driver
    from qa_agents.exploration.safety import DomainPolicyConfig, ExplorationSafetyGate
    from qa_agents.learning_agent.approvals import Approvals
    from qa_agents.learning_agent.learning_agent import LearningAgent
    from qa_agents.learning_agent.llm_advisor import LlmAdvisor
    from qa_agents.learning_agent.made_up_password import made_up_password_for
    from qa_agents.learning_agent.run import session_file
    from qa_agents.llm.inference import local_llm
    from qa_agents.llm.vision import vision_from_env

    parts = urlsplit(url)
    llm = local_llm(max_tokens=2048)

    async def start() -> tuple[Any, Any, Any]:
        gate = ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=[parts.hostname or ''], allow_custom_ports=parts.port is not None,
                                                        defer_ambiguous_submissions=not allow_forms, allow_credentials=passwords or bool(profile and profile.credentials)))
        browser = await start_web_driver(url, gate, headless=headless, files_dir=run_dir / 'agent_files', downloads_path=run_dir / 'agent_files' / 'downloads',
                                         storage_state=session_file(site_dir) if keep_session else None, allow_forms=allow_forms,
                                         approvals=Approvals(site_dir, wait_seconds=ask_before_risky) if ask_before_risky else None, vision=vision_from_env(),
                                         keyboard_only=keyboard_only)
        agent = LearningAgent(browser, memory, LlmAdvisor(llm, memory, browser.capabilities().actions, has_login=True), url, profile,
                              test_password=made_up_password_for(site_dir))
        return agent, browser, browser.close
    return start
