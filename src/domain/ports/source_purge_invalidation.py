# Spec anchor: [[spec-phase4-a-ingest-integrity]] §13 · [[spec-contracts-schemas]] §10.13
"""Segregated ports for invalidating state left behind by a purge or manual deletion.

Anchors: [[spec-phase4-a-ingest-integrity]] §13 · [[spec-phase4-c-visual-role-lifecycle]] §10
"""

from __future__ import annotations

from abc import ABC, abstractmethod


class ITenantRunStatePurger(ABC):
    """Delete durable run/window/diagnostic state owned by one tenant."""

    @abstractmethod
    def purge_tenant_runs(self, tenant_id: str) -> None:
        """Purge only state belonging to ``tenant_id``; raise on storage failure."""
        ...


class IRuntimeStateInvalidator(ABC):
    """Discard in-memory state that must not outlive a source purge."""

    @abstractmethod
    def invalidate_runtime_state(self, tenant_id: str) -> None:
        """Reset volatile state for ``tenant_id`` without forcing inference."""
        ...
