#!/usr/bin/env python
"""
A stand-in agent for developing ntests, speaking docs/AGENT_PROTOCOL.md. It reaches no site: the pages and findings
are made up, so the app's handling of an added agent can be tried without a browser, a model or a network.

    Copy this folder into <ntests data folder>/agents/
    NTESTS_FAKE_DELAY=0.05   faster
"""

import argparse
import json
import os
import time

parser = argparse.ArgumentParser()
parser.add_argument('url')
parser.add_argument('--out', default='.')
parser.add_argument('--level', default='AA')
parser.add_argument('--pages', type=int, default=3)
parser.add_argument('--strict', action='store_true')
args = parser.parse_args()
delay = float(os.environ.get('NTESTS_FAKE_DELAY', '0.4'))


def say(**event):
    print(json.dumps(event), flush=True)
    time.sleep(delay)


pages = ['/', '/checkout', '/account', '/search', '/contact'][: max(1, min(args.pages, 5))]
say(type='note', text=f'Checking {len(pages)} pages of {args.url} against WCAG {args.level}')
for page in pages:
    say(type='page_understood', text=f'{page}: checked headings, labels, contrast and names')
    if page == '/':
        say(type='finding', severity='low', text='Images without alt text', page=page,
            evidence='3 of 12 product images have no alt text', nextStep='Listen to the product list with a screen reader.')
    if page == '/checkout':
        say(type='finding', severity='high', text='Pay button has no accessible name', page=page,
            evidence='<button class="btn-primary"><svg/></button>', nextStep='Tab to the button with a screen reader on.')
    if page == '/account' and args.strict:
        say(type='finding', severity='medium', text='Low contrast in the account menu', page=page,
            evidence='#9a9a9a on #ffffff, ratio 2.8:1; AA needs 4.5:1', nextStep='Check the colours with a contrast checker.')
say(type='done', text=f'Checked {len(pages)} page{"" if len(pages) == 1 else "s"} against WCAG {args.level}')
