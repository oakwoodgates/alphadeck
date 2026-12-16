"""Scoreboard editions: the Scoreboard as a re-run of today's rules, published in frozen editions.

Edition 0 is the immutable ``calls`` log. Edition 1+ re-runs the current call logic from the night
each company joined its basket, on the edition clock (``replay.export``), stored in its own tables
and never written to ``calls``. Nothing on the call-of-record path imports this package. Design:
``docs/EDITIONS.md``.
"""
