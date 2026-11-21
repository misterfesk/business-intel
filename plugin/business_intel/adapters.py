"""Register-adapter registry (adapters incremental, as config).

No register adapter ships until a real episode demands one. Adding a
jurisdiction later means adding one adapter implementation plus one registry
configuration entry and fixtures â€” no core change. The fake adapter exists
only so resolution logic can be tested without a real register.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class RegisterCandidate:
    label: str
    domain: str | None = None
    jurisdiction: str | None = None
    register_number: str | None = None
    lei: str | None = None
    source: str | None = None
    entity_id: str | None = None
    evidence: dict | None = None

    def as_dict(self) -> dict:
        return {
            "label": self.label,
            "domain": self.domain,
            "jurisdiction": self.jurisdiction,
            "register_number": self.register_number,
            "lei": self.lei,
            "source": self.source,
            "entity_id": self.entity_id,
            "evidence": self.evidence,
        }


@dataclass
class AdapterRegistry:
    """Jurisdiction -> adapters. An adapter declares the jurisdictions it
    covers; an uncovered jurisdiction simply returns no adapters, which the
    resolver reports honestly instead of disguising as absence of the entity."""

    adapters: list = field(default_factory=list)

    def adapters_for(self, jurisdiction: str | None) -> list:
        if jurisdiction is None:
            return []
        return [a for a in self.adapters if jurisdiction in getattr(a, "jurisdictions", ())]


# Production configuration: intentionally empty (STATE M2). Real adapters are
# appended here as configuration when a real test episode demands one.
ADAPTER_CONFIG: tuple = ()


def build_default_registry() -> AdapterRegistry:
    return AdapterRegistry(adapters=list(ADAPTER_CONFIG))


class FakeRegisterAdapter:
    """Test double behind the register-adapter interface. Returns its canned
    candidates; the resolver â€” not the adapter â€” decides exactness/ambiguity."""

    def __init__(self, *, adapter_id: str = "fake-register", jurisdictions=("GB",), candidates=()):
        self.id = adapter_id
        self.jurisdictions = tuple(jurisdictions)
        self._candidates = list(candidates)
        self.calls: list[dict] = []

    def lookup(self, query: dict) -> list[RegisterCandidate]:
        self.calls.append(dict(query))
        return list(self._candidates)
