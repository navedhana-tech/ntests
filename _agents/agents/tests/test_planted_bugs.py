"""The chain site's planted bugs break what each kind of functional case checks, and nothing while they're off."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

from browser_use.learning_agent.tests.sector_sites import ChainSite, RunningSite


def _call(url, path, fields=None, cookie=''):
    request = urllib.request.Request(url + path, urllib.parse.urlencode(fields).encode() if fields is not None else None, {'Cookie': cookie})
    try:
        with urllib.request.urlopen(request) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def test_each_planted_bug_breaks_its_part_and_only_when_planted():
    chain = ChainSite()
    site = RunningSite(chain)
    url = site.start().rstrip('/')
    try:
        me = {'email': 'me@example.com', 'password': 'Long-enough-1'}
        _call(url, '/api/register', me)
        clean = {'book': _call(url, '/api/bookings', {'workshop': 'Joinery'})[0], 'no_email': _call(url, '/api/register', {'password': 'Long-enough-1'})[0],
                 'login': json.loads(_call(url, '/api/login', me)[1]), 'page2': _call(url, '/workshops/2')[1], 'help': _call(url, '/help')[0],
                 'reset': _call(url, '/api/reset', {'email': 'me@example.com'})[0], 'script': 'showOpeningHours' in _call(url, '/workshops')[1]}
        assert clean['book'] == 401 and clean['no_email'] == 422 and 'user' in clean['login'] and 'Glazing' in clean['page2']
        assert clean['help'] == 200 and clean['reset'] == 200 and not clean['script']
        chain.bugs = set(ChainSite.BUGS)
        _call(url, '/api/register', {**me, 'email': 'you@example.com'})
        assert _call(url, '/api/bookings', {'workshop': 'Joinery'})[0] == 201, 'booked without signing in'
        assert _call(url, '/api/register', {'password': 'Long-enough-1'})[0] == 201, 'no email taken'
        assert 'user' not in json.loads(_call(url, '/api/login', {**me, 'email': 'you@example.com'})[1])
        assert 'Glazing' not in _call(url, '/workshops/2')[1] and 'Woodworking basics' in _call(url, '/workshops/2')[1]
        assert _call(url, '/help')[0] == 404 and _call(url, '/api/reset', {'email': 'you@example.com'})[0] == 500
        assert 'showOpeningHours' in _call(url, '/workshops')[1]
    finally:
        site.stop()
