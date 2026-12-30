"""Read the service-side view of the test runs from CloudWatch (AWS/Bedrock/Guardrails).

Prints per-minute Invocations, InvocationThrottles, TextUnitCount and InvocationClientErrors for
every metric stream in the namespace, skipping all-zero series. Read-only.

Usage:
    python3 cw_metrics.py --region us-east-1 --hours 3
    python3 cw_metrics.py --region us-east-1 --start 2026-12-29T21:00:00Z \
        --end 2026-12-29T21:45:00Z --out cw-20261229-2100-2145.json

CloudWatch keeps 1-minute data points for 15 days, so a window must be newer than that.
--out saves every non-zero series as JSON for the blog's source list.
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta, timezone

import boto3

METRICS = (
    "Invocations",
    "InvocationThrottles",
    "TextUnitCount",
    "InvocationClientErrors",
)


def parse_utc(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise argparse.ArgumentTypeError(
            f"{value!r} needs a time zone, for example 'Z'"
        )
    return dt.astimezone(timezone.utc)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--region", default="us-east-1")
    ap.add_argument(
        "--hours",
        type=float,
        default=3.0,
        help="window ending now (ignored with --start)",
    )
    ap.add_argument(
        "--start", type=parse_utc, help="ISO time with zone, e.g. 2026-12-29T21:00:00Z"
    )
    ap.add_argument("--end", type=parse_utc, help="ISO time with zone; default now")
    ap.add_argument("--out", help="also write the non-zero series to this JSON file")
    args = ap.parse_args()

    end = args.end or datetime.now(timezone.utc)
    start = args.start or end - timedelta(hours=args.hours)
    if start >= end:
        ap.error("--start must be before --end")

    cw = boto3.client("cloudwatch", region_name=args.region)
    streams = []
    for name in METRICS:
        for page in cw.get_paginator("list_metrics").paginate(
            Namespace="AWS/Bedrock/Guardrails", MetricName=name
        ):
            streams.extend(page["Metrics"])
    print(
        f"{len(streams)} metric streams found; window {start:%Y-%m-%d %H:%M} to {end:%H:%M} UTC"
    )

    queries = [
        {
            "Id": f"m{i}",
            "MetricStat": {"Metric": m, "Period": 60, "Stat": "Sum"},
            "Label": m["MetricName"]
            + " "
            + ",".join(f"{d['Name']}={d['Value'][-24:]}" for d in m["Dimensions"]),
        }
        for i, m in enumerate(streams)
    ]
    saved = []
    for i in range(0, len(queries), 500):
        paginator = cw.get_paginator("get_metric_data")
        for resp in paginator.paginate(
            MetricDataQueries=queries[i : i + 500], StartTime=start, EndTime=end
        ):
            for r in resp["MetricDataResults"]:
                points = sorted(zip(r["Timestamps"], r["Values"]))
                points = [(ts, v) for ts, v in points if v]
                if not points:
                    continue
                print(f"\n{r['Label']}")
                for ts, v in points:
                    print(f"  {ts.astimezone(timezone.utc):%H:%M} UTC  {v:,.0f}")
                saved.append(
                    {
                        "label": r["Label"],
                        "points": [
                            {
                                "minute_utc": ts.astimezone(timezone.utc).isoformat(),
                                "sum": v,
                            }
                            for ts, v in points
                        ],
                    }
                )

    if args.out:
        record = {
            "region": args.region,
            "namespace": "AWS/Bedrock/Guardrails",
            "period_s": 60,
            "stat": "Sum",
            "start_utc": start.isoformat(),
            "end_utc": end.isoformat(),
            "read_at_utc": datetime.now(timezone.utc).isoformat(),
            "series": saved,
        }
        with open(args.out, "w") as f:
            json.dump(record, f, indent=1)
        print(f"\nsaved {args.out} ({len(saved)} non-zero series)")


if __name__ == "__main__":
    main()
