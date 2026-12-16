"""Backtest runs: each run is an immutable directory of artifacts plus a manifest.

``backend/replay/`` replays one window; this package makes a RUN of it. A run lives under
``data/backtest/runs/<run_id>/`` with its mirror, episodes, outcomes, metrics and a
``manifest.json`` naming the code, dials, window, clock and rosters that produced them. A run is
never overwritten; a re-run gets a new run_id in the registry, so trials can be counted and results
cited by run id.
"""
