"""Orchestrator watchdog package (PO-7).

The long-lived event-driven process that replaces the current
orchestrator-watcher polling loop. Splits into pure-logic helpers
(event classification, graph-wants filter) and the runtime proper
(asyncio + watchfiles + unix-socket server).

PO-7a lands only the pure-logic pieces so they can be unit-tested
without spinning up asyncio. PO-7b wires them into a real watchdog
process; PO-7c installs the systemd unit.
"""
