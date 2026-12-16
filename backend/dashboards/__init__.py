"""The Dashboards: display-only views across the cards (``docs/DASHBOARDS.md``). One module per
dashboard, each served by its own router in ``app/routers/dashboards/<slug>.py``, so deleting one is
a clean cut.

A dashboard reads and never feeds a call, changes a card's state, writes to the database, sends a
notification or calls the LLM. Nothing on the call path imports this package.
``tests/dashboards/test_isolation.py`` enforces both.
"""
