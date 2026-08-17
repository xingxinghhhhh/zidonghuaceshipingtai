from typing import Final

TERMINAL_STATES: Final[frozenset[str]] = frozenset(
    {"passed", "failed", "timeout", "cancelled", "infra_error", "evidence_incomplete"}
)

TRANSITIONS: Final[dict[str, frozenset[str]]] = {
    "created": frozenset({"queued", "cancelled", "infra_error"}),
    "queued": frozenset({"leased", "cancelled", "timeout", "infra_error"}),
    "leased": frozenset({"running", "cancelled", "timeout", "infra_error"}),
    "running": frozenset({"finalizing", "cancelled", "timeout", "infra_error"}),
    "finalizing": TERMINAL_STATES,
}


def can_transition(current: str, target: str) -> bool:
    return target in TRANSITIONS.get(current, frozenset())


def transition(current: str, target: str) -> str:
    if not can_transition(current, target):
        raise ValueError(f"invalid state transition: {current} -> {target}")
    return target
