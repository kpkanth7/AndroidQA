"""SQL used only by the single quota Durable Object. No visitor identifiers."""
from datetime import datetime, timezone

CREATE = "CREATE TABLE IF NOT EXISTS limits (bucket TEXT PRIMARY KEY, period INTEGER, used INTEGER)"
RESERVE = """
INSERT INTO limits(bucket, period, used) VALUES (?, ?, 1)
ON CONFLICT(bucket) DO UPDATE SET
  used = CASE WHEN excluded.period > period THEN 1 ELSE used + 1 END,
  period = excluded.period
WHERE excluded.period > period OR (excluded.period = period AND used < ?)
RETURNING used
"""


def reservation(bucket, now):
    if bucket == "decision":
        return bucket, datetime.fromtimestamp(now, timezone.utc).date().toordinal(), 24
    if bucket == "run":
        return bucket, int(now // 60), 10
    raise ValueError("Unknown quota")
