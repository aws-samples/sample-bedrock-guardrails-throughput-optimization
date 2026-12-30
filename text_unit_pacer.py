"""Client-side text-unit pacing for Amazon Bedrock Guardrails.

Keeps each guardrail policy's text units at or below a rate you choose, so a burst of large inputs
can't push the account's quota for that policy into a deficit. Thread-safe. Standard library only.

    pacer = TextUnitPacer({"topic": 45, "content": 180})    # text units per second per policy
    pacer.acquire(text_units_for([text]), policies=("topic", "content"))
    client.apply_guardrail(...)

Set each rate a little under the policy's "text units per second" quota in Service Quotas. The
pacer only sees one process: if several gateway instances share an account and Region, give each
instance its share of the quota.
"""

from __future__ import annotations

import math
import threading
import time

CHARS_PER_TEXT_UNIT = 1000


def text_units_for(blocks: list[str]) -> int:
    """Estimated text units one ApplyGuardrail call uses per policy.

    One block: characters / 1,000 rounded up. A text unit is "up to 1,000 characters" (Amazon
    Bedrock pricing page), and in our December 2026 runs a single block of exactly 1,000,000
    characters used 1,000 units.

    Several blocks: total characters / 1,000 rounded down, plus one. This is observed, not
    documented. In our August 2026 run, 10 blocks of 1,000 characters used 11 units and 20 blocks
    totaling 30,000 characters used 31. It is never lower than rounding up.

    Empty input is counted as 1 unit. That is a cautious assumption, not a measurement.
    """
    if not blocks:
        raise ValueError("blocks must hold at least one text block")
    chars = sum(len(b) for b in blocks)
    if len(blocks) == 1:
        return max(1, math.ceil(chars / CHARS_PER_TEXT_UNIT))
    return chars // CHARS_PER_TEXT_UNIT + 1


def classify_throttle(message: str) -> str:
    """Name the limit a Guardrails ThrottlingException message refers to.

    Returns "input_size" (the request is too large: split it, never retry it as is),
    "text_units" (a policy's text units per second), "requests" (requests per second), or "other".
    The matched phrases are the ones we saw in us-east-1 in December 2026.
    """
    m = message.lower()
    if "input text size" in m and "exceeds the maximum allowed" in m:
        return "input_size"
    if "text units per second limit exceeded" in m:
        return "text_units"
    if "requests per second limit exceeded" in m:
        return "requests"
    return "other"


class TextUnitPacer:
    """One token bucket per policy. `acquire` waits until every named policy has the units."""

    def __init__(
        self,
        rates: dict[str, float],
        burst: dict[str, float] | None = None,
        clock=time.monotonic,
    ):
        if not rates or any(r <= 0 for r in rates.values()):
            raise ValueError("rates must be positive text units per second")
        self._rates = dict(rates)
        self._cap = {p: (burst or {}).get(p, r) for p, r in rates.items()}
        self._tokens = dict(self._cap)
        self._clock = clock
        self._last = clock()
        self._cond = threading.Condition()

    def _refill(self) -> None:
        now = self._clock()
        elapsed = now - self._last
        self._last = now
        for p, r in self._rates.items():
            self._tokens[p] = min(self._cap[p], self._tokens[p] + r * elapsed)

    def acquire(
        self, units: int, policies: tuple[str, ...], timeout: float | None = None
    ) -> bool:
        """Take `units` from each policy, waiting if needed. Returns False on timeout.

        A request larger than a policy's bucket is allowed once the bucket is full, so it never
        waits forever. It then leaves that bucket in deficit, and later requests wait it out.
        """
        unknown = set(policies) - self._rates.keys()
        if unknown:
            raise KeyError(f"no rate configured for {sorted(unknown)}")
        deadline = None if timeout is None else self._clock() + timeout
        with self._cond:
            while True:
                self._refill()
                if all(self._tokens[p] >= min(units, self._cap[p]) for p in policies):
                    for p in policies:
                        self._tokens[p] -= units
                    return True
                wait = max(
                    (min(units, self._cap[p]) - self._tokens[p]) / self._rates[p]
                    for p in policies
                )
                if deadline is not None:
                    remaining = deadline - self._clock()
                    if remaining <= 0:
                        return False
                    wait = min(wait, remaining)
                self._cond.wait(timeout=max(wait, 0.001))
