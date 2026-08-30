"""``python -m orchestrator`` → run the graph dashboard.

This package's job is the Plan O graph runtime + dashboard.
"""
from __future__ import annotations

import sys

from orchestrator.graph_dashboard import main


if __name__ == "__main__":
    sys.exit(main())
