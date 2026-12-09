"""Canonical capability states for ExcelLens V2 reporting and governance."""
from dataclasses import dataclass, field
from enum import StrEnum


class CapabilityState(StrEnum):
    """Explicit capability evaluation states; never conflate inferred/sampled with verified."""

    VERIFIED = "verified"
    SAMPLED = "sampled"
    INFERRED = "inferred"
    RESTRICTED = "restricted"
    UNSUPPORTED = "unsupported"
    FAILED = "failed"
    NOT_EVALUATED = "not_evaluated"


ALL_CAPABILITY_STATES: tuple[CapabilityState, ...] = (
    CapabilityState.VERIFIED,
    CapabilityState.SAMPLED,
    CapabilityState.INFERRED,
    CapabilityState.RESTRICTED,
    CapabilityState.UNSUPPORTED,
    CapabilityState.FAILED,
    CapabilityState.NOT_EVALUATED,
)


@dataclass(frozen=True, slots=True)
class CapabilityEntry:
    """Structured capability outcome with scope, evidence, and non-sensitive reason codes."""

    capability: str
    state: CapabilityState
    scope: str
    evidence: str = ""
    reason_codes: tuple[str, ...] = ()
    details: dict[str, object] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        return {
            "capability": self.capability,
            "state": self.state.value,
            "scope": self.scope,
            "evidence": self.evidence,
            "reason_codes": list(self.reason_codes),
            "details": dict(self.details),
        }


def map_legacy_state(state: str, note: str = "") -> CapabilityState:
    """Map v1.0.0 Metric.state and note strings to canonical V2 CapabilityState values."""
    normalized = (state or "").strip().casefold()
    note_lower = (note or "").strip().casefold()
    if normalized == "exact":
        return CapabilityState.VERIFIED
    if normalized == "sampled":
        return CapabilityState.SAMPLED
    if normalized in ("inferred", "candidate", "declared"):
        return CapabilityState.INFERRED
    if normalized in ("unresolved", "detected_not_parsed"):
        if "restricted" in note_lower or "protection" in note_lower:
            return CapabilityState.RESTRICTED
        return CapabilityState.UNSUPPORTED
    if normalized == "not_available":
        if "restricted" in note_lower or "privacy" in note_lower:
            return CapabilityState.RESTRICTED
        if "absent" in note_lower or "not_run" in note_lower:
            return CapabilityState.NOT_EVALUATED
        return CapabilityState.UNSUPPORTED
    if normalized == "partial":
        return CapabilityState.INFERRED
    if normalized in ("failed", "invalid", "error"):
        return CapabilityState.FAILED
    if normalized in ("configured", "reference"):
        return CapabilityState.NOT_EVALUATED
    return CapabilityState.NOT_EVALUATED
