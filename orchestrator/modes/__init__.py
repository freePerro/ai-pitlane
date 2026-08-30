"""Orchestrator modes — picker-level workflows built on the agent
protocol. Each mode is a ModeRun subclass that resolves agents by
``kind`` from ``tgd.tools.orchestrator.agents`` and drives them
through a specific pipeline.

Phase 1: ``red_team`` only. Later phases add ``audit_fix`` and
``sprint_dispatch`` (the latter formalizes the existing watcher loop
as a mode).
"""
from __future__ import annotations

from .base import ModeRun, ModeStatus

__all__ = ["ModeRun", "ModeStatus"]
