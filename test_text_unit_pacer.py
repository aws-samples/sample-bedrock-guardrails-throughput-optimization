"""Tests for text_unit_pacer.py."""

import threading
import time

import pytest

from text_unit_pacer import TextUnitPacer, classify_throttle, text_units_for


@pytest.mark.parametrize(
    ("chars", "units"),
    [(0, 1), (1, 1), (1000, 1), (1001, 2), (5600, 6), (1_000_000, 1000)],
)
def test_text_units_single_block(chars, units):
    assert text_units_for(["a" * chars]) == units


@pytest.mark.parametrize(
    ("blocks", "units"),
    [
        (["a" * 1000] * 10, 11),  # August 2026 run: 10 x 1,000 chars -> 11
        (["a" * 1500] * 20, 31),  # August 2026 run: 30,000 chars in 20 blocks -> 31
        (["a" * 1500] * 5, 8),  # August 2026 run: 7,500 chars in 5 blocks -> 8
    ],
)
def test_text_units_multi_block(blocks, units):
    assert text_units_for(blocks) == units


def test_text_units_needs_a_block():
    with pytest.raises(ValueError):
        text_units_for([])


@pytest.mark.parametrize(
    ("msg", "kind"),
    [
        (
            "Input text size (250 text units) exceeds the maximum allowed (200 text units) "
            "for the denied topic policy (Classic tier).",
            "input_size",
        ),
        (
            "On-demand ApplyGuardrail denied topic policy (Classic tier) text units per second "
            "limit exceeded.",
            "text_units",
        ),
        ("ApplyGuardrail requests per second limit exceeded.", "requests"),
        ("Rate exceeded", "other"),
    ],
)
def test_classify_throttle(msg, kind):
    assert classify_throttle(msg) == kind


def test_rejects_bad_rates():
    with pytest.raises(ValueError):
        TextUnitPacer({"topic": 0})


def test_unknown_policy_raises():
    with pytest.raises(KeyError):
        TextUnitPacer({"topic": 50}).acquire(1, ("content",))


def test_sustained_rate_is_held():
    p = TextUnitPacer({"topic": 50})
    t0 = time.monotonic()
    for _ in range(4):
        p.acquire(25, ("topic",))  # 100 TU; bucket starts full at 50
    elapsed = time.monotonic() - t0
    assert 0.9 <= elapsed <= 1.3  # (100 - 50) / 50 = 1 s


def test_every_policy_must_have_units():
    p = TextUnitPacer({"topic": 10, "content": 1000})
    p.acquire(10, ("topic", "content"))
    t0 = time.monotonic()
    p.acquire(5, ("topic", "content"))  # topic needs 0.5 s
    assert 0.4 <= time.monotonic() - t0 <= 0.8


def test_oversized_request_passes_then_deficit_is_waited_out():
    p = TextUnitPacer({"topic": 100})
    t0 = time.monotonic()
    p.acquire(300, ("topic",))  # larger than the 100-TU bucket: allowed when full
    assert time.monotonic() - t0 < 0.1
    p.acquire(100, ("topic",))  # deficit of 200 plus 100 more -> about 3 s
    assert 2.7 <= time.monotonic() - t0 <= 3.4


def test_timeout_returns_false():
    p = TextUnitPacer({"topic": 10})
    p.acquire(10, ("topic",))
    assert p.acquire(10, ("topic",), timeout=0.2) is False


def test_threads_share_one_budget():
    p = TextUnitPacer({"topic": 100})
    done = []

    def worker():
        p.acquire(50, ("topic",))
        done.append(time.monotonic())

    t0 = time.monotonic()
    ths = [threading.Thread(target=worker) for _ in range(6)]  # 300 TU, 100 up front
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    assert 1.8 <= max(done) - t0 <= 2.5
