"""Fund shares-outstanding sampling (ETF net flow) behind the ``FundSharesSource`` seam.

Page fetchers and parsers (``snapshot_loader``), the keyed Massive.com adapter (``polygon``), the
source protocol and its primary-then-fallback composite (``source``), and the per-security ingest
into ``fact_fund_shares`` (``ingest_security``). Display data only; nothing here feeds a call.
"""
