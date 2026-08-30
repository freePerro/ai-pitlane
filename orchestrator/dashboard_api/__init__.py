"""Dashboard API handlers (PO-9+).

Each submodule exposes pure functions that take a parsed URL + optional
body and return ``(status_code: int, headers: dict, body: bytes)``.
The main dashboard.py routes by path and delegates.
"""
