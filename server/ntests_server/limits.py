"""A small in-memory limit on guesses, for sign-in and code entry. One server process is enough for year one; with
several processes this moves to the database."""

import time
from collections import defaultdict, deque

from fastapi import HTTPException


class Limiter:
    def __init__(self, attempts: int, seconds: int):
        self.attempts, self.seconds = attempts, seconds
        self.seen: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str) -> None:
        t = time.monotonic()
        if len(self.seen) > 10_000:
            self._sweep(t)
        q = self.seen[key]
        while q and q[0] < t - self.seconds:
            q.popleft()
        if len(q) >= self.attempts:
            raise HTTPException(429, 'Too many tries; wait a few minutes and try again')
        q.append(t)

    def _sweep(self, t: float) -> None:
        """Forgets keys with no recent tries, so a flood of new keys can't grow memory forever."""
        for k in [k for k, q in self.seen.items() if not q or q[-1] < t - self.seconds]:
            del self.seen[k]

    def reset(self, key: str) -> None:
        self.seen.pop(key, None)


sign_in = Limiter(attempts=10, seconds=15 * 60)
user_codes = Limiter(attempts=20, seconds=15 * 60)
