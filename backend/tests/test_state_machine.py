import pytest

from backend.app.state_machine import can_transition, transition


def test_valid_state_path() -> None:
    state = "created"
    for target in ["queued", "leased", "running", "finalizing", "passed"]:
        state = transition(state, target)
    assert state == "passed"


def test_invalid_terminal_transition_is_rejected() -> None:
    assert not can_transition("passed", "running")
    with pytest.raises(ValueError):
        transition("passed", "running")
