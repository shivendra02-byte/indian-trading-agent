"""Regime research report (asked 30 Dec 2026): rebuilds the regime labels of past signals and
measures which of them went with good trades.

Research only. It opens the app's database **read-only**, never imports a scan, and writes to its
own file (``<TRADINGAGENTS_HOME>/regime_research/``). Nothing in the app calls it, and it changes
no live rule, permission, size or order. Run it by hand:

    python -m backend.regime_lab
"""
