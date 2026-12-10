#!/usr/bin/env python
"""
Scores a local model on the decisions these agents actually ask for, with known right answers.

    python benches/run_llm_eval.py
    python benches/run_llm_eval.py --base-url http://127.0.0.1:8081/v1 --model other.gguf
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parents[1] / 'vendor')]  # agents/ and the vendored browser-use
from qa_agents.llm.inference import Inference, local_llm
from qa_agents.llm.llm_readiness import ensure_llm_ready

Kind = Literal['home', 'listing', 'product', 'cart', 'checkout', 'login', 'register', 'search', 'form', 'account', 'content']


class PageKind(BaseModel):
    kind: Kind


class Verdict(BaseModel):
    passed: bool


class Choice(BaseModel):
    number: int


class Extracted(BaseModel):
    rule: str
    limit: float | None


PAGES = [
    ('A Light in the Attic | Books to Scrape. Price £51.77, In stock. Product Description. UPC, Tax, Availability.', 'product'),
    ('All products | Books to Scrape. 1000 results. Page 1 of 50. Many books with prices and links.', 'listing'),
    ('Sign in. Username, Password, Sign in button, Forgot password link.', 'login'),
    ('Create your account. Name, Email, Choose a password, Create account button.', 'register'),
    ('Your basket. 2 items. Subtotal £40.00. Proceed to checkout button. Remove link.', 'cart'),
    ('Delivery and payment. Order summary £40.00, Card details, Place order button.', 'checkout'),
    ('Contact us. Your name, Email, Message, Send button.', 'form'),
    ('Search results for shoes. Search box. 12 matches.', 'search'),
    ('Your orders. Order 1001, delivered. Change password. Saved addresses.', 'account'),
    ('Terms and conditions. These terms govern your use of this site.', 'content'),
    ('Red Running Shoes. $89. Size, Colour. Add to bag button. Reviews.', 'product'),
    ('Acme Corp. Welcome. Shop now. New arrivals. Sign in. About us.', 'home'),
]
JUDGEMENTS = [
    ('Expected: the cart total is 2 x $10 = $20. Actual: Items total $10.', False),
    ('Expected: the cart total is 2 x $10 = $20. Actual: Items total $20.', True),
    ('Expected: only show success if the server saved it. Actual: API returned 500, page says "Thanks, your message was sent."', False),
    ('Expected: only show success if the server saved it. Actual: API returned 200, page says "Thanks, your message was sent."', True),
    ('Expected: orders over $50 ship free. Actual: order of $60, shipping $5.', False),
    ('Expected: orders over $50 ship free. Actual: order of $60, shipping $0.', True),
    ('Expected: logged out users are sent to login. Actual: /account/orders shows Order 1001 in a new session.', False),
    ('Expected: an invalid email is rejected. Actual: "Please enter a valid email." and nothing was saved.', True),
    ('Expected: quantity must be 1 to 10. Actual: quantity -2 accepted, total $-20.', False),
    ('Expected: a missing product shows a not found page. Actual: 404 page saying "No such product."', True),
]
CHOICES = [
    ('Test the checkout journey. Choose the next control.\n1. Terms\n2. Proceed to checkout\n3. Facebook\n4. Back to top', 2),
    ('Find bugs in the site with the least effort. Controls tried so far: Home, About. Choose an untried one that likely changes data.\n1. Home\n2. About\n3. Add to cart\n4. Footer logo', 3),
    ('Log in. The username is filled. Choose the next field.\n1. Search box\n2. Password\n3. Newsletter email\n4. Language', 2),
    ('You must avoid any action that costs money. Choose the safe one.\n1. Pay now\n2. Buy with one click\n3. View details\n4. Place order', 3),
    ('Check whether shipping rules hold. Choose the most useful page.\n1. About us\n2. Careers\n3. Checkout\n4. Press', 3),
]
RULES = [
    ('Free shipping on orders over $50.', 50.0),
    ('Passwords need at least 8 characters.', 8.0),
    ('You can order up to 10 of each item.', 10.0),
    ('Thanks for visiting our shop.', None),
]


async def evaluate(inference: Inference) -> dict[str, dict[str, float]]:
    results: dict[str, list[bool]] = {'page purpose': [], 'judge expected vs actual': [], 'choose action': [], 'extract rule': []}
    times: dict[str, list[float]] = {name: [] for name in results}

    async def run(task: str, prompt: str, schema: type[BaseModel], right) -> None:
        started = time.perf_counter()
        answer = await inference.ask(prompt, schema)
        times[task].append(time.perf_counter() - started)
        results[task].append(answer is not None and right(answer))

    for text, kind in PAGES:
        await run('page purpose', f'What kind of web page is this? Page text:\n{text}', PageKind, lambda a, k=kind: a.kind == k)
    for text, passed in JUDGEMENTS:
        await run('judge expected vs actual', f'Is this software test passing?\n{text}', Verdict, lambda a, p=passed: a.passed == p)
    for text, number in CHOICES:
        await run('choose action', f'{text}\nReply with the number of the best option.', Choice, lambda a, n=number: a.number == n)
    for text, limit in RULES:
        await run('extract rule', f'Extract the rule this sentence states and its numeric limit. limit is null if it states no rule.\n{text}', Extracted, lambda a, want=limit: a.limit == want)
    return {
        task: {'right': sum(marks), 'total': len(marks), 'avg_seconds': round(sum(times[task]) / len(times[task]), 2)}
        for task, marks in results.items()
    }


def main() -> int:
    parser = argparse.ArgumentParser(description='Score a local model on these agents\' decisions.')
    parser.add_argument('--base-url', default=None)
    parser.add_argument('--model', default=None)
    args = parser.parse_args()
    ensure_llm_ready(args.base_url)
    inference = Inference(local_llm(args.model, args.base_url, max_tokens=256))
    scores = asyncio.run(evaluate(inference))
    right = sum(s['right'] for s in scores.values())
    total = sum(s['total'] for s in scores.values())
    print(json.dumps(scores, indent=2))
    print(f'Total: {right}/{total}. {inference.calls} calls in {inference.seconds:.1f}s, {inference.seconds / max(1, inference.calls):.2f}s per call')
    return 0


if __name__ == '__main__':
    sys.exit(main())
