"""Every planted bug must really happen with the bug on and not with it off, or the score means nothing."""

from __future__ import annotations

import re
import time

import pytest
import requests

from browser_use.exploration.tests.bug_site import BUGS, PASSWORD, USERNAME, BugSite


def add(s, url, product, qty=1):
    return s.post(url + 'cart/add', data={'product': product, 'qty': qty})


def text_of(html, element_id):
    return re.search(rf'id="{element_id}">([^<]*)<', html).group(1)


def login(s, url):
    s.post(url + 'login', data={'username': USERNAME, 'password': PASSWORD})


def f1(s, u):
    add(s, u, 3)
    return 'Product Charlie' not in s.get(u + 'cart').text


def f2(s, u):
    add(s, u, 1, 2)
    return text_of(s.get(u + 'cart').text, 'items-total') != '$20'


def f3(s, u):
    add(s, u, 1)
    s.post(u + 'cart/remove', data={'product': 1})
    return 'Remove Product Alpha' in s.get(u + 'cart').text


def f4(s, u):
    add(s, u, 1)
    return text_of(s.get(u + 'checkout').text, 'checkout-items') != text_of(s.get(u + 'cart').text, 'items-total')


def f5(s, u):
    return s.post(u + 'api/contact', data={'email': 'a@b.co'}).status_code == 500


def c2(s, u):
    add(s, u, 1)
    s.post(u + 'cart/remove', data={'product': 1})
    return 'Cart: 0' not in s.get(u).text


def n1(s, u):
    return s.post(u + 'api/contact', data={'email': 'not-an-email'}).status_code != 400


def n6(s, u):
    login(s, u)
    s.get(u + 'logout')
    return 'Signed in' in s.get(u + 'account').text


def e1(s, u):
    add(s, u, 1, -2)
    return text_of(s.get(u + 'cart').text, 'items-total').startswith('$-') or 'class="qty">-2' in s.get(u + 'cart').text


def e2(s, u):
    add(s, u, 1, 0)
    return 'class="qty">0' in s.get(u + 'cart').text


def e5(s, u):
    for _ in range(2):
        s.post(u + 'review', data={'product': 1, 'review': 'Nice'})
    return s.get(u + 'product/1').text.count('<li>Nice</li>') == 2


def o4(s, u):
    started = time.time()
    s.get(u + 'deals')
    return time.time() - started > 2


def o6(s, u):
    add(s, u, 6)
    return text_of(s.get(u + 'checkout').text, 'checkout-shipping') != '$0'


PROBES = {
    'F1': f1, 'F2': f2, 'F3': f3, 'F4': f4, 'F5': f5,
    'F6': lambda s, u: 'No products found' in s.get(u + 'search', params={'q': 'Product Golf'}).text,
    'C1': lambda s, u: '$45' in s.get(u + 'product/4').text,
    'C2': c2,
    'C3': lambda s, u: 'class="price"' not in s.get(u + 'product/5').text,
    'C4': lambda s, u: '9 products' in s.get(u + 'catalog').text,
    'N1': n1,
    'N2': lambda s, u: 'Order 1001' in s.get(u + 'account/orders').text,
    'N3': lambda s, u: 'No such user' in s.post(u + 'login', data={'username': 'nobody', 'password': 'x'}).text,
    'N4': lambda s, u: s.get(u + 'product/999').status_code == 500,
    'N5': lambda s, u: 'Account created' in s.post(u + 'register', data={'name': 'a', 'password': 'abc'}).text,
    'N6': n6, 'E1': e1, 'E2': e2,
    'E3': lambda s, u: s.post(u + 'register', data={'name': 'a' * 51, 'password': 'abcdefgh'}).status_code == 500,
    'E4': lambda s, u: s.get(u + 'search', params={'q': "o'clock"}).status_code == 500,
    'E5': e5,
    'E6': lambda s, u: s.get(u + 'catalog', params={'page': 99}).status_code == 500,
    'O1': lambda s, u: s.get(u + 'img/6').status_code == 404,
    'O2': lambda s, u: s.get(u + 'shipping').status_code == 404,
    'O3': lambda s, u: '<script>x</script>' in s.get(u + 'search', params={'q': '<script>x</script>'}).text,
    'O4': o4,
    'O5': lambda s, u: 'aria-label="Open cart"' not in s.get(u).text,
    'O6': o6,
}


def test_every_bug_has_a_probe():
    assert set(PROBES) == {b.id for b in BUGS}


@pytest.mark.parametrize('bug', [b.id for b in BUGS])
def test_bug_happens_only_when_switched_on(bug):
    for bugs, expected in (({bug}, True), (set(), False)):
        site = BugSite(bugs=bugs)
        url = site.start()
        try:
            assert bool(PROBES[bug](requests.Session(), url)) is expected, f'{bug} with bugs={bugs}'
        finally:
            site.stop()


def test_probes_still_hold_with_every_bug_on():
    site = BugSite()
    url = site.start()
    try:
        wrong = [bug for bug, probe in PROBES.items() if not probe(requests.Session(), url)]
    finally:
        site.stop()
    assert not wrong
