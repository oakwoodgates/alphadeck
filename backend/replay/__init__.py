"""The replay / backtest harness.

Sweeps an as-of date across history and runs the live call pipeline
(``pipeline.core.assemble_from_pit``) over the facts known as-of, then scores the recorded calls
against realized forward prices in a separate pass. Facts come from ``ReplayPointInTimeData``, which
reads a Parquet mirror through DuckDB.

Lookahead is kept out by type: the replay pit is capped at its as-of, the scorer's
``RealizedPrices`` reads only forward, and the two never share a read path. See ``docs/REPLAY.md``.
"""
