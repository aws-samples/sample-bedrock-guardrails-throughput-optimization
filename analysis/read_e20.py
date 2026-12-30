"""Analyse a paced_load_test result (e19-e21): accepted TU per window and debt-model checks.

Usage: python3 read_e20.py results.json [experiment] [sustained_tu] [bucket_tu]
"""

import json
import sys

path = sys.argv[1]
exp = sys.argv[2] if len(sys.argv) > 2 else "e20"
sustained = float(sys.argv[3]) if len(sys.argv) > 3 else 50.0
bucket = float(sys.argv[4]) if len(sys.argv) > 4 else 250.0

r = json.load(open(path))["results"][exp]
key = "topicPolicyUnits" if r["guardrail"].startswith("topic") else "contentPolicyUnits"
big, probes = r["big"]["calls"], r["probes"]["calls"]
load_s = r["big"]["duration_s"]
units_big = r["big"]["units_per_call"]


def tu(c):
    return (c.get("usage") or {}).get(key, 0) if c["status"] == "ok" else 0


acc_big = sum(tu(c) for c in big)
acc_probe_load = sum(tu(c) for c in probes if c["sent_at"] < load_s)
acc_probe_after = sum(tu(c) for c in probes if c["sent_at"] >= load_s)
thr_big = [c for c in big if c["status"] == "ThrottlingException"]
thr_probe_load = sum(
    1 for c in probes if c["sent_at"] < load_s and c["status"] == "ThrottlingException"
)
thr_probe_after = [
    c["sent_at"]
    for c in probes
    if c["sent_at"] >= load_s and c["status"] == "ThrottlingException"
]

print(f"{exp}: load {load_s:.0f}s, sustained {sustained} TU/s, bucket {bucket} TU")
print(
    f"  big: {len(big)} sent, {len(big) - len(thr_big)} ok, {len(thr_big)} throttled; accepted {acc_big} TU"
)
print(f"  probes during load: accepted {acc_probe_load} TU, {thr_probe_load} throttled")
total_load = acc_big + acc_probe_load
print(
    f"  accepted during load: {total_load} TU = {total_load / load_s:.1f} TU/s ({total_load / load_s / sustained * 100:.1f}% of quota)"
)
print(
    f"  probes after load: accepted {acc_probe_after} TU, {len(thr_probe_after)} throttled, last at "
    f"{max(thr_probe_after) - load_s if thr_probe_after else None} s after the load ended"
)

for label, extra in (
    ("accepted only", 0),
    ("+ throttled probe attempts (1 TU each)", thr_probe_load),
    (
        "+ throttled big attempts at full size",
        thr_probe_load + len(thr_big) * units_big,
    ),
):
    debt = total_load + extra - bucket - sustained * load_s
    print(
        f"  model {label}: debt at load end {debt:,.0f} TU -> repaid {max(0.0, debt) / sustained:.0f} s after the load ended"
    )

print("  accepted TU per 30 s window (big + probes):")
for start in range(0, int(load_s), 30):
    w = sum(tu(c) for c in big + probes if start <= c["sent_at"] < start + 30)
    t = sum(
        1
        for c in big + probes
        if start <= c["sent_at"] < start + 30 and c["status"] == "ThrottlingException"
    )
    print(
        f"   {start:>4}-{start + 30:<4}s {w:>6} TU ({w / 30:5.1f} TU/s), {t:>3} throttled"
    )
