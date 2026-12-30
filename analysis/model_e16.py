"""Compare a burst-recovery run (E16, E17, E18) with simple debt models.

Defaults are denied topics (Classic) in us-east-1: sustained 50 TU/s, burst 200. The bucket is
taken as burst + one second of the sustained rate (250 TU), which fits the small-call test (E13).
"Recovered" is the first 10 s bin with at most 5 throttles, about 10% of a bin at 5 probes per
second; use a matching threshold for other probe rates.

Usage: python3 model_e16.py results.json [experiment] [sustained_tu] [bucket_tu]
"""

import json
import sys

EXP = sys.argv[2] if len(sys.argv) > 2 else "e16"
SUSTAINED = float(sys.argv[3]) if len(sys.argv) > 3 else 50.0
BUCKET = float(sys.argv[4]) if len(sys.argv) > 4 else 250.0

data = json.load(open(sys.argv[1]))
r = data["results"][EXP]
flood, rec = r["flood"], r["recovery"]
flood_s = flood["duration_s"]
accepted = flood["accepted_units"]
attempted = r["flood_attempted_tu"]
allowance = BUCKET + SUSTAINED * flood_s

print(
    f"flood: {flood['ok']}/{flood['sent']} ok over {flood_s}s, accepted {accepted} TU "
    f"({accepted / flood_s:.0f} TU/s), attempted {attempted} TU; allowance {allowance:.0f} TU"
)

bins = sorted((int(k), v) for k, v in r["recovery_by_10s"].items())
full_block = [t for t, v in bins if v["ok"] == 0] or [
    max(bins, key=lambda b: b[1]["throttled"] / max(1, b[1]["ok"] + b[1]["throttled"]))[
        0
    ]
]
recovered = next(
    (
        t
        for t, v in bins
        if t > (full_block[0] if full_block else 0) and v["throttled"] <= 5
    ),
    None,
)
print(
    f"probes: first 10 s bin with no ok calls at {full_block[0] if full_block else None}s, "
    f"last at {full_block[-1] if full_block else None}s; first bin with <=10% throttled after that: {recovered}s"
)

ok_probe_tu = sum(
    1
    for c in rec["calls"]
    if c["status"] == "ok" and recovered and c["sent_at"] < recovered
)
thr_probe_tu = sum(
    1
    for c in rec["calls"]
    if c["status"] == "ThrottlingException" and recovered and c["sent_at"] < recovered
)

for label, debt in (
    ("accepted flood TU only", accepted - allowance),
    ("accepted flood + accepted probes", accepted - allowance + ok_probe_tu),
    (
        "accepted flood + all probe attempts",
        accepted - allowance + ok_probe_tu + thr_probe_tu,
    ),
    (
        "attempted flood + all probe attempts",
        attempted - allowance + ok_probe_tu + thr_probe_tu,
    ),
):
    print(
        f"  model '{label}': debt {debt:,.0f} TU -> repaid {debt / SUSTAINED:.0f}s after the flood"
    )

# How fast the block built up: share of probes throttled per 10 s bin until the first full block.
ramp = [
    (t, v["throttled"] / (v["ok"] + v["throttled"]))
    for t, v in bins
    if not full_block or t <= full_block[0]
]
print("ramp (s, share throttled):", ", ".join(f"{t}:{s:.0%}" for t, s in ramp))
