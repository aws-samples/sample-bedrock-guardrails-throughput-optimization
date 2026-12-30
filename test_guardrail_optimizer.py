"""Offline tests for guardrail_optimizer.py. No AWS calls: the client is a fake.

Run: python3 -m pytest test_guardrail_optimizer.py test_text_unit_pacer.py
"""

import pytest
from botocore.exceptions import ClientError

import guardrail_optimizer as go


class FakeClient:
    def __init__(self, error_message=None):
        self.calls = []
        self.error_message = error_message

    def apply_guardrail(self, **kwargs):
        self.calls.append(kwargs)
        if self.error_message is not None:
            raise ClientError(
                {
                    "Error": {
                        "Code": "ThrottlingException",
                        "Message": self.error_message,
                    }
                },
                "ApplyGuardrail",
            )
        return {
            "action": "NONE",
            "usage": {"contentPolicyUnits": 3, "topicPolicyUnits": 3},
        }


def test_batched_sends_one_call_for_many_chunks():
    client = FakeClient()
    go.apply_guardrail_batched(client, "a" * 10_000, "gr-id")
    assert len(client.calls) == 1
    assert len(client.calls[0]["content"]) == 10


def test_batched_rejects_input_over_the_cap_by_text_units():
    # 1,000 chunks of 1,000 characters: 1,000 chunks, but 1,001 text units by the multi-block rule.
    client = FakeClient()
    with pytest.raises(ValueError, match="1001 text units"):
        go.apply_guardrail_batched(client, "a" * 1_000_000, "gr-id")
    assert client.calls == []


def test_batched_rejects_empty_text():
    with pytest.raises(ValueError):
        go.apply_guardrail_batched(FakeClient(), "", "gr-id")


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        (
            "Input text size (250 text units) exceeds the maximum allowed (200 text units) "
            "for the denied topic policy (Classic tier).",
            "split it",
        ),
        (
            "Too many requests sent to ApplyGuardrail: On-demand ApplyGuardrail denied topic policy "
            "(Classic tier) text units per second limit exceeded.",
            "text units per second",
        ),
        (
            "Too many requests sent to ApplyGuardrail: On-demand ApplyGuardrail requests per second "
            "limit exceeded.",
            "requests per second",
        ),
    ],
)
def test_batched_names_the_limit_that_was_hit(message, expected):
    with pytest.raises(RuntimeError, match=expected):
        go.apply_guardrail_batched(FakeClient(message), "a" * 2_000, "gr-id")


def test_total_text_units_sums_policy_fields():
    assert go.total_text_units(FakeClient().apply_guardrail()) == 6
