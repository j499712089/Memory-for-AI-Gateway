"""Focused regression checks for local-session stale-while-revalidate reads."""
from __future__ import annotations

import sys
import threading
import time

sys.path.insert(0, "proxy")
import local_agents as la


def main() -> None:
    old_scan = la._scan_sync
    old_snapshot = (la._snapshot, la._snapshot_key, la._snapshot_refreshing, la._snapshot_at)
    calls: list[dict] = []
    completed = threading.Event()

    def fake_scan(**kwargs):
        calls.append(kwargs)
        time.sleep(0.12)
        completed.set()
        return {"sessions": [{"id": "real"}], "scan": {"ready": True}}

    try:
        la._scan_sync = fake_scan
        la._snapshot = None
        la._snapshot_key = None
        la._snapshot_refreshing = False
        la._snapshot_at = 0.0

        started = time.perf_counter()
        first = la.scan(hours=72, limit=120, events=60, cached=True)
        first_ms = (time.perf_counter() - started) * 1000
        assert first["scan"]["warming"] is True
        assert first_ms < 100, first_ms

        second = la.scan(hours=72, limit=120, events=60, cached=True)
        assert second["scan"]["warming"] is True
        # Warmup is deliberately deferred so the HTTP handler can serialize
        # the placeholder without competing for the GIL.
        assert len(calls) == 0, calls

        assert completed.wait(2), "background scan did not finish"
        assert len(calls) == 1, calls
        ready = la.scan(hours=72, limit=120, events=60, cached=True)
        assert ready["sessions"] == [{"id": "real"}], ready
        assert len(calls) == 1, calls
        print(f"local scan cache checks passed; first={first_ms:.2f}ms calls={len(calls)}")
    finally:
        la._scan_sync = old_scan
        la._snapshot, la._snapshot_key, la._snapshot_refreshing, la._snapshot_at = old_snapshot


if __name__ == "__main__":
    main()
